import os
import sys
import unittest

# Allow running from repo root by adding analysis-engine to path.
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ENGINE_ROOT = os.path.join(ROOT, "analysis-engine")
if ENGINE_ROOT not in sys.path:
    sys.path.insert(0, ENGINE_ROOT)

from app.modules.aggregator import ResultAggregator
from app.modules.chunker import RepoChunker
from app.modules.viva_engine import VivaEngine
from app.schemas.finding import Category, RawFinding, Severity
from app.schemas.manifest import FileEntry, RepoManifest
from app.schemas.report import AggregatedResult


class TestUnits(unittest.TestCase):
    def test_chunker_ast_python_or_fallback(self):
        chunker = RepoChunker()
        manifest = RepoManifest(
            files=[
                FileEntry(
                    path="a.py",
                    language="python",
                    loc=6,
                    content="def add(a,b):\n    return a+b\n\n\ndef sub(a,b):\n    return a-b\n",
                )
            ],
            languages={"python": 6},
            dep_graph={},
            total_loc=6,
            size_bytes=100,
            size_class="SMALL",
        )
        cm = chunker.chunk(manifest)
        self.assertGreaterEqual(len(cm.chunks), 1)
        self.assertTrue(all(c.hash for c in cm.chunks))

    def test_aggregator_dedup_overlap(self):
        agg = ResultAggregator()
        manifest = RepoManifest(
            files=[FileEntry(path="a.py", language="python", loc=100, content="x=1")],
            languages={"python": 100},
            dep_graph={},
            total_loc=100,
            size_bytes=100,
            size_class="SMALL",
        )
        raw = [
            RawFinding(tool="pylint", file="a.py", line=10, rule_id="X", message="msg1", severity=Severity.LOW),
            RawFinding(tool="pylint", file="a.py", line=10, rule_id="X", message="msg1-dup", severity=Severity.MEDIUM),
        ]
        out = agg.aggregate(raw_findings=raw, llm_results=[], security_findings=[], manifest=manifest)
        self.assertGreaterEqual(len(out.findings), 1)
        # overlap should merge to 1 entry in same category+file+line
        same_line = [f for f in out.findings if f.file == "a.py" and f.line_start == 10]
        self.assertEqual(len(same_line), 1)

    def test_scoring_reasonable_bounds(self):
        agg = ResultAggregator()
        manifest = RepoManifest(
            files=[FileEntry(path="a.py", language="python", loc=100, content="x=1")],
            languages={"python": 100},
            dep_graph={},
            total_loc=100,
            size_bytes=100,
            size_class="SMALL",
        )
        raw = [RawFinding(tool="bandit", file="a.py", line=1, rule_id="B1", message="sec", severity=Severity.HIGH)]
        out = agg.aggregate(raw_findings=raw, llm_results=[], security_findings=[], manifest=manifest)
        self.assertGreaterEqual(out.repo_score, 0.0)
        self.assertLessEqual(out.repo_score, 100.0)

    def test_viva_validation_filters(self):
        engine = VivaEngine()
        manifest = RepoManifest(files=[], languages={}, dep_graph={}, total_loc=0, size_bytes=0, size_class="SMALL")
        aggregated = AggregatedResult(findings=[], file_scores={}, repo_score=0.0, doc_score=0.0)
        qs = engine.generate(aggregated_result=aggregated, manifest=manifest, min_questions=5)
        self.assertGreaterEqual(len(qs), 5)
        for q in qs:
            self.assertIn("?", q["question_text"])
            self.assertGreaterEqual(len(q["question_text"].split()), 5)
            self.assertTrue(q.get("type"))


if __name__ == "__main__":
    unittest.main()

