from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])

_temporal_client: object | None = None


def set_temporal_client(client: object) -> None:
    """Set the reference to the Temporal client."""
    global _temporal_client
    _temporal_client = client


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Check that the worker is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness check: Temporal availability."""
    if _temporal_client is None:
        return {"status": "error", "detail": "Temporal client not initialized"}
    return {"status": "ok"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    return {"status": "ok"}
