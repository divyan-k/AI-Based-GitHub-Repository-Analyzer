from __future__ import annotations

import unittest

from app.modules.aggregator import ResultAggregator
from app.schemas.finding import RawFinding, Severity
from app.schemas.manifest import FileEntry, RepoManifest
from app.schemas.report import LLMChunkAnalysis, LLMChunkResult, LLMIssue, SecurityFinding


class ResultAggregatorTests(unittest.TestCase):
    def test_aggregate_dedups_and_scores(self) -> None:
        manifest = RepoManifest(
            files=[
                FileEntry(path="src/a.py", language="python", loc=100, content="def a():\n    pass\n"),
                FileEntry(path="README.md", language="markdown", loc=250, content="word " * 220),
            ],
            languages={"python": 100, "markdown": 250},
            dep_graph={},
            total_loc=350,
            size_bytes=2048,
            size_class="SMALL",
        )

        raw_findings = [
            RawFinding(
                tool="pylint",
                file="src/a.py",
                line=10,
                rule_id="unused-import",
                message="unused import",
                severity=Severity.MEDIUM,
            )
        ]
        llm_results = [
            LLMChunkAnalysis(
                chunk_id="ch-1",
                file="src/a.py",
                chunk_hash="h1",
                result=LLMChunkResult(
                    issues=[
                        LLMIssue(
                            file="src/a.py",
                            line_start=10,
                            line_end=10,
                            severity=Severity.HIGH,
                            message="This could break under edge cases.",
                        )
                    ],
                    summary="summary",
                    doc_score=60,
                    complexity_note="note",
                    viva_seeds=[],
                ),
            )
        ]
        security_findings = [
            SecurityFinding(
                tool="detect-secrets",
                file="src/a.py",
                line=12,
                rule_id="AWS",
                message="secret",
                severity=Severity.CRITICAL,
                weight=25,
            )
        ]

        aggregator = ResultAggregator()
        result = aggregator.aggregate(raw_findings, llm_results, security_findings, manifest)

        self.assertGreaterEqual(len(result.findings), 2)
        corroborated = [f for f in result.findings if "pylint" in f.sources and "llm" in f.sources]
        self.assertEqual(len(corroborated), 1)
        self.assertEqual(corroborated[0].severity, Severity.HIGH)
        self.assertEqual(corroborated[0].trust_level, "LLM_CORROBORATED")
        self.assertIn("src/a.py", result.file_scores)
        self.assertGreaterEqual(result.repo_score, 0.0)
        self.assertEqual(result.doc_score, 100.0)


if __name__ == "__main__":
    unittest.main()
