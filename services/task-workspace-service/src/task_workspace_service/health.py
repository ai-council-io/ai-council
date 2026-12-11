"""HTTP health endpoints for task-workspace-service.

``ready`` checks both Postgres and Redis since the service has no
useful behaviour without either — diff cache misses fall back to
Postgres for the snapshot insert, and cache hits depend on Redis.
"""

from __future__ import annotations

from fastapi import APIRouter
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

router = APIRouter(tags=["health"])

_engine: AsyncEngine | None = None
_redis: Redis | None = None


def set_engine(engine: AsyncEngine) -> None:
    global _engine
    _engine = engine


def set_redis(client: Redis) -> None:
    global _redis
    _redis = client


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """PostgreSQL + Redis must both be reachable."""
    if _engine is None:
        return {"status": "error", "detail": "Database engine not initialized"}
    if _redis is None:
        return {"status": "error", "detail": "Redis client not initialized"}
    try:
        async with _engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        return {"status": "error", "detail": f"postgres: {exc}"}
    try:
        # redis-py's stubs claim ``ping()`` returns ``bool`` even on the
        # async client; the runtime dispatches it through the awaitable
        # commands plumbing.  Same workaround rag-service uses.
        await _redis.ping()  # pyright: ignore[reportGeneralTypeIssues]
    except Exception as exc:
        return {"status": "error", "detail": f"redis: {exc}"}
    return {"status": "ok"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    return {"status": "ok"}
