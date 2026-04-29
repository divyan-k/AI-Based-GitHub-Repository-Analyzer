from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.cache import get_job_status
from app.modules.ingestion import (
    IngestionError,
    InvalidRepoURLError,
    RepoIngester,
    RepoNotFoundError,
    RepoTooLargeError,
)
from app.modules.chunker import RepoChunker
from app.modules.aggregator import ResultAggregator
from app.modules.llm_processor import LLMProcessor
from app.modules.security_scanner import SecurityScanner
from app.modules.static_analyzer import StaticAnalyzer
from app.modules.report_generator import ReportGenerator
from app.modules.viva_engine import VivaEngine
from app.db import AsyncSessionLocal
from app.persistence import create_job, ensure_repository, save_result_and_questions, update_job
from app.repo_fs import materialize_manifest
from app.worker import analyze_repo
from app.worker import JOB_STATE
from app.schemas.chunk import Chunk
from app.schemas.finding import RawFinding
from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult, LLMChunkAnalysis, LLMChunkResult, SecurityFinding

app = FastAPI(title="analysis-engine")
logger = logging.getLogger("analysis_engine")
ingester = RepoIngester()
static_analyzer = StaticAnalyzer()
security_scanner = SecurityScanner()
chunker = RepoChunker()
llm_processor = LLMProcessor()
aggregator = ResultAggregator()
report_generator = ReportGenerator()
viva_engine = VivaEngine()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://api-gateway:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    job_id = request.path_params.get("job_id") or request.headers.get("x-job-id") or "-"
    logger.info("request_start method=%s path=%s job_id=%s", request.method, request.url.path, job_id)
    response = await call_next(request)
    logger.info("request_end method=%s path=%s status=%s job_id=%s", request.method, request.url.path, response.status_code, job_id)
    return response


@app.exception_handler(Exception)
async def structured_error_handler(_: Request, exc: Exception):
    if isinstance(exc, HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"error": "HTTP_ERROR", "detail": exc.detail})
    logger.exception("Unhandled error: %s", exc)
    return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR", "detail": str(exc)})


class AnalyzeRequest(BaseModel):
    github_url: str = Field(min_length=1)
    job_id: str | None = None


class AnalyzeResponse(BaseModel):
    job_id: str
    mode: str
    status: str
    manifest: RepoManifest
    task_id: str | None = None
    stream_url: str | None = None
    result_url: str | None = None
    static_findings: list[RawFinding] = Field(default_factory=list)
    security_findings: list[SecurityFinding] = Field(default_factory=list)
    llm_chunk_results: list[LLMChunkAnalysis] = Field(default_factory=list)
    aggregated_result: AggregatedResult | None = None
    partial_static_tools: list[str] = Field(default_factory=list)
    pylint_score: float | None = None


class InternalChunkRequest(BaseModel):
    job_id: str
    chunk: Chunk
    static_findings: list[RawFinding] = Field(default_factory=list)


class JobProgressResponse(BaseModel):
    job_id: str
    status: str
    progress_pct: int = 0
    detail: dict[str, Any] = Field(default_factory=dict)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/analyze", response_model=AnalyzeResponse)
