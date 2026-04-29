from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from celery import Celery, chain, chord

from app.db import AsyncSessionLocal, AnalysisJob, Repository
from app.persistence import coerce_uuid, ensure_repository, update_job, save_result_and_questions
from app.modules.report_generator import ReportGenerator
from app.modules.viva_engine import VivaEngine
from app.modules.aggregator import ResultAggregator
from app.modules.chunker import RepoChunker
from app.modules.ingestion import RepoIngester
from app.modules.llm_processor import LLMProcessor
from app.modules.security_scanner import SecurityScanner
from app.modules.static_analyzer import StaticAnalyzer
from app.schemas.chunk import Chunk
from app.schemas.finding import RawFinding
from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult, LLMChunkAnalysis, SecurityFinding
from app.repo_fs import ensure_git_checkout, materialize_manifest

broker_url = os.getenv("CELERY_BROKER_URL", "amqp://guest:guest@rabbitmq:5672//")
result_backend = os.getenv("CELERY_RESULT_BACKEND", "redis://redis:6379/1")

celery = Celery("analysis_worker", broker=broker_url, backend=result_backend)
celery.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_acks_late=True,
    task_default_queue="analysis",
    task_default_exchange="analysis",
    task_default_routing_key="analysis.default",
    task_routes={
        "app.worker.*": {"queue": "analysis"},
    },
)

ingester = RepoIngester()
chunker = RepoChunker()
static_analyzer = StaticAnalyzer()
security_scanner = SecurityScanner()
llm_processor = LLMProcessor()
aggregator = ResultAggregator()
report_generator = ReportGenerator()
viva_engine = VivaEngine()
# In-memory job state for local orchestration; DB persistence hooks can replace this in later phases.
JOB_STATE: dict[str, dict[str, Any]] = {}


def _set_job_state(job_id: str, **updates: Any) -> None:
    current = JOB_STATE.setdefault(job_id, {})
    current.update(updates)


def _publish_event(job_id: str, payload: dict[str, Any]) -> None:
    try:
        import redis  # type: ignore

        url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r = redis.Redis.from_url(url, decode_responses=True)
        r.publish(f"job:{job_id}:events", json.dumps(payload))
    except Exception:
        return


async def _db_set_job_status(job_id: str, status: str, progress_pct: int | None = None, error: str | None = None) -> None:
    try:
        async with AsyncSessionLocal() as session:
            await update_job(session, job_id=job_id, status=status, progress_pct=progress_pct, error_detail=error)
            await session.commit()
    except Exception:
        return


