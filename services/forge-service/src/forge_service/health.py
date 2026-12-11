from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness probe — the process is running."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness probe.

    At skeleton stage there are no downstream dependencies to check.  Once
    adapters land (T1.3 / T1.4) this will verify reachability of
    state-service and the configured OAuth provider endpoints.
    """
    return {"status": "ok"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Startup probe — initialization complete."""
    return {"status": "ok"}
