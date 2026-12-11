from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

router = APIRouter(tags=["health"])

_engine: AsyncEngine | None = None


def set_engine(engine: AsyncEngine) -> None:
    """Set the database engine reference for health checks."""
    global _engine
    _engine = engine


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Check that the service is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness check: PostgreSQL availability."""
    if _engine is None:
        return {"status": "error", "detail": "Database engine not initialized"}
    try:
        async with _engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "error", "detail": str(exc)}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    return {"status": "ok"}
