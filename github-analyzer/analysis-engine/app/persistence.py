from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import AnalysisJob, Repository, Result, VivaQuestion
from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult, ReportPayload


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_owner_repo(url: str) -> tuple[str, str]:
    # Accepts https://github.com/owner/repo(.git)
    m = re.search(r"github\.com/([^/]+)/([^/#?]+)", url)
    if not m:
        return ("unknown", "unknown")
    owner = m.group(1)
    repo = m.group(2)
    if repo.endswith(".git"):
        repo = repo[:-4]
    return (owner, repo)


def coerce_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except Exception:
        # Stable UUID for non-uuid ids used in tests/dev.
        return uuid.uuid5(uuid.NAMESPACE_URL, value)


async def ensure_repository(session: AsyncSession, *, github_url: str, manifest: RepoManifest) -> Repository:
    owner, repo = parse_owner_repo(github_url)
    existing = await session.scalar(select(Repository).where(Repository.url == github_url))
    now = _utcnow()
    if existing:
        existing.owner = owner
        existing.repo_name = repo
        existing.size_kb = int(manifest.size_bytes / 1024)
        existing.file_count = len(manifest.files)
        existing.total_loc = manifest.total_loc
        existing.languages = manifest.languages
        existing.dep_graph = manifest.dep_graph
        existing.last_analyzed_at = now
        return existing

    r = Repository(
        id=uuid.uuid4(),
        url=github_url,
        owner=owner,
        repo_name=repo,
        default_branch=None,
        size_kb=int(manifest.size_bytes / 1024),
        file_count=len(manifest.files),
        total_loc=manifest.total_loc,
        languages=manifest.languages,
        dep_graph=manifest.dep_graph,
        last_analyzed_at=now,
        created_at=now,
        updated_at=now,
    )
    session.add(r)
    return r


async def create_job(
    session: AsyncSession,
    *,
    job_id: str,
    repository_id: uuid.UUID,
    is_async: bool,
    celery_task_id: str | None = None,
) -> AnalysisJob:
    now = _utcnow()
    jid = coerce_uuid(job_id)
    job = AnalysisJob(
        id=jid,
        repository_id=repository_id,
        status="PENDING",
        is_async=is_async,
        celery_task_id=celery_task_id,
        progress_pct=0,
        error_detail=None,
        started_at=now,
        completed_at=None,
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    return job


async def update_job(
    session: AsyncSession,
    *,
    job_id: str,
    status: str,
    progress_pct: int | None = None,
    error_detail: str | None = None,
) -> None:
    jid = coerce_uuid(job_id)
    job = await session.get(AnalysisJob, jid)
    if not job:
        return
    job.status = status
    if progress_pct is not None:
        job.progress_pct = int(progress_pct)
    if error_detail is not None:
        job.error_detail = error_detail
    if status in {"COMPLETE", "FAILED"}:
        job.completed_at = _utcnow()


async def save_result_and_questions(
    session: AsyncSession,
    *,
    job_id: str,
    repository_id: uuid.UUID,
    aggregated_result: AggregatedResult,
    report: ReportPayload,
    viva_questions: list[dict[str, Any]],
) -> None:
    jid = coerce_uuid(job_id)
    now = _utcnow()

    # Minimal scoring fields; other JSONB columns keep raw structures.
    res = Result(
        id=uuid.uuid4(),
        job_id=jid,
        repository_id=repository_id,
        repo_score=Decimal(str(aggregated_result.repo_score)),
        security_score=None,
        doc_score=Decimal(str(aggregated_result.doc_score)),
        complexity_score=None,
        composite_score=Decimal(str(aggregated_result.repo_score)),
        file_scores=aggregated_result.file_scores,
        findings=[f.model_dump() for f in aggregated_result.findings],
        static_findings=report.json_report.get("static_findings"),
        llm_findings=report.json_report.get("llm_findings"),
        security_findings=report.json_report.get("security_findings"),
        file_summaries=report.json_report.get("file_summaries"),
        repo_summary=report.json_report.get("repo_summary"),
        exec_summary=report.exec_summary,
        markdown_report=report.markdown_report,
        created_at=now,
    )
    session.add(res)

    for q in viva_questions:
        session.add(
            VivaQuestion(
                id=uuid.uuid4(),
                job_id=jid,
                repository_id=repository_id,
                question_text=str(q.get("question_text", "")),
                type=str(q.get("type", "GENERAL")),
                difficulty=int(q.get("difficulty", 2)),
                target_file=q.get("target_file"),
                target_lines=q.get("target_lines") or [],
                rationale=q.get("rationale"),
                model_answer_hint=q.get("model_answer_hint"),
                is_approved=None,
                teacher_note=None,
                created_at=now,
            )
        )

