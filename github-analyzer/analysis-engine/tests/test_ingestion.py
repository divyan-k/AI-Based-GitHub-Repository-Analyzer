from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app.modules.ingestion import RepoIngester
from app.schemas.manifest import FileEntry


class RepoIngesterTests(unittest.IsolatedAsyncioTestCase):
    async def test_ingest_small_public_repo_returns_manifest(self) -> None:
        ingester = RepoIngester()
        url = "https://github.com/octocat/Hello-World"

        with patch.object(RepoIngester, "_fetch_repo_metadata", new=AsyncMock(return_value={"size": 5})), patch.object(
            RepoIngester, "_fetch_file_count", new=AsyncMock(return_value=3)
        ), patch.object(
            RepoIngester,
            "_ingest_from_shallow_clone",
            new=AsyncMock(
                return_value=[
                    FileEntry(path="README.md", language="markdown", loc=3, content="# hello\nx\ny\n"),
                    FileEntry(path="requirements.txt", language="text only", loc=2, content="fastapi\nhttpx\n"),
                ]
            ),
        ):
            manifest = await ingester.ingest(url=url, job_id="test-job-1")

        self.assertEqual(manifest.size_class, "SMALL")
        self.assertEqual(manifest.total_loc, 5)
        self.assertGreaterEqual(manifest.size_bytes, 0)
        self.assertIn("text only", manifest.languages)
        self.assertIn("python", manifest.dep_graph)


if __name__ == "__main__":
    unittest.main()
