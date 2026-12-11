"""Health probes — standard k8s / docker-compose contract."""
from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness — the process is running."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness — at skeleton stage there are no downstream
    dependencies to check.  Once T3.6.b lands, this will verify
    state-service reachability.
    """
    return {"status": "ok"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Startup probe — initialisation complete."""
    return {"status": "ok"}
