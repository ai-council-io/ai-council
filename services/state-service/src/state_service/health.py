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


async def ping_database(engine: AsyncEngine) -> None:
    """Run `SELECT 1` in a transaction; raise with what PostgreSQL answered when it does not.

    The one check of "does PostgreSQL answer": readiness asks it below, the datastore probe on
    /metrics (`ai_council_shared.datastore_probe`) every 30 s.
    """
    async with engine.begin() as conn:
        await conn.execute(text("SELECT 1"))


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness check: PostgreSQL availability."""
    if _engine is None:
        return {"status": "error", "detail": "Database engine not initialized"}
    try:
        await ping_database(_engine)
        return {"status": "ok"}
    except Exception as exc:
        return {"status": "error", "detail": str(exc)}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    return {"status": "ok"}