async def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    job_id = request.job_id or str(uuid.uuid4())
    try:
        manifest = await ingester.ingest(url=request.github_url, job_id=job_id, hydrate_large_content=False)
    except InvalidRepoURLError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RepoNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RepoTooLargeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IngestionError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    sync_medium = os.getenv("SYNC_MEDIUM_REPOS", "").strip().lower() in {"1", "true", "yes"}
    mode = "sync" if manifest.size_class == "SMALL" or (sync_medium and manifest.size_class == "MEDIUM") else "async"
    if mode == "sync" and not any(f.content for f in manifest.files):
        try:
            manifest = await ingester.ingest(url=request.github_url, job_id=job_id, hydrate_large_content=True)
        except IngestionError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    findings: list[RawFinding] = []
    security_findings: list[SecurityFinding] = []
    llm_chunk_results: list[LLMChunkAnalysis] = []
    aggregated_result: AggregatedResult | None = None
    partial_tools: list[str] = []
    pylint_score: float | None = None

    if mode == "sync":
        repo_path = Path(os.getenv("ANALYSIS_WORKDIR", tempfile.gettempdir())) / job_id / "repo"
        materialize_manifest(manifest, str(repo_path))
        findings = await static_analyzer.analyze(manifest=manifest, repo_path=str(repo_path))
        security_findings = await security_scanner.scan(repo_path=str(repo_path), dep_graph=manifest.dep_graph)
        chunk_manifest = chunker.chunk(manifest)
        llm_results = await asyncio.gather(
            *[llm_processor.process_chunk(chunk=chunk, static_findings=findings) for chunk in chunk_manifest.chunks]
        )
        llm_chunk_results = [
            LLMChunkAnalysis(chunk_id=chunk.id, file=chunk.file, chunk_hash=chunk.hash, result=result)
            for chunk, result in zip(chunk_manifest.chunks, llm_results)
        ]
        aggregated_result = aggregator.aggregate(
            raw_findings=findings,
            llm_results=llm_chunk_results,
            security_findings=security_findings,
            manifest=manifest,
        )
        partial_tools = sorted(static_analyzer.partial_tools)
        pylint_score = static_analyzer.pylint_score

        # Persist job + result for gateway /results path (best-effort; should not break unit tests).
        try:
            async with AsyncSessionLocal() as session:
                repo = await ensure_repository(session, github_url=request.github_url, manifest=manifest)
                await create_job(session, job_id=job_id, repository_id=repo.id, is_async=False, celery_task_id=None)
                await update_job(session, job_id=job_id, status="COMPLETE", progress_pct=100, error_detail=None)
                viva_questions = viva_engine.generate(
                    aggregated_result=aggregated_result or AggregatedResult(),
                    manifest=manifest,
                    min_questions=5,
                )
                report_payload = await report_generator.generate(
                    aggregated_result=aggregated_result or AggregatedResult(),
                    viva_questions=viva_questions,
                    manifest=manifest,
                )
                report_payload.json_report["static_findings"] = [f.model_dump() for f in findings]
                report_payload.json_report["security_findings"] = [f.model_dump() for f in security_findings]
                report_payload.json_report["llm_findings"] = [r.model_dump() for r in llm_chunk_results]
                await save_result_and_questions(
                    session,
                    job_id=job_id,
                    repository_id=repo.id,
                    aggregated_result=aggregated_result or AggregatedResult(),
                    report=report_payload,
                    viva_questions=viva_questions,
                )
                await session.commit()
        except Exception as exc:  # pragma: no cover
            logger.warning("DB persistence skipped for job_id=%s: %s", job_id, exc)
        return AnalyzeResponse(
            job_id=job_id,
            mode=mode,
            status="COMPLETE",
            manifest=manifest,
            static_findings=findings,
            security_findings=security_findings,
            llm_chunk_results=llm_chunk_results,
            aggregated_result=aggregated_result,
            partial_static_tools=partial_tools,
            pylint_score=pylint_score,
        )

    celery_result = analyze_repo.delay(job_id=job_id, repo_url=request.github_url, options={})
    try:
        async with AsyncSessionLocal() as session:
            repo = await ensure_repository(session, github_url=request.github_url, manifest=manifest)
            await create_job(
                session,
                job_id=job_id,
                repository_id=repo.id,
                is_async=True,
                celery_task_id=str(celery_result.id),
            )
            await session.commit()
    except Exception as exc:  # pragma: no cover
        logger.warning("DB job persistence skipped for job_id=%s: %s", job_id, exc)
    return AnalyzeResponse(
        job_id=job_id,
        mode=mode,
        status="PENDING",
        manifest=manifest,
        task_id=str(celery_result.id),
        stream_url=f"/jobs/{job_id}/stream",
        result_url=f"/repos/{job_id}/results",
        static_findings=findings,
        security_findings=security_findings,
        llm_chunk_results=llm_chunk_results,
        aggregated_result=aggregated_result,
        partial_static_tools=partial_tools,
        pylint_score=pylint_score,
    )


@app.post("/internal/chunk", response_model=LLMChunkResult)
async def internal_chunk(request: InternalChunkRequest) -> LLMChunkResult:
    # Internal-only by deployment boundary (Docker network).
    result = await llm_processor.process_chunk(chunk=request.chunk, static_findings=request.static_findings)
    return result


@app.get("/internal/job/{job_id}/progress", response_model=JobProgressResponse)
async def internal_job_progress(job_id: str) -> JobProgressResponse:
    cache_status = await get_job_status(job_id)
    if cache_status:
        return JobProgressResponse(
            job_id=job_id,
            status=str(cache_status.get("status", "PENDING")),
            progress_pct=int(cache_status.get("progress_pct", 0)),
            detail=cache_status,
        )

    worker_state = JOB_STATE.get(job_id)
    if worker_state:
        status = str(worker_state.get("status", "PENDING"))
        progress_map = {
            "PENDING": 0,
            "INGESTING": 20,
            "ANALYZING": 50,
            "AGGREGATING": 80,
            "REPORT_GENERATION": 90,
            "COMPLETE": 100,
            "FAILED": 100,
        }
        return JobProgressResponse(
            job_id=job_id,
            status=status,
            progress_pct=progress_map.get(status, 0),
            detail=worker_state,
        )

    return JobProgressResponse(job_id=job_id, status="PENDING", progress_pct=0, detail={})
