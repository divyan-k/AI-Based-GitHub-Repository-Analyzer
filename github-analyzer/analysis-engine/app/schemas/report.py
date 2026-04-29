"""Report/security schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.finding import Finding, Severity


class LLMIssue(BaseModel):
    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    severity: Severity
    message: str


class LLMChunkResult(BaseModel):
    issues: list[LLMIssue] = Field(default_factory=list)
    summary: str = ""
    doc_score: float = Field(default=0.0, ge=0.0, le=100.0)
    complexity_note: str = ""
    viva_seeds: list[str] = Field(default_factory=list)
    status: str = "SUCCESS"
    error: str | None = None


class LLMChunkAnalysis(BaseModel):
    chunk_id: str
    file: str
    chunk_hash: str
    result: LLMChunkResult


class SecurityFinding(BaseModel):
    tool: str
    file: str
    line: int = Field(ge=1)
    rule_id: str
    message: str
    severity: Severity
    weight: int = Field(ge=0)
    cvss: float | None = None


class AggregatedResult(BaseModel):
    findings: list[Finding] = Field(default_factory=list)
    file_scores: dict[str, float] = Field(default_factory=dict)
    repo_score: float = 0.0
    doc_score: float = 0.0


class ReportPayload(BaseModel):
    json_report: dict
    markdown_report: str
    exec_summary: str