@celery.task(bind=True, acks_late=True, max_retries=3)
def analyze_repo(self, job_id: str, repo_url: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
    options = options or {}
    _set_job_state(job_id, status="INGESTING", options=options)
    _set_job_state(job_id, repo_url=repo_url)
    _publish_event(job_id, {"type": "status", "status": "INGESTING"})
    asyncio.run(_db_set_job_status(job_id, "INGESTING", progress_pct=20))

    try:
        manifest = asyncio.run(ingester.ingest(url=repo_url, job_id=job_id))
    except Exception as exc:
        # GitHub transient failures should be retried with 60s delay.
        status_code = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        if status_code in {403, 429} and self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=60)
        _set_job_state(job_id, status="FAILED", error=str(exc))
        _publish_event(job_id, {"type": "error", "status": "FAILED", "error": str(exc)})
        asyncio.run(_db_set_job_status(job_id, "FAILED", progress_pct=100, error=str(exc)))
        raise

    repo_path = str(Path(os.getenv("ANALYSIS_WORKDIR", tempfile.gettempdir())) / job_id / "repo")
    _set_job_state(job_id, status="ANALYZING", manifest=manifest.model_dump(), repo_path=repo_path)
    _publish_event(job_id, {"type": "status", "status": "ANALYZING"})
    asyncio.run(_db_set_job_status(job_id, "ANALYZING", progress_pct=50))

    # Ensure we have a real checkout for static/security tools.
    try:
        ensure_git_checkout(repo_url, repo_path, depth=1)
    except Exception as exc:
        try:
            materialize_manifest(manifest, repo_path)
        except Exception as materialize_exc:
            error = f"Checkout failed: {exc}; materialize fallback failed: {materialize_exc}"
            _set_job_state(job_id, status="FAILED", error=error)
            _publish_event(job_id, {"type": "error", "status": "FAILED", "error": error})
            asyncio.run(_db_set_job_status(job_id, "FAILED", progress_pct=100, error=error))
            raise RuntimeError(error) from materialize_exc

    raw_findings = asyncio.run(static_analyzer.analyze(manifest=manifest, repo_path=repo_path))
    security_findings = asyncio.run(security_scanner.scan(repo_path=repo_path, dep_graph=manifest.dep_graph))

    chunk_manifest = chunker.chunk(manifest)
    _set_job_state(
        job_id,
        raw_findings=[f.model_dump() for f in raw_findings],
        security_findings=[f.model_dump() for f in security_findings],
        chunk_manifest=chunk_manifest.model_dump(),
    )

    chunks = [c.model_dump() for c in chunk_manifest.chunks]
    if chunks:
        dispatch_chunk_chord(job_id=job_id, chunks=chunks)
        return {"job_id": job_id, "status": "ANALYZING", "mode": "async", "chunk_count": len(chunks)}

    # No chunks means no LLM stage; aggregate directly in this task.
    aggregated = aggregator.aggregate(
        raw_findings=raw_findings,
        llm_results=[],
        security_findings=security_findings,
        manifest=manifest,
    )
    context = {
        "job_id": job_id,
        "status": "AGGREGATING",
        "manifest": manifest.model_dump(),
        "raw_findings": [f.model_dump() for f in raw_findings],
        "security_findings": [f.model_dump() for f in security_findings],
        "llm_results": [],
        "aggregated_result": aggregated.model_dump(),
        "repo_url": repo_url,
    }
    generate_report.delay(context, job_id)
    return {"job_id": job_id, "status": "AGGREGATING", "mode": "async", "chunk_count": 0}


def dispatch_chunk_chord(job_id: str, chunks: list[dict[str, Any]]) -> None:
    """Dispatch chunk tasks with chord callback, then trigger report generation."""
    state = JOB_STATE.get(job_id, {})
    manifest = state.get("manifest", {})
    raw_findings = state.get("raw_findings", [])
    security_findings = state.get("security_findings", [])
    repo_url = state.get("repo_url", "")
    # Chord body must be a chain: aggregate_results receives chunk results, then
    # generate_report receives that dict as first arg + job_id (Celery prepends parent return).
    chord(
        [process_chunk.s(job_id, chunk, _findings_for_chunk(raw_findings, chunk)) for chunk in chunks],
        chain(
            aggregate_results.s(job_id, manifest, raw_findings, security_findings, repo_url),
            generate_report.s(job_id),
        ),
    )()


