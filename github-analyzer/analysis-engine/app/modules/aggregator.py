"""Result aggregation, deduplication, and scoring."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.schemas.finding import Category, Finding, RawFinding, Severity
from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult, LLMChunkAnalysis, SecurityFinding

WEIGHTS = {
    Severity.CRITICAL: 25,
    Severity.HIGH: 12,
    Severity.MEDIUM: 5,
    Severity.LOW: 2,
    Severity.INFO: 0,
}


@dataclass
class _Candidate:
    file: str
    line_start: int
    line_end: int
    category: Category
    severity: Severity
    message: str
    confidence: float
    sources: list[str]
    trust_level: str
    origin: str


class ResultAggregator:
    def aggregate(
        self,
        raw_findings: list[RawFinding],
        llm_results: list[LLMChunkAnalysis],
        security_findings: list[SecurityFinding],
        manifest: RepoManifest,
    ) -> AggregatedResult:
        candidates = (
            self._from_raw(raw_findings)
            + self._from_llm(llm_results)
            + self._from_security(security_findings)
        )
        merged = self._merge_candidates(candidates)
        findings = [self._to_finding(c) for c in merged]

        file_scores = self._compute_file_scores(findings, manifest)
        repo_score = self._compute_repo_score(file_scores, manifest)
        doc_score = self._compute_doc_score(manifest)
        return AggregatedResult(findings=findings, file_scores=file_scores, repo_score=repo_score, doc_score=doc_score)

    def _from_raw(self, raw_findings: list[RawFinding]) -> list[_Candidate]:
        out: list[_Candidate] = []
        for f in raw_findings:
            out.append(
                _Candidate(
                    file=f.file,
                    line_start=f.line,
                    line_end=f.line,
                    category=self._category_for_tool(f.tool),
                    severity=f.severity,
                    message=f.message,
                    confidence=1.0,
                    sources=[f.tool],
                    trust_level="STATIC_ONLY",
                    origin="static",
                )
            )
        return out

    def _from_llm(self, llm_results: list[LLMChunkAnalysis]) -> list[_Candidate]:
        out: list[_Candidate] = []
        for chunk in llm_results:
            for issue in chunk.result.issues:
                out.append(
                    _Candidate(
                        file=issue.file or chunk.file,
                        line_start=issue.line_start,
                        line_end=issue.line_end,
                        category=Category.quality,
                        severity=issue.severity,
                        message=issue.message,
                        confidence=0.8,
                        sources=["llm"],
                        trust_level="LLM_ONLY",
                        origin="llm",
                    )
                )
        return out

    def _from_security(self, findings: list[SecurityFinding]) -> list[_Candidate]:
        out: list[_Candidate] = []
        for f in findings:
            out.append(
                _Candidate(
                    file=f.file,
                    line_start=f.line,
                    line_end=f.line,
                    category=Category.security,
                    severity=f.severity,
                    message=f.message,
                    confidence=1.0,
                    sources=[f.tool],
                    trust_level="STATIC_ONLY",
                    origin="security",
                )
            )
        return out

    def _merge_candidates(self, items: list[_Candidate]) -> list[_Candidate]:
        merged: list[_Candidate] = []
        for cand in items:
            existing = self._find_overlap(merged, cand)
            if existing is None:
                merged.append(cand)
                continue

            # Static tools are severity floor: LLM may escalate but never reduce.
            if existing.origin in {"static", "security"} and cand.origin == "llm":
                if WEIGHTS[cand.severity] > WEIGHTS[existing.severity]:
                    existing.severity = cand.severity
                existing.message = cand.message or existing.message  # prefer richer LLM message
                existing.confidence = 0.95
                existing.trust_level = "LLM_CORROBORATED"
            else:
                # Keep highest severity in all other cases.
                if WEIGHTS[cand.severity] > WEIGHTS[existing.severity]:
                    existing.severity = cand.severity
                    existing.message = cand.message
            for src in cand.sources:
                if src not in existing.sources:
                    existing.sources.append(src)
        return merged

    def _find_overlap(self, merged: list[_Candidate], candidate: _Candidate) -> _Candidate | None:
        for current in merged:
            if current.file != candidate.file or current.category != candidate.category:
                continue
            if max(current.line_start, candidate.line_start) <= min(current.line_end, candidate.line_end):
                return current
        return None

    def _to_finding(self, c: _Candidate) -> Finding:
        return Finding(
            id=str(uuid.uuid4()),
            file=c.file,
            line_start=c.line_start,
            line_end=c.line_end,
            category=c.category,
            severity=c.severity,
            message=c.message,
            confidence=max(0.0, min(c.confidence, 1.0)),
            sources=c.sources,
            trust_level=c.trust_level,  # type: ignore[arg-type]
        )

    def _compute_file_scores(self, findings: list[Finding], manifest: RepoManifest) -> dict[str, float]:
        loc_by_file = {f.path: max(f.loc, 1) for f in manifest.files}
        file_findings: dict[str, list[Finding]] = {}
        for f in findings:
            file_findings.setdefault(f.file, []).append(f)

        file_scores: dict[str, float] = {}
        for path, loc in loc_by_file.items():
            penalty = sum(WEIGHTS[item.severity] * item.confidence for item in file_findings.get(path, []))
            score = max(0.0, 100.0 - penalty / max(loc / 100.0, 1.0))
            file_scores[path] = round(score, 2)
        return file_scores

    def _compute_repo_score(self, file_scores: dict[str, float], manifest: RepoManifest) -> float:
        total_loc = max(manifest.total_loc, 1)
        weighted = 0.0
        for file_entry in manifest.files:
            score = file_scores.get(file_entry.path, 100.0)
            weighted += score * (file_entry.loc / total_loc)
        return round(weighted, 2)

    def _compute_doc_score(self, manifest: RepoManifest) -> float:
        docs = [f for f in manifest.files if f.path.lower().endswith((".md", ".rst", ".txt")) and (f.content or "").strip()]
        if not docs:
            return 0.0
        total_words = sum(len((d.content or "").split()) for d in docs)
        has_long_readme = any("readme" in d.path.lower() and len((d.content or "").split()) > 200 for d in docs)
        if has_long_readme:
            return 100.0
        return min(100.0, round((total_words / 200.0) * 100.0, 2))

    def _category_for_tool(self, tool: str) -> Category:
        t = tool.lower()
        if t in {"bandit", "semgrep"}:
            return Category.security
        if t in {"radon"}:
            return Category.complexity
        if t in {"pylint", "eslint"}:
            return Category.quality
        return Category.style
