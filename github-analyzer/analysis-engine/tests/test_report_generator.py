import unittest

from app.modules.report_generator import ReportGenerator
from app.schemas.manifest import RepoManifest
from app.schemas.report import AggregatedResult


class TestReportGenerator(unittest.IsolatedAsyncioTestCase):
    async def test_generate_outputs_json_and_markdown(self):
        gen = ReportGenerator()

        manifest = RepoManifest(
            files=[],
            languages={"python": 120, "markdown": 30},
            dep_graph={},
            total_loc=150,
            size_bytes=2048,
            size_class="SMALL",
        )

        aggregated = AggregatedResult(findings=[], file_scores={"a.py": 80.0}, repo_score=75.0, doc_score=60.0)

        viva_questions = [
            {
                "question_text": "What does this project do?",
                "type": "GENERAL",
                "difficulty": 2,
                "target_file": None,
                "target_lines": [],
            }
        ]

        payload = await gen.generate(aggregated, viva_questions, manifest)

        self.assertIn("manifest", payload.json_report)
        self.assertIn("aggregated_result", payload.json_report)
        self.assertIn("viva_questions", payload.json_report)
        self.assertIsInstance(payload.markdown_report, str)
        self.assertIn("## Overview", payload.markdown_report)
        self.assertIn("## Executive Summary", payload.markdown_report)
        self.assertIsInstance(payload.exec_summary, str)

