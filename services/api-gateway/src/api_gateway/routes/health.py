from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness check for API Gateway."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness(request: Request) -> dict[str, Any]:
    """Readiness check: gRPC connection status."""
    grpc_pool = request.app.state.grpc_pool
    if grpc_pool is None:
        return {"status": "error", "detail": "gRPC pool not initialized"}
    status = grpc_pool.get_status()
    all_ok = all(
        svc["circuit_state"] == "closed" for svc in status.values()
    )
    return {
        "status": "ok" if all_ok else "degraded",
        "services": status,
    }


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Startup check: initialization complete."""
    return {"status": "ok"}
