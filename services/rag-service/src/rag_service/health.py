from __future__ import annotations

import redis.asyncio as aioredis
from fastapi import APIRouter

router = APIRouter(tags=["health"])

_redis_client: aioredis.Redis | None = None


def set_redis_client(client: aioredis.Redis | None) -> None:
    """Set Redis client reference for health checks."""
    global _redis_client
    _redis_client = client


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness probe: service is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness probe: check Redis availability."""
    if _redis_client is None:
        return {"status": "ok", "detail": "Redis not configured (cache disabled)"}
    try:
        await _redis_client.ping()  # type: ignore[misc]
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "degraded", "detail": f"Redis unavailable: {exc}"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Startup probe: initialization complete."""
    return {"status": "ok"}
