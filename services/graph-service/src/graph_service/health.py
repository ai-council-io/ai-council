from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

router = APIRouter(tags=["health"])

# Repository reference is set on service startup
_neo4j_repo: Neo4jRepository | None = None


def set_repository(repo: Neo4jRepository) -> None:
    """Set Neo4j repository reference for health checks."""
    global _neo4j_repo
    _neo4j_repo = repo


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Check that the service is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness check: Neo4j availability."""
    if _neo4j_repo is None:
        return {"status": "error", "detail": "Repository not initialized"}
    try:
        is_healthy = await _neo4j_repo.check_connectivity()
        if is_healthy:
            return {"status": "ok"}
        return {"status": "error", "detail": "Neo4j unavailable"}
    except Exception as exc:
        return {"status": "error", "detail": str(exc)}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    return {"status": "ok"}
