from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

router = APIRouter(tags=["health"])

_engine: AsyncEngine | None = None


def set_engine(engine: AsyncEngine | None) -> None:
    """Set the database engine reference for readiness checks.

    In phase 0.A the engine is ``None`` (no DB logic yet) and readiness
    returns ``ok`` unconditionally. In phase 0.B this becomes a live ping.
    """
    global _engine
    _engine = engine


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Check that the service process is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness check.

    Phase 0.A: always ``ok`` (no dependencies yet).
    Phase 0.B+: pings the ``telemetry`` PostgreSQL database.
    """
    if _engine is None:
        return {"status": "ok"}
    try:
        async with _engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as exc:  # pragma: no cover - exercised in phase 0.B
        return {"status": "error", "detail": str(exc)}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    return {"status": "ok"}
