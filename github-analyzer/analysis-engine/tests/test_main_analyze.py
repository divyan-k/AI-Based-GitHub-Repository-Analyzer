from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.schemas.chunk import Chunk, ChunkManifest
from app.schemas.finding import Category, Finding, RawFinding, Severity
from app.schemas.manifest import FileEntry, RepoManifest
from app.schemas.report import AggregatedResult, LLMChunkResult, SecurityFinding


class AnalyzeEndpointTests(unittest.TestCase):
    def test_analyze_includes_static_findings_for_sync(self) -> None:
        manifest = RepoManifest(
            files=[FileEntry(path="src/app.py", language="python", loc=10, content="print('ok')")],
            languages={"python": 10},
            dep_graph={},
            total_loc=10,
            size_bytes=1024,
            size_class="SMALL",
        )
        static_findings = [
            RawFinding(
                tool="pylint",
                file="src/app.py",
                line=1,
                rule_id="unused-import",
                message="Unused import",
                severity=Severity.LOW,
            )
        ]
        security_findings = [
            SecurityFinding(
                tool="detect-secrets",
                file="src/app.py",
                line=10,
                rule_id="AWS Access Key",
                message="Potential secret detected",
                severity=Severity.CRITICAL,
                weight=25,
                cvss=None,
            )
        ]
        chunk_manifest = ChunkManifest(
            chunks=[
                Chunk(
                    id="ch-1",
                    file="src/app.py",
                    lang="python",
                    start_line=1,
                    end_line=5,
                    content="print('ok')",
                    hash="h1",
                    type="function",
                    analyzers=["semgrep"],
                )
            ]
        )
        llm_result = LLMChunkResult(
            summary="Looks fine",
            doc_score=80.0,
            complexity_note="Low complexity",
            viva_seeds=["Explain this function"],
            status="SUCCESS",
        )
        aggregated_result = AggregatedResult(
            findings=[
                Finding(
                    id="f1",
                    file="src/app.py",
                    line_start=1,
                    line_end=1,
                    category=Category.quality,
                    severity=Severity.HIGH,
                    message="Merged result",
                    confidence=0.95,
                    sources=["pylint", "llm"],
                    trust_level="LLM_CORROBORATED",
                )
            ],
            file_scores={"src/app.py": 88.5},
            repo_score=88.5,
            doc_score=70.0,
        )

        with patch("app.main.ingester.ingest", new=AsyncMock(return_value=manifest)), patch(
            "app.main.Path.exists", return_value=True
        ), patch(
            "app.main.chunker.chunk", return_value=chunk_manifest
        ), patch("app.main.static_analyzer.analyze", new=AsyncMock(return_value=static_findings)), patch(
            "app.main.security_scanner.scan", new=AsyncMock(return_value=security_findings)
        ), patch(
            "app.main.llm_processor.process_chunk", new=AsyncMock(return_value=llm_result)
        ), patch(
            "app.main.aggregator.aggregate", return_value=aggregated_result
        ), patch(
            "app.main.static_analyzer.partial_tools", new={"semgrep"}
        ), patch(
            "app.main.static_analyzer.pylint_score", new=8.7
        ):
            client = TestClient(app)
            resp = client.post("/analyze", json={"github_url": "https://github.com/octocat/Hello-World", "job_id": "jid-1"})

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["mode"], "sync")
        self.assertEqual(payload["job_id"], "jid-1")
        self.assertEqual(len(payload["static_findings"]), 1)
        self.assertEqual(len(payload["security_findings"]), 1)
        self.assertEqual(len(payload["llm_chunk_results"]), 1)
        self.assertEqual(payload["llm_chunk_results"][0]["chunk_id"], "ch-1")
        self.assertEqual(payload["llm_chunk_results"][0]["result"]["summary"], "Looks fine")
        self.assertEqual(payload["aggregated_result"]["repo_score"], 88.5)
        self.assertEqual(payload["aggregated_result"]["doc_score"], 70.0)
        self.assertEqual(len(payload["aggregated_result"]["findings"]), 1)
        self.assertEqual(payload["security_findings"][0]["tool"], "detect-secrets")
        self.assertEqual(payload["partial_static_tools"], ["semgrep"])
        self.assertEqual(payload["pylint_score"], 8.7)

    def test_analyze_dispatches_async_job_for_non_small_repo(self) -> None:
        manifest = RepoManifest(
            files=[FileEntry(path="src/a.py", language="python", loc=600, content="print('x')")],
            languages={"python": 600},
            dep_graph={"python": ["fastapi"]},
            total_loc=600,
            size_bytes=4096,
            size_class="MEDIUM",
        )
        fake_async_result = type("R", (), {"id": "task-123"})()

        with patch("app.main.ingester.ingest", new=AsyncMock(return_value=manifest)), patch(
            "app.main.analyze_repo.delay", return_value=fake_async_result
        ) as delay_mock:
            client = TestClient(app)
            resp = client.post("/analyze", json={"github_url": "https://github.com/octocat/Hello-World", "job_id": "jid-async"})

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["mode"], "async")
        self.assertEqual(payload["status"], "PENDING")
        self.assertEqual(payload["job_id"], "jid-async")
        self.assertEqual(payload["task_id"], "task-123")
        self.assertEqual(payload["stream_url"], "/jobs/jid-async/stream")
        self.assertEqual(payload["result_url"], "/repos/jid-async/results")
        delay_mock.assert_called_once_with(job_id="jid-async", repo_url="https://github.com/octocat/Hello-World", options={})

    def test_internal_chunk_endpoint_returns_llm_result(self) -> None:
        chunk = {
            "id": "c1",
            "file": "src/app.py",
            "lang": "python",
            "start_line": 1,
            "end_line": 3,
            "content": "print('ok')",
            "hash": "h1",
            "type": "function",
            "analyzers": ["semgrep"],
        }
        with patch("app.main.llm_processor.process_chunk", new=AsyncMock(return_value=LLMChunkResult(summary="ok", doc_score=77.0))):
            client = TestClient(app)
            resp = client.post("/internal/chunk", json={"job_id": "j1", "chunk": chunk, "static_findings": []})

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["summary"], "ok")
        self.assertEqual(payload["doc_score"], 77.0)

    def test_internal_progress_uses_worker_state(self) -> None:
        with patch("app.main.get_job_status", new=AsyncMock(return_value=None)), patch.dict(
            "app.main.JOB_STATE", {"job-x": {"status": "AGGREGATING"}}, clear=True
        ):
            client = TestClient(app)
            resp = client.get("/internal/job/job-x/progress")

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload["job_id"], "job-x")
        self.assertEqual(payload["status"], "AGGREGATING")
        self.assertEqual(payload["progress_pct"], 80)


if __name__ == "__main__":
    unittest.main()
