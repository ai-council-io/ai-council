from __future__ import annotations

from fastapi import APIRouter
from temporalio.client import Client

router = APIRouter(tags=["health"])

_temporal_client: Client | None = None


def set_temporal_client(client: Client | None) -> None:
    """Set Temporal client reference for health checks."""
    global _temporal_client
    _temporal_client = client


def get_temporal_client() -> Client | None:
    """Return the worker's connected Temporal client, if initialised.

    Activities that need to talk back to Temporal (e.g. the orphan
    lifecycle-workflow reconciliation sweep listing + terminating
    workflows) reuse this process-wide client rather than opening a new
    connection per invocation.  Returns ``None`` before ``main()`` has
    connected (so callers can fall back / fail safe in tests).
    """
    return _temporal_client


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness probe: service is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness probe: check Temporal client availability."""
    if _temporal_client is None:
        return {"status": "error", "detail": "Temporal client not initialized"}
    return {"status": "ok"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Startup probe: initialization complete."""
    return {"status": "ok"}
