"""Health check utilities for K8s probes (liveness, readiness, startup)."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter


def create_health_router(
    readiness_checks: dict[str, Callable[[], Coroutine[Any, Any, bool]]] | None = None,
) -> APIRouter:
    """Create a router with health check endpoints.

    Args:
        readiness_checks: Dictionary {name: async_func} for checking dependencies.
            Each function should return True if the dependency is available.

    Returns:
        FastAPI APIRouter with /health/live, /health/ready, /health/startup endpoints.
    """
    router = APIRouter(tags=["health"])
    checks = readiness_checks or {}

    @router.get("/health/live")
    async def liveness() -> dict[str, str]:
        """Liveness probe -- process is alive."""
        return {"status": "ok"}

    @router.get("/health/ready")
    async def readiness() -> dict[str, Any]:
        """Readiness probe -- all dependencies are available."""
        results: dict[str, str] = {}
        all_ready = True

        for name, check_fn in checks.items():
            try:
                ok = await check_fn()
                results[name] = "ok" if ok else "unavailable"
                if not ok:
                    all_ready = False
            except Exception:
                results[name] = "error"
                all_ready = False

        status = "ok" if all_ready else "degraded"
        return {"status": status, "checks": results}

    @router.get("/health/startup")
    async def startup() -> dict[str, str]:
        """Startup probe -- service is initialized."""
        return {"status": "ok"}

    return router
