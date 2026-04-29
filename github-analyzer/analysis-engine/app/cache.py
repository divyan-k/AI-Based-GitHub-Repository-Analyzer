"""Redis cache helpers for chunk and job state."""

from __future__ import annotations

import json
import os
from typing import Any

from app.schemas.report import LLMChunkResult

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CHUNK_TTL_SECONDS = 7 * 24 * 60 * 60

try:
    from redis.asyncio import Redis
except ImportError:  # pragma: no cover
    Redis = None  # type: ignore[assignment]


_redis_client: Redis | None = None


def _get_redis() -> Redis | None:
    global _redis_client
    if Redis is None:
        return None
    if _redis_client is None:
        _redis_client = Redis.from_url(REDIS_URL, decode_responses=True)
    return _redis_client


async def get_chunk_cache(chunk_hash: str) -> LLMChunkResult | None:
    client = _get_redis()
    if client is None:
        return None
    key = f"llm:chunk:{chunk_hash}"
    raw = await client.get(key)
    if not raw:
        return None
    try:
        return LLMChunkResult.model_validate_json(raw)
    except Exception:
        return None


async def set_chunk_cache(chunk_hash: str, result: LLMChunkResult) -> None:
    client = _get_redis()
    if client is None:
        return
    key = f"llm:chunk:{chunk_hash}"
    await client.set(key, result.model_dump_json(), ex=CHUNK_TTL_SECONDS)


async def get_job_status(job_id: str) -> dict[str, Any] | None:
    client = _get_redis()
    if client is None:
        return None
    key = f"job:status:{job_id}"
    raw = await client.get(key)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
