"""Repository chunking based on AST with safe fallbacks."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass

from app.schemas.chunk import Chunk, ChunkManifest
from app.schemas.manifest import FileEntry, RepoManifest

try:
    from tree_sitter import Language, Parser
    import tree_sitter_python
except ImportError:  # pragma: no cover - depends on runtime env
    Language = None
    Parser = None
    tree_sitter_python = None


ANALYZERS: dict[str, list[str]] = {
    "python": ["pylint", "radon", "bandit", "semgrep"],
    "javascript": ["eslint", "semgrep"],
    "typescript": ["eslint", "semgrep"],
    "java": ["semgrep"],
    "go": ["semgrep"],
    "unknown": ["semgrep"],
}

CONFIG_FILE_RE = re.compile(r"(docker-compose\.ya?ml|\.env|settings\..+|.*\.(ini|toml|yaml|yml|json))$", re.I)
DOC_EXTENSIONS = {".md", ".rst", ".txt", ".adoc"}
WINDOW_SIZE = 80
WINDOW_OVERLAP = 10
MAX_CHUNK_LINES = 200


@dataclass
class _NodeSpan:
    kind: str
    start_line: int
    end_line: int
    class_context: str | None = None


class RepoChunker:
    def __init__(self) -> None:
        self.max_chunks = int(os.getenv("MAX_LLM_CHUNKS", "120") or "120")

    def chunk(self, manifest: RepoManifest) -> ChunkManifest:
        chunks: list[Chunk] = []
        for file_entry in manifest.files:
            if len(chunks) >= self.max_chunks:
                break
            if self._is_doc_file(file_entry):
                continue
            if not file_entry.content:
                continue

            if self._is_config_file(file_entry.path):
                chunks.extend(self._build_config_chunks(file_entry))
                chunks = chunks[: self.max_chunks]
                continue

            ast_chunks = self._chunk_via_ast(file_entry)
            if ast_chunks:
                chunks.extend(ast_chunks)
            else:
                chunks.extend(self._chunk_sliding_window(file_entry))
            chunks = chunks[: self.max_chunks]

        return ChunkManifest(chunks=chunks)

    def _chunk_via_ast(self, file_entry: FileEntry) -> list[Chunk]:
        lang = self._normalize_lang(file_entry.language)
        if lang != "python":
            return []
        spans = self._python_treesitter_spans(file_entry.content or "")
        if not spans:
            return []
        return self._build_chunks_from_spans(file_entry, spans)

    def _python_treesitter_spans(self, content: str) -> list[_NodeSpan]:
        if not content.strip():
            return []
        if not (Parser and Language and tree_sitter_python):
            return []

        parser = Parser(Language(tree_sitter_python.language()))
        tree = parser.parse(content.encode("utf-8"))
        root = tree.root_node
        spans: list[_NodeSpan] = []

        for node in root.children:
            if node.type not in {"function_definition", "class_definition"}:
                continue
            kind = "function" if node.type == "function_definition" else "class"
            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            spans.append(_NodeSpan(kind=kind, start_line=start_line, end_line=end_line))

        return spans

    def _build_chunks_from_spans(self, file_entry: FileEntry, spans: list[_NodeSpan]) -> list[Chunk]:
        lines = (file_entry.content or "").splitlines()
        chunks: list[Chunk] = []
        imports = self._extract_top_imports(lines)
        lang = self._normalize_lang(file_entry.language)

        for span in spans:
            raw_lines = lines[span.start_line - 1 : span.end_line]
            chunks.extend(
                self._split_and_wrap(
                    file=file_entry.path,
                    lang=lang,
                    raw_lines=raw_lines,
                    start_line=span.start_line,
                    chunk_type=span.kind,
                    class_context=span.class_context,
                    imports=imports,
                )
            )

        return chunks

    def _chunk_sliding_window(self, file_entry: FileEntry) -> list[Chunk]:
        lines = (file_entry.content or "").splitlines()
        if not lines:
            return []
        imports = self._extract_top_imports(lines)
        lang = self._normalize_lang(file_entry.language)
        chunks: list[Chunk] = []
        step = WINDOW_SIZE - WINDOW_OVERLAP
        for start in range(0, len(lines), step):
            end = min(start + WINDOW_SIZE, len(lines))
            raw_lines = lines[start:end]
            chunks.extend(
                self._split_and_wrap(
                    file=file_entry.path,
                    lang=lang,
                    raw_lines=raw_lines,
                    start_line=start + 1,
                    chunk_type="window",
                    class_context=None,
                    imports=imports,
                )
            )
            if end == len(lines):
                break
        return chunks

    def _build_config_chunks(self, file_entry: FileEntry) -> list[Chunk]:
        lines = (file_entry.content or "").splitlines()
        imports = self._extract_top_imports(lines)
        return self._split_and_wrap(
            file=file_entry.path,
            lang=self._normalize_lang(file_entry.language),
            raw_lines=lines,
            start_line=1,
            chunk_type="config",
            class_context=None,
            imports=imports,
            analyzers=["semgrep"],
        )

    def _split_and_wrap(
        self,
        *,
        file: str,
        lang: str,
        raw_lines: list[str],
        start_line: int,
        chunk_type: str,
        class_context: str | None,
        imports: list[str],
        analyzers: list[str] | None = None,
    ) -> list[Chunk]:
        if not raw_lines:
            return []

        out: list[Chunk] = []
        offset = 0
        analyzers = analyzers or ANALYZERS.get(lang, ["semgrep"])
        while offset < len(raw_lines):
            segment = raw_lines[offset : offset + MAX_CHUNK_LINES]
            seg_start = start_line + offset
            seg_end = seg_start + len(segment) - 1
            raw_content = "\n".join(segment)
            hash_value = hashlib.sha256(raw_content.encode("utf-8")).hexdigest()
            header = self._build_header(
                file=file,
                lang=lang,
                class_context=class_context,
                imports=imports,
                start_line=seg_start,
                end_line=seg_end,
            )
            out.append(
                Chunk(
                    id=str(uuid.uuid4()),
                    file=file,
                    lang=lang,
                    start_line=seg_start,
                    end_line=seg_end,
                    content=f"{header}\n{raw_content}",
                    hash=hash_value,
                    type=chunk_type if chunk_type in {"function", "class", "window", "config"} else "window",
                    analyzers=analyzers,
                )
            )
            offset += MAX_CHUNK_LINES
        return out

    def _build_header(
        self,
        *,
        file: str,
        lang: str,
        class_context: str | None,
        imports: list[str],
        start_line: int,
        end_line: int,
    ) -> str:
        imports_preview = ", ".join(imports[:5]) if imports else "none"
        return "\n".join(
            [
                f"# filename: {file}",
                f"# language: {lang}",
                f"# class_context: {class_context or 'none'}",
                f"# imports: {imports_preview}",
                f"# lines: {start_line}-{end_line}",
            ]
        )

    def _extract_top_imports(self, lines: list[str]) -> list[str]:
        imports: list[str] = []
        for line in lines[:120]:
            text = line.strip()
            if text.startswith("import ") or text.startswith("from "):
                imports.append(text)
            if len(imports) >= 5:
                break
        return imports

    def _normalize_lang(self, language: str) -> str:
        value = language.lower()
        if "python" in value:
            return "python"
        if "javascript" in value:
            return "javascript"
        if "typescript" in value:
            return "typescript"
        if "java" in value:
            return "java"
        if value == "go":
            return "go"
        return "unknown"

    def _is_config_file(self, path: str) -> bool:
        return bool(CONFIG_FILE_RE.search(path))

    def _is_doc_file(self, file_entry: FileEntry) -> bool:
        path = file_entry.path.lower()
        if any(path.endswith(ext) for ext in DOC_EXTENSIONS):
            return True
        return "/docs/" in f"/{path}" or path.startswith("docs/")
