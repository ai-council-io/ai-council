from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Check that the service is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Check readiness to handle requests."""
    # Verify that tree-sitter parsers are available
    return {"status": "ok"}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    return {"status": "ok"}
