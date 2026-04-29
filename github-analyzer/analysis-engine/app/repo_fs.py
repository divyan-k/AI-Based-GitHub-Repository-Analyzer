from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.schemas.manifest import RepoManifest


def materialize_manifest(manifest: RepoManifest, repo_path: str) -> None:
    """Write manifest file contents to a repo directory (SMALL/sync path).

    Only writes files that include `content`.
    """
    root = Path(repo_path)
    root.mkdir(parents=True, exist_ok=True)
    for f in manifest.files:
        if not f.content:
            continue
        out_path = root / Path(f.path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Best-effort: keep UTF-8 text.
        out_path.write_text(f.content, encoding="utf-8", errors="ignore")


def ensure_git_checkout(repo_url: str, repo_path: str, *, depth: int = 1, timeout_seconds: int = 60) -> None:
    """Ensure repo_path contains a checkout via shallow git clone."""
    target = Path(repo_path)
    if target.exists() and any(target.iterdir()):
        return
    target.parent.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    # Use token if available to reduce GitHub rate limits for git operations.
    token = env.get("GITHUB_TOKEN") or ""
    url = repo_url
    if token and repo_url.startswith("https://github.com/"):
        # Avoid printing token in logs; used only for git transport.
        url = repo_url.replace("https://github.com/", f"https://{token}:x-oauth-basic@github.com/")

    cmd = [
        "git",
        "clone",
        "--depth",
        str(depth),
        "--single-branch",
        url,
        str(target),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout_seconds)

