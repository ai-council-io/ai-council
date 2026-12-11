from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

if TYPE_CHECKING:
    from vector_service.embedder import Embedder
    from vector_service.repository import QdrantRepository

router = APIRouter(tags=["health"])

# References set on service startup
_qdrant_repo: QdrantRepository | None = None
_embedder: Embedder | None = None


def set_repository(repo: QdrantRepository) -> None:
    """Set Qdrant repository reference for health checks."""
    global _qdrant_repo
    _qdrant_repo = repo


def set_embedder(embedder: Embedder) -> None:
    """Set Embedder reference for health checks."""
    global _embedder
    _embedder = embedder


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Check that the service is alive."""
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness check: Qdrant + embedding model loaded."""
    if _qdrant_repo is None:
        return {"status": "error", "detail": "Repository not initialized"}
    if _embedder is None or not _embedder.is_ready:
        return {"status": "error", "detail": "Embedding model not loaded"}
    try:
        is_healthy = await _qdrant_repo.check_connectivity()
        if is_healthy:
            return {"status": "ok"}
        return {"status": "error", "detail": "Qdrant unavailable"}
    except Exception as exc:
        return {"status": "error", "detail": str(exc)}


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Check that initialization is complete."""
    if _embedder is None or not _embedder.is_ready:
        return {"status": "error", "detail": "Embedding model not loaded"}
    return {"status": "ok"}
