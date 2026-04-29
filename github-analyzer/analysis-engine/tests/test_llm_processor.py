from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.modules.llm_processor import LLMProcessor, _strip_json_fence
from app.schemas.chunk import Chunk
from app.schemas.finding import RawFinding, Severity
from app.schemas.report import LLMChunkResult


class LLMProcessorTests(unittest.IsolatedAsyncioTestCase):
    def test_strip_json_fence(self) -> None:
        raw = '{"a": 1}'
        self.assertEqual(_strip_json_fence(raw), raw)
        self.assertEqual(_strip_json_fence("```json\n{\"a\": 1}\n```"), '{"a": 1}')

    async def test_process_chunk_uses_cache_then_model(self) -> None:
        processor = LLMProcessor()
        chunk = Chunk(
            id="c1",
            file="src/a.py",
            lang="python",
            start_line=1,
            end_line=10,
            content="print('x')",
            hash="abc123",
            type="function",
            analyzers=["semgrep"],
        )
        static_findings = [
            RawFinding(
                tool="pylint",
                file="src/a.py",
                line=3,
                rule_id="unused-import",
                message="unused import",
                severity=Severity.LOW,
            )
        ]

        generated = LLMChunkResult(
            summary="ok",
            doc_score=70.0,
            complexity_note="fine",
            viva_seeds=["q1"],
            status="SUCCESS",
        )

        with patch("app.modules.llm_processor.get_chunk_cache", new=AsyncMock(return_value=None)), patch(
            "app.modules.llm_processor.set_chunk_cache", new=AsyncMock()
        ) as set_cache, patch.object(LLMProcessor, "_invoke_model", new=AsyncMock(return_value=generated)):
            result = await processor.process_chunk(chunk=chunk, static_findings=static_findings)

        self.assertEqual(result.summary, "ok")
        set_cache.assert_awaited_once()

        with patch("app.modules.llm_processor.get_chunk_cache", new=AsyncMock(return_value=generated)), patch(
            "app.modules.llm_processor.set_chunk_cache", new=AsyncMock()
        ) as set_cache_2:
            cached_result = await processor.process_chunk(chunk=chunk, static_findings=static_findings)

        self.assertEqual(cached_result.summary, "ok")
        set_cache_2.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
