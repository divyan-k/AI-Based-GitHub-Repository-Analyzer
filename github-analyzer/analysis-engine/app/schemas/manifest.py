"""Manifest schemas produced by repository ingestion."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class FileEntry(BaseModel):
    path: str
    language: str
    loc: int = Field(ge=0)
    content: str | None = None


class RepoManifest(BaseModel):
    files: list[FileEntry]
    languages: dict[str, int]
    dep_graph: dict[str, Any]
    total_loc: int = Field(ge=0)
    size_bytes: int = Field(ge=0)
    size_class: Literal["SMALL", "MEDIUM", "LARGE"]
