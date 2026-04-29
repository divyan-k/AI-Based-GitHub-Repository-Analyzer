"""Finding schemas for static and normalized findings."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class Category(str, Enum):
    security = "security"
    quality = "quality"
    complexity = "complexity"
    documentation = "documentation"
    style = "style"


class RawFinding(BaseModel):
    tool: str
    file: str
    line: int = Field(ge=1)
    rule_id: str
    message: str
    severity: Severity


class Finding(BaseModel):
    id: str
    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    category: Category
    severity: Severity
    message: str
    confidence: float = Field(ge=0.0, le=1.0)
    sources: list[str]
    trust_level: Literal["STATIC_ONLY", "LLM_CORROBORATED", "LLM_ONLY"]
