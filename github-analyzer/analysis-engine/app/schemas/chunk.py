"""Chunking schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Chunk(BaseModel):
    id: str
    file: str
    lang: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    content: str
    hash: str
    type: Literal["function", "class", "window", "config"]
    analyzers: list[str]


class ChunkManifest(BaseModel):
    chunks: list[Chunk]
