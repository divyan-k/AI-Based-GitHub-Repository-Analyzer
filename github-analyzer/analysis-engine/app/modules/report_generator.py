"""Report generator.

Generates:
- a JSON report combining aggregated findings + repo stats + viva questions
- a Markdown report via Jinja2 template
- an executive summary via a local Ollama-hosted model using the OpenAI-compatible API
"""

from __future__ import annotations

import os
from typing import Any

from jinja2 import Template
try:
    from openai import AsyncOpenAI
except ImportError:  # pragma: no cover - dependency install state varies by env
    AsyncOpenAI = None  # type: ignore[assignment]

from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult, ReportPayload


MARKDOWN_TEMPLATE = Template(
    """# Repository Analysis Report

## Overview
- **Total LOC**: {{ manifest.total_loc }}
- **Repo size class**: {{ manifest.size_class }}
- **Top languages**: {{ top_languages }}

## Quality Score
- **Repo score**: {{ aggregated.repo_score }}
- **File coverage**: {{ aggregated.file_scores | length }} files scored

## Security Findings
- **Total findings**: {{ aggregated.findings | length }}
- **High/Critical**: {{ high_crit_count }}

## Documentation Score
- **Doc score**: {{ aggregated.doc_score }}

## File-level Breakdown
{% if aggregated.file_scores %}
{% for path, score in file_scores_sorted %}
- `{{ path }}`: {{ score }}
{% endfor %}
{% else %}
- (no per-file scores)
{% endif %}

## Viva Questions
{% if viva_questions %}
{% for q in viva_questions %}
- **Q**: {{ q.question_text }}
  - **type**: {{ q.type }}
  - **difficulty**: {{ q.difficulty }}
  - **target**: {{ q.target_file or "n/a" }} {{ q.target_lines or [] }}
{% endfor %}
{% else %}
- (no questions)
{% endif %}

## Executive Summary
{{ exec_summary }}
"""
)


class ReportGenerator:
    def __init__(self) -> None:
        self.base_url = os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434/v1").strip()
        self.model = os.getenv("OLLAMA_MODEL", "gemma2:9b").strip()
        self.api_key = os.getenv("OPENAI_API_KEY", "ollama").strip() or "ollama"
        self._client = (
            AsyncOpenAI(api_key=self.api_key, base_url=self.base_url, timeout=60.0)
            if AsyncOpenAI is not None
            else None
        )

    async def generate(
        self,
        aggregated_result: AggregatedResult,
        viva_questions: list[Any],
        manifest: RepoManifest,
    ) -> ReportPayload:
        top_langs = sorted(manifest.languages.items(), key=lambda kv: kv[1], reverse=True)[:5]
        top_languages = ", ".join([f"{k} ({v})" for k, v in top_langs]) if top_langs else "n/a"

        high_crit_count = sum(
            1
            for f in aggregated_result.findings
            if getattr(f, "severity", "").upper() in {"HIGH", "CRITICAL"}
        )

        file_scores_sorted = sorted(
            aggregated_result.file_scores.items(), key=lambda kv: kv[1], reverse=True
        )[:50]

        json_report = {
            "manifest": manifest.model_dump(),
            "aggregated_result": aggregated_result.model_dump(),
            "viva_questions": [self._serialize_question(q) for q in viva_questions],
        }

        exec_summary = await self._llm_exec_summary(aggregated_result, manifest)

        markdown_report = MARKDOWN_TEMPLATE.render(
            manifest=manifest,
            aggregated=aggregated_result,
            top_languages=top_languages,
            high_crit_count=high_crit_count,
            file_scores_sorted=file_scores_sorted,
            viva_questions=[self._serialize_question(q) for q in viva_questions],
            exec_summary=exec_summary,
        )

        return ReportPayload(
            json_report=json_report,
            markdown_report=markdown_report,
            exec_summary=exec_summary,
        )

    def _serialize_question(self, q: Any) -> dict:
        if isinstance(q, dict):
            return q
        return {
            "id": getattr(q, "id", None),
            "question_text": getattr(q, "question_text", None),
            "type": getattr(q, "type", None),
            "difficulty": getattr(q, "difficulty", None),
            "target_file": getattr(q, "target_file", None),
            "target_lines": getattr(q, "target_lines", None) or [],
            "rationale": getattr(q, "rationale", None),
            "model_answer_hint": getattr(q, "model_answer_hint", None),
            "is_approved": getattr(q, "is_approved", None),
            "teacher_note": getattr(q, "teacher_note", None),
        }

    async def _llm_exec_summary(self, aggregated: AggregatedResult, manifest: RepoManifest) -> str:
        if not self.model or self._client is None:
            return self._fallback_summary(aggregated, manifest)

        top_findings = aggregated.findings[:10]
        finding_lines = []
        for f in top_findings:
            finding_lines.append(
                f"- {getattr(f, 'severity', 'UNKNOWN')}: {getattr(f, 'message', '')} "
                f"({getattr(f, 'file', 'n/a')}:{getattr(f, 'line_start', 0)})"
            )

        prompt = (
            "Write exactly 3 short paragraphs for a teacher.\n"
            "Cover what the project does, code quality highlights, and the main risks worth addressing.\n\n"
            f"Repo stats: total_loc={manifest.total_loc}, size_class={manifest.size_class}, "
            f"repo_score={aggregated.repo_score}, doc_score={aggregated.doc_score}\n\n"
            "Top findings:\n" + "\n".join(finding_lines)
        )

        try:
            response = await self._client.chat.completions.create(
                model=self.model,
                temperature=0.2,
                max_tokens=400,
                messages=[
                    {"role": "system", "content": "You are a Senior Security Researcher."},
                    {"role": "user", "content": prompt},
                ],
            )
            text = response.choices[0].message.content or ""
        except Exception:
            return self._fallback_summary(aggregated, manifest)

        return text.strip() or self._fallback_summary(aggregated, manifest)

    def _fallback_summary(self, aggregated: AggregatedResult, manifest: RepoManifest) -> str:
        return (
            "This repository was analyzed for code quality, security, and documentation. "
            f"It contains approximately {manifest.total_loc} lines of code and is classified as "
            f"{manifest.size_class}.\n\n"
            f"Overall quality score is {aggregated.repo_score:.1f}/100 with a documentation score "
            f"of {aggregated.doc_score:.1f}/100. The analysis identified "
            f"{len(aggregated.findings)} notable findings.\n\n"
            "Recommended next steps: address the highest-severity findings first, then improve "
            "readability and documentation in the lowest-scoring files."
        )
