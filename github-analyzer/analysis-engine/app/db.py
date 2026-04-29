"""Database engine, session management, and ORM models."""

from __future__ import annotations

import os
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Numeric, SmallInteger, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://analyzer:analyzer@localhost:5432/analyzer",
)

engine = create_async_engine(DATABASE_URL, future=True)
AsyncSessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    """Declarative base for SQLAlchemy models."""


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    url: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    owner: Mapped[str] = mapped_column(Text, nullable=False)
    repo_name: Mapped[str] = mapped_column(Text, nullable=False)
    default_branch: Mapped[str | None] = mapped_column(Text)
    size_kb: Mapped[int | None] = mapped_column(Integer)
    file_count: Mapped[int | None] = mapped_column(Integer)
    total_loc: Mapped[int | None] = mapped_column(Integer)
    languages: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    dep_graph: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    last_analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    analysis_jobs: Mapped[list["AnalysisJob"]] = relationship(back_populates="repository")
    results: Mapped[list["Result"]] = relationship(back_populates="repository")
    viva_questions: Mapped[list["VivaQuestion"]] = relationship(back_populates="repository")

    __table_args__ = (Index("ix_repositories_owner_repo_name", "owner", "repo_name"),)


class AnalysisJob(Base):
    __tablename__ = "analysis_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, default="PENDING")
    is_async: Mapped[bool] = mapped_column(nullable=False, default=False)
    celery_task_id: Mapped[str | None] = mapped_column(Text)
    progress_pct: Mapped[int | None] = mapped_column(SmallInteger, default=0)
    error_detail: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    repository: Mapped["Repository"] = relationship(back_populates="analysis_jobs")
    result: Mapped["Result | None"] = relationship(back_populates="job", uselist=False)
    viva_questions: Mapped[list["VivaQuestion"]] = relationship(back_populates="job")

    __table_args__ = (
        Index("ix_analysis_jobs_repository_id", "repository_id"),
        Index("ix_analysis_jobs_status", "status"),
    )


class Result(Base):
    __tablename__ = "results"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("analysis_jobs.id", ondelete="CASCADE"), nullable=False
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    repo_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    security_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    doc_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    complexity_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    composite_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    file_scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    findings: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    static_findings: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    llm_findings: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    security_findings: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    file_summaries: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    repo_summary: Mapped[str | None] = mapped_column(Text)
    exec_summary: Mapped[str | None] = mapped_column(Text)
    markdown_report: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    job: Mapped["AnalysisJob"] = relationship(back_populates="result")
    repository: Mapped["Repository"] = relationship(back_populates="results")

    __table_args__ = (
        Index("ix_results_job_id", "job_id"),
        Index("ix_results_repository_id", "repository_id"),
    )


class VivaQuestion(Base):
    __tablename__ = "viva_questions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("analysis_jobs.id", ondelete="CASCADE"), nullable=False
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    difficulty: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_file: Mapped[str | None] = mapped_column(Text)
    target_lines: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    rationale: Mapped[str | None] = mapped_column(Text)
    model_answer_hint: Mapped[str | None] = mapped_column(Text)
    is_approved: Mapped[bool | None] = mapped_column(nullable=True)
    teacher_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    job: Mapped["AnalysisJob"] = relationship(back_populates="viva_questions")
    repository: Mapped["Repository"] = relationship(back_populates="viva_questions")

    __table_args__ = (
        Index("ix_viva_questions_job_id", "job_id"),
        Index("ix_viva_questions_type", "type"),
    )


async def get_session() -> AsyncSession:
    """Yield an async SQLAlchemy session."""
    async with AsyncSessionLocal() as session:
        yield session
