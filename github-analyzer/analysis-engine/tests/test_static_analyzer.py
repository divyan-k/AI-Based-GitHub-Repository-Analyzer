from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.modules.static_analyzer import StaticAnalyzer
from app.schemas.finding import Severity
from app.schemas.manifest import FileEntry, RepoManifest


class StaticAnalyzerTests(unittest.IsolatedAsyncioTestCase):
    async def test_analyze_returns_normalized_raw_findings(self) -> None:
        manifest = RepoManifest(
            files=[FileEntry(path="src/a.py", language="python", loc=20, content="print('x')")],
            languages={"python": 20},
            dep_graph={},
            total_loc=20,
            size_bytes=512,
            size_class="SMALL",
        )
        analyzer = StaticAnalyzer()

        async def fake_run_tool(tool: str, repo_path: str) -> tuple[str, list[dict]]:
            if tool == "radon":
                return tool, [{"src/a.py": [{"complexity": 12, "lineno": 7}]}]
            if tool == "bandit":
                return tool, [{"results": [{"filename": "src/a.py", "line_number": 2, "test_id": "B101", "issue_text": "assert used", "issue_severity": "LOW"}]}]
            if tool == "pylint":
                return tool, [{"path": "src/a.py", "line": 3, "symbol": "unused-import", "message": "unused", "type": "warning"}]
            return tool, []

        with patch.object(StaticAnalyzer, "_run_tool", new=AsyncMock(side_effect=fake_run_tool)):
            findings = await analyzer.analyze(manifest=manifest, repo_path=".")

        self.assertGreaterEqual(len(findings), 3)
        tools = {f.tool for f in findings}
        self.assertIn("radon", tools)
        self.assertIn("bandit", tools)
        self.assertIn("pylint", tools)
        radon = next(f for f in findings if f.tool == "radon")
        self.assertEqual(radon.severity, Severity.HIGH)


if __name__ == "__main__":
    unittest.main()
