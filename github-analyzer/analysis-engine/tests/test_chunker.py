from __future__ import annotations

import unittest

from app.modules.chunker import RepoChunker
from app.schemas.manifest import FileEntry, RepoManifest


def _python_file_with_many_functions() -> str:
    blocks: list[str] = ["import os", "import sys", ""]
    for i in range(1, 16):
        blocks.extend(
            [
                f"def func_{i}():",
                "    total = 0",
                "    for n in range(1, 11):",
                "        total += n",
                "    return total",
                "",
                "",
            ]
        )
    return "\n".join(blocks)


class RepoChunkerTests(unittest.TestCase):
    def test_chunks_python_file_with_ast_and_headers(self) -> None:
        content = _python_file_with_many_functions()
        manifest = RepoManifest(
            files=[FileEntry(path="src/example.py", language="python", loc=220, content=content)],
            languages={"python": 220},
            dep_graph={},
            total_loc=220,
            size_bytes=4096,
            size_class="SMALL",
        )

        chunker = RepoChunker()
        chunk_manifest = chunker.chunk(manifest)

        self.assertGreater(len(chunk_manifest.chunks), 0)
        first = chunk_manifest.chunks[0]
        self.assertTrue(first.content.startswith("# filename: src/example.py"))
        self.assertIn("# language: python", first.content)
        self.assertIn("# imports: import os, import sys", first.content)
        self.assertIn(first.type, {"function", "window"})
        self.assertIn("semgrep", first.analyzers)
        self.assertEqual(len(first.hash), 64)


if __name__ == "__main__":
    unittest.main()