def _findings_for_chunk(raw_findings: list[dict[str, Any]], chunk: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep Celery payloads bounded by sending each chunk only nearby findings."""
    file_path = str(chunk.get("file", ""))
    start_line = int(chunk.get("start_line") or 1)
    end_line = int(chunk.get("end_line") or start_line)
    nearby: list[dict[str, Any]] = []
    for finding in raw_findings or []:
        if str(finding.get("file", "")) != file_path:
            continue
        line = int(finding.get("line") or 1)
        if start_line <= line <= end_line:
            nearby.append(finding)
    return nearby[:25]


@celery.task(bind=True, acks_late=True, max_retries=3)
def process_chunk(self, job_id: str, chunk_dict: dict[str, Any], raw_findings_dicts: list[dict[str, Any]]) -> dict[str, Any]:
    chunk = Chunk.model_validate(chunk_dict)
    raw_findings = [RawFinding.model_validate(f) for f in (raw_findings_dicts or [])]

    try:
        result = asyncio.run(llm_processor.process_chunk(chunk=chunk, static_findings=raw_findings))
    except Exception as exc:
        message = str(exc).lower()
        if ("429" in message or "rate limit" in message) and self.request.retries < self.max_retries:
            countdown = [2, 4, 8][min(self.request.retries, 2)]
            raise self.retry(exc=exc, countdown=countdown)
        if "timeout" in message and self.request.retries < 2:
            raise self.retry(exc=exc, countdown=5)
        return {
            "chunk_id": chunk.id,
            "file": chunk.file,
            "chunk_hash": chunk.hash,
            "result": {"status": "FAILED", "error": str(exc), "issues": [], "viva_seeds": []},
        }

    return {
        "chunk_id": chunk.id,
        "file": chunk.file,
        "chunk_hash": chunk.hash,
        "result": result.model_dump(),
    }


@celery.task
def aggregate_results(
    results: list[dict[str, Any]],
    job_id: str,
    manifest_dict: dict[str, Any],
    raw_findings_dicts: list[dict[str, Any]],
    security_findings_dicts: list[dict[str, Any]],
    repo_url: str,
) -> dict[str, Any]:
    manifest = RepoManifest.model_validate(manifest_dict)
    raw_findings = [RawFinding.model_validate(f) for f in (raw_findings_dicts or [])]
    security_findings = [SecurityFinding.model_validate(f) for f in (security_findings_dicts or [])]
    llm_results = [LLMChunkAnalysis.model_validate(r) for r in results]

    aggregated = aggregator.aggregate(
        raw_findings=raw_findings,
        llm_results=llm_results,
        security_findings=security_findings,
        manifest=manifest,
    )
    _set_job_state(job_id, status="AGGREGATING", llm_results=results, aggregated_result=aggregated.model_dump())
    _publish_event(job_id, {"type": "status", "status": "AGGREGATING"})
    asyncio.run(_db_set_job_status(job_id, "AGGREGATING", progress_pct=80))
    return {
        "job_id": job_id,
        "status": "AGGREGATING",
        "manifest": manifest_dict,
        "raw_findings": raw_findings_dicts,
        "security_findings": security_findings_dicts,
        "llm_results": results,
        "aggregated_result": aggregated.model_dump(),
        "repo_url": repo_url,
    }


@celery.task
def generate_report(context: dict[str, Any], job_id: str) -> dict[str, Any]:
    aggregated = (context or {}).get("aggregated_result")
    manifest = (context or {}).get("manifest")
    if not aggregated or not manifest:
        _set_job_state(job_id, status="FAILED", error="Missing aggregated result or manifest")
        _publish_event(job_id, {"type": "error", "status": "FAILED", "error": "Missing aggregated result or manifest"})
        asyncio.run(_db_set_job_status(job_id, "FAILED", progress_pct=100, error="Missing aggregated result or manifest"))
        return {"job_id": job_id, "status": "FAILED"}

    async def _persist() -> None:
        async with AsyncSessionLocal() as session:
            manifest_model = RepoManifest.model_validate(manifest)
            aggregated_model = AggregatedResult.model_validate(aggregated)
            # Find repository via job_id -> repository_id, else upsert by URL if stored.
            job = await session.get(AnalysisJob, coerce_uuid(job_id))
            repo = await session.get(Repository, job.repository_id) if job else None
            if repo is None:
                # best-effort: synthesize url if missing
                repo = await ensure_repository(
                    session,
                    github_url=str((context or {}).get("repo_url", "unknown")),
                    manifest=manifest_model,
                )
            viva_questions = viva_engine.generate(aggregated_result=aggregated_model, manifest=manifest_model, min_questions=5)
            report_payload = await report_generator.generate(
                aggregated_result=aggregated_model,
                viva_questions=viva_questions,
                manifest=manifest_model,
            )
            report_payload.json_report["static_findings"] = (context or {}).get("raw_findings", [])
            report_payload.json_report["security_findings"] = (context or {}).get("security_findings", [])
            report_payload.json_report["llm_findings"] = (context or {}).get("llm_results", [])
            await save_result_and_questions(
                session,
                job_id=job_id,
                repository_id=repo.id,
                aggregated_result=aggregated_model,
                report=report_payload,
                viva_questions=viva_questions,
            )
            await update_job(session, job_id=job_id, status="COMPLETE", progress_pct=100, error_detail=None)
            await session.commit()

    asyncio.run(_persist())
    _set_job_state(job_id, status="COMPLETE")
    _publish_event(job_id, {"type": "complete", "status": "COMPLETE"})
    return {"job_id": job_id, "status": "COMPLETE"}


@celery.task
def ping() -> str:
    return "pong"
