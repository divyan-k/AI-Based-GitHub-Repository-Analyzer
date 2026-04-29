"""Chunk-level LLM processor with Redis caching and retries."""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

try:
    from openai import AsyncOpenAI
except ImportError:  # pragma: no cover - dependency install state varies by env
    AsyncOpenAI = None  # type: ignore[assignment]

from app.cache import get_chunk_cache, set_chunk_cache
from app.schemas.chunk import Chunk
from app.schemas.finding import RawFinding, Severity
from app.schemas.report import LLMChunkResult, LLMIssue

OLLAMA_BASE_URL = "http://host.docker.internal:11434/v1"
OLLAMA_MODEL = "gemma2:9b"
REQUEST_TIMEOUT_SECONDS = 30


def _strip_json_fence(payload: str) -> str:
    text = payload.strip()
    m = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text, re.IGNORECASE)
    return m.group(1).strip() if m else text


class LLMProcessor:
    def __init__(self) -> None:
        self.base_url = os.getenv("OLLAMA_BASE_URL", OLLAMA_BASE_URL).strip()
        self.model = os.getenv("OLLAMA_MODEL", OLLAMA_MODEL).strip()
        self.api_key = os.getenv("OPENAI_API_KEY", "ollama").strip() or "ollama"
        conc = max(1, int(os.getenv("LLM_CONCURRENCY", "5") or "5"))
        self._semaphore = asyncio.Semaphore(conc)
        self._client = (
            AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if AsyncOpenAI is not None
            else None
        )

    async def process_chunk(self, chunk: Chunk, static_findings: list[RawFinding]) -> LLMChunkResult:
        cached = await get_chunk_cache(chunk.hash)
        if cached is not None:
            return cached

        findings_context = [
            f for f in static_findings if chunk.file == f.file and chunk.start_line <= f.line <= chunk.end_line
        ]

        try:
            result = await self._call_with_retries(chunk=chunk, static_findings=findings_context)
        except Exception as exc:
            return LLMChunkResult(status="FAILED", error=str(exc))

        await set_chunk_cache(chunk.hash, result)
        return result

    async def _call_with_retries(self, chunk: Chunk, static_findings: list[RawFinding]) -> LLMChunkResult:
        rate_retry_delays = [2, 4, 8]
        timeout_retries = 2
        timeout_count = 0
        rate_retry_count = 0

        while True:
            try:
                async with self._semaphore:
                    return await asyncio.wait_for(
                        self._invoke_model(chunk=chunk, static_findings=static_findings),
                        timeout=REQUEST_TIMEOUT_SECONDS,
                    )
            except asyncio.TimeoutError:
                timeout_count += 1
                if timeout_count > timeout_retries:
                    raise RuntimeError("LLM timeout after retries")
            except Exception as exc:
                status_code = getattr(exc, "status_code", None) or getattr(
                    getattr(exc, "response", None), "status_code", None
                )
                if status_code == 429 and rate_retry_count < len(rate_retry_delays):
                    await asyncio.sleep(rate_retry_delays[rate_retry_count])
                    rate_retry_count += 1
                    continue
                raise

    def _chunk_user_payload(self, chunk: Chunk, static_findings: list[RawFinding]) -> dict[str, Any]:
        static_context = [
            {
                "tool": f.tool,
                "line": f.line,
                "rule_id": f.rule_id,
                "message": f.message,
                "severity": f.severity.value if isinstance(f.severity, Severity) else str(f.severity),
            }
            for f in static_findings
        ]
        return {
            "chunk": {
                "file": chunk.file,
                "language": chunk.lang,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "content": chunk.content,
            },
            "static_context": static_context,
        }

    async def _invoke_model(self, chunk: Chunk, static_findings: list[RawFinding]) -> LLMChunkResult:
        if self._client is None:
            return self._fallback_result(chunk, static_findings)
        system_prompt = (
            "You are a Senior Security Researcher performing repository analysis. "
            "Focus on exploitability, unsafe design choices, input validation gaps, "
            "authn/authz weaknesses, insecure defaults, data exposure, and code quality risks. "
            "Return strict JSON only with keys: "
            "issues, summary, doc_score, complexity_note, viva_seeds. "
            "No markdown fences, no commentary."
        )
        user_prompt = self._chunk_user_payload(chunk, static_findings)
        response = await self._client.chat.completions.create(
            model=self.model,
            temperature=0,
            max_tokens=1024,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_prompt)},
            ],
        )
        raw = response.choices[0].message.content or ""
        data = self._safe_parse_json(_strip_json_fence(raw.strip()))
        if data is None:
            return self._fallback_result(chunk, static_findings)
        return self._to_result(data)

    def _to_result(self, data: dict[str, Any]) -> LLMChunkResult:
        issues: list[LLMIssue] = []
        for issue in data.get("issues", []):
            if not isinstance(issue, dict):
                continue
            sev = issue.get("severity", "LOW")
            try:
                severity = Severity(str(sev).upper())
            except ValueError:
                severity = Severity.LOW
            issues.append(
                LLMIssue(
                    file=str(issue.get("file", "")),
                    line_start=max(int(issue.get("line_start", 1)), 1),
                    line_end=max(int(issue.get("line_end", issue.get("line_start", 1))), 1),
                    severity=severity,
                    message=str(issue.get("message", "")),
                )
            )

        return LLMChunkResult(
            issues=issues,
            summary=str(data.get("summary", "")),
            doc_score=float(data.get("doc_score", 0.0)),
            complexity_note=str(data.get("complexity_note", "")),
            viva_seeds=[str(x) for x in data.get("viva_seeds", []) if isinstance(x, (str, int, float))],
            status="SUCCESS",
            error=None,
        )

    def _safe_parse_json(self, payload: str) -> dict[str, Any] | None:
        try:
            value = json.loads(payload)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    def _fallback_result(self, chunk: Chunk, static_findings: list[RawFinding]) -> LLMChunkResult:
        issues = [
            LLMIssue(
                file=f.file,
                line_start=f.line,
                line_end=f.line,
                severity=f.severity,
                message=f.message,
            )
            for f in static_findings[:5]
        ]
        seeds = [f"Explain issue at line {f.line}" for f in static_findings[:5]]
        return LLMChunkResult(
            issues=issues,
            summary=f"Chunk analysis for {chunk.file}:{chunk.start_line}-{chunk.end_line}",
            doc_score=50.0,
            complexity_note="Fallback analysis used.",
            viva_seeds=seeds,
            status="SUCCESS",
        )
