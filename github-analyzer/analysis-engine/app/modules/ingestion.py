"""GitHub clone and tree ingestion."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from pygments.lexers import guess_lexer_for_filename
from pygments.util import ClassNotFound

from app.schemas.manifest import FileEntry, RepoManifest

try:
    import pygit2
except ImportError:  # pragma: no cover - exercised only in limited local envs
    pygit2 = None

REPO_URL_RE = re.compile(r"^https?://github\.com/(?P<owner>[^/\s]+)/(?P<repo>[^/\s]+?)(?:\.git)?/?$")
SKIP_DIR_MARKERS = (
    "node_modules",
    ".git",
    "vendor",
    "dist",
    "build",
    ".next",
    "coverage",
    "__pycache__",
)
SKIP_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".class",
    ".jar",
    ".pyc",
    ".lock",
}
DEPENDENCY_FILES = {
    "requirements.txt",
    "package.json",
    "pyproject.toml",
    "pom.xml",
    "go.mod",
    "cargo.toml",
    "composer.json",
}
SOURCE_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".java",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".cs",
    ".cpp",
    ".c",
    ".h",
    ".hpp",
}
TEXT_EXTENSIONS = SOURCE_EXTENSIONS | {
    ".md",
    ".rst",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".xml",
    ".sh",
    ".sql",
    ".dockerfile",
}


@dataclass(frozen=True)
class _TreeBlob:
    path: str
    size: int


class IngestionError(Exception):
    """Base ingestion error."""


class InvalidRepoURLError(IngestionError):
    """Raised when GitHub URL format is invalid."""


class RepoNotFoundError(IngestionError):
    """Raised when target repository does not exist."""


class RepoTooLargeError(IngestionError):
    """Raised when repository exceeds configured limits."""


class RepoIngester:
    def __init__(self) -> None:
        self.github_token = os.getenv("GITHUB_TOKEN", "")
        self.max_repo_size_mb = int(os.getenv("MAX_REPO_SIZE_MB", "200"))
        self.max_analyzed_files = int(os.getenv("MAX_ANALYZED_FILES", "250"))
        self.max_file_bytes = int(os.getenv("MAX_ANALYZED_FILE_BYTES", "120000"))

    async def ingest(self, url: str, job_id: str, *, hydrate_large_content: bool = True) -> RepoManifest:
        owner, repo = self._parse_repo_url(url)
        repo_meta = await self._fetch_repo_metadata(owner, repo)
        size_kb = int(repo_meta.get("size", 0))

        default_branch = str(repo_meta.get("default_branch") or "HEAD")
        file_count = await self._fetch_file_count(owner, repo, default_branch=default_branch)
        if size_kb > self.max_repo_size_mb * 1024 or file_count > 10000:
            raise RepoTooLargeError(f"Repository too large: {size_kb=}KB {file_count=}")

        use_shallow_clone = os.getenv("USE_SHALLOW_CLONE", "").strip().lower() in {"1", "true", "yes"}
        if file_count < 50 and not use_shallow_clone:
            try:
                files = await self._ingest_from_trees_api(
                    owner,
                    repo,
                    default_branch=default_branch,
                    hydrate_content=True,
                )
            except httpx.HTTPError:
                files = await self._ingest_from_shallow_clone(url, job_id)
        elif file_count < 50:
            try:
                files = await self._ingest_from_shallow_clone(url, job_id)
            except IngestionError as exc:
                if "pygit2" not in str(exc).lower():
                    raise
                files = await self._ingest_from_trees_api(
                    owner,
                    repo,
                    default_branch=default_branch,
                    hydrate_content=True,
                )
        else:
            files = await self._ingest_from_trees_api(
                owner,
                repo,
                default_branch=default_branch,
                hydrate_content=hydrate_large_content or file_count < 50,
            )

        languages: dict[str, int] = {}
        total_loc = 0
        for file_entry in files:
            total_loc += file_entry.loc
            languages[file_entry.language] = languages.get(file_entry.language, 0) + file_entry.loc

        dep_graph = self._parse_dep_graph(files)
        size_class = self._size_class(file_count=file_count, total_loc=total_loc)
        return RepoManifest(
            files=files,
            languages=languages,
            dep_graph=dep_graph,
            total_loc=total_loc,
            size_bytes=size_kb * 1024,
            size_class=size_class,
        )

    def _parse_repo_url(self, url: str) -> tuple[str, str]:
        match = REPO_URL_RE.match(url.strip())
        if not match:
            raise InvalidRepoURLError("URL must match github.com/{owner}/{repo}")
        owner = match.group("owner")
        repo = match.group("repo")
        return owner, repo

    async def _fetch_repo_metadata(self, owner: str, repo: str) -> dict[str, Any]:
        headers = self._github_headers()
        api_url = f"https://api.github.com/repos/{owner}/{repo}"
        async with httpx.AsyncClient(timeout=20.0) as client:
            head_resp = await client.head(api_url, headers=headers, follow_redirects=True)
            if head_resp.status_code == 404:
                raise RepoNotFoundError(f"Repository not found: {owner}/{repo}")
            head_resp.raise_for_status()

            get_resp = await client.get(api_url, headers=headers)
            if get_resp.status_code == 404:
                raise RepoNotFoundError(f"Repository not found: {owner}/{repo}")
            get_resp.raise_for_status()
            return get_resp.json()

    async def _fetch_file_count(self, owner: str, repo: str, default_branch: str = "HEAD") -> int:
        headers = self._github_headers()
        branch = quote(default_branch, safe="")
        tree_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(tree_url, headers=headers)
            resp.raise_for_status()
            tree = resp.json().get("tree", [])
            return sum(1 for node in tree if node.get("type") == "blob" and not self._should_skip(node.get("path", "")))

    async def _ingest_from_trees_api(
        self,
        owner: str,
        repo: str,
        default_branch: str = "HEAD",
        hydrate_content: bool = True,
    ) -> list[FileEntry]:
        headers = self._github_headers()
        branch = quote(default_branch, safe="")
        tree_url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
        async with httpx.AsyncClient(timeout=40.0) as client:
            tree_resp = await client.get(tree_url, headers=headers)
            tree_resp.raise_for_status()
            tree = tree_resp.json().get("tree", [])

            blobs: list[_TreeBlob] = []
            for node in tree:
                if node.get("type") != "blob":
                    continue
                path = node.get("path", "")
                if self._should_skip(path) or self._is_binary_or_generated(path):
                    continue
                blobs.append(_TreeBlob(path=path, size=int(node.get("size") or 0)))

            entries: list[FileEntry] = []
            selected = sorted(blobs, key=self._analysis_priority)[: self.max_analyzed_files]
            selected_paths = {blob.path for blob in selected}

            for blob in selected:
                content = await self._fetch_raw_file(client, owner, repo, default_branch, blob) if hydrate_content else ""
                loc = self._loc(content)
                entries.append(
                    FileEntry(
                        path=blob.path,
                        language=self._detect_language(blob.path, content),
                        loc=loc,
                        content=content or None,
                    )
                )

            # Keep a lightweight inventory of the rest so reports still show scale,
            # but do not attempt expensive LLM analysis on files without content.
            for blob in blobs:
                if blob.path in selected_paths:
                    continue
                entries.append(FileEntry(path=blob.path, language=self._detect_language(blob.path), loc=0, content=None))
            return entries

    async def _fetch_raw_file(
        self,
        client: httpx.AsyncClient,
        owner: str,
        repo: str,
        default_branch: str,
        blob: _TreeBlob,
    ) -> str:
        if blob.size > self.max_file_bytes:
            return ""
        branch = quote(default_branch, safe="")
        path = quote(blob.path, safe="/")
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
        try:
            resp = await client.get(raw_url, headers=self._github_headers(), timeout=20.0)
            resp.raise_for_status()
        except httpx.HTTPError:
            return ""
        if "\x00" in resp.text[:1000]:
            return ""
        return resp.text

    async def _ingest_from_shallow_clone(self, url: str, job_id: str) -> list[FileEntry]:
        if pygit2 is None:
            raise IngestionError("pygit2 is required for shallow clone ingestion")

        root = Path(os.getenv("ANALYSIS_WORKDIR", tempfile.gettempdir())) / job_id
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True, exist_ok=True)

        clone_target = root / "repo"
        pygit2.clone_repository(url, str(clone_target), bare=False, depth=1)

        entries: list[FileEntry] = []
        for file_path in clone_target.rglob("*"):
            if not file_path.is_file():
                continue
            rel_path = file_path.relative_to(clone_target).as_posix()
            if self._should_skip(rel_path):
                continue

            content = self._read_text(file_path)
            loc = self._loc(content)
            lang = self._detect_language(rel_path, content)
            entries.append(FileEntry(path=rel_path, language=lang, loc=loc, content=content))

        return entries

    def _detect_language(self, path: str, content: str = "") -> str:
        try:
            lexer = guess_lexer_for_filename(path, content or "\n")
            return lexer.name.lower()
        except ClassNotFound:
            return "unknown"

    def _loc(self, content: str) -> int:
        if not content:
            return 0
        return sum(1 for line in content.splitlines() if line.strip())

    def _read_text(self, file_path: Path) -> str:
        try:
            return file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return file_path.read_text(encoding="latin-1", errors="ignore")
        except OSError:
            return ""

    def _parse_dep_graph(self, files: list[FileEntry]) -> dict[str, Any]:
        dep_graph: dict[str, Any] = {}
        for file_entry in files:
            path = file_entry.path
            content = file_entry.content or ""
            if path.endswith("requirements.txt"):
                dep_graph["python"] = self._parse_requirements(content)
            elif path.endswith("package.json"):
                dep_graph["node"] = self._parse_package_json(content)
            elif path.endswith("go.mod"):
                dep_graph["go"] = self._parse_go_mod(content)
            elif path.endswith("pom.xml"):
                dep_graph["java"] = {"manifest": "pom.xml detected"}
        return dep_graph

    def _parse_requirements(self, content: str) -> list[str]:
        out: list[str] = []
        for line in content.splitlines():
            item = line.strip()
            if not item or item.startswith("#"):
                continue
            out.append(item)
        return out

    def _parse_package_json(self, content: str) -> dict[str, Any]:
        try:
            parsed = json.loads(content or "{}")
        except json.JSONDecodeError:
            return {}
        return {
            "dependencies": parsed.get("dependencies", {}),
            "devDependencies": parsed.get("devDependencies", {}),
        }

    def _parse_go_mod(self, content: str) -> list[str]:
        deps: list[str] = []
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("require ") and len(stripped.split()) >= 2:
                deps.append(stripped.split()[1])
        return deps

    def _should_skip(self, path: str) -> bool:
        normalized = path.replace("\\", "/")
        return any(marker in normalized.split("/") for marker in SKIP_DIR_MARKERS)

    def _is_binary_or_generated(self, path: str) -> bool:
        suffix = Path(path).suffix.lower()
        return suffix in SKIP_EXTENSIONS

    def _analysis_priority(self, blob: _TreeBlob) -> tuple[int, int, str]:
        path = blob.path.replace("\\", "/")
        name = Path(path).name.lower()
        suffix = Path(path).suffix.lower()
        depth = path.count("/")

        if name in DEPENDENCY_FILES:
            bucket = 0
        elif name == "dockerfile":
            bucket = 0
        elif suffix in SOURCE_EXTENSIONS and any(part in {"app", "src", "lib", "server", "api"} for part in path.split("/")):
            bucket = 1
        elif suffix in SOURCE_EXTENSIONS:
            bucket = 2
        elif name.startswith("readme") or suffix in {".md", ".rst"}:
            bucket = 3
        elif suffix in TEXT_EXTENSIONS:
            bucket = 4
        else:
            bucket = 9
        return (bucket, depth, path)

    def _size_class(self, file_count: int, total_loc: int) -> str:
        if file_count < 50 and total_loc < 500:
            return "SMALL"
        if file_count <= 500:
            return "MEDIUM"
        return "LARGE"

    def _github_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json"}
        if self.github_token:
            headers["Authorization"] = f"Bearer {self.github_token}"
        return headers
