from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import uvicorn
from ai_council_shared.datastore_probe import start_datastore_probe
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from ai_council_shared.vector_collections import SEARCHABLE_COLLECTIONS
from fastapi import FastAPI

from vector_service.config import settings
from vector_service.embedder import Embedder
from vector_service.generation_move import GenerationMover
from vector_service.generations import Generations
from vector_service.health import router as health_router
from vector_service.health import set_embedder, set_repository
from vector_service.repository import QdrantRepository
from vector_service.servicer import VectorServiceImpl

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class _Started:
    """What both servers share: one store client, one reading of the generations, one embedder."""

    repository: QdrantRepository
    generations: Generations
    embedder: Embedder


async def _load_generations(repository: QdrantRepository) -> Generations:
    """Which generation serves each collection (ADR-199), read before a single request is served.

    Before warming the embedder, because the models a generation was built by are models this
    process must carry — during a move one of them may be a model the registry no longer names.
    A pointer naming a model this build does not declare stops the start here, with the cause.
    """
    generations = Generations(repository)
    await generations.load(SEARCHABLE_COLLECTIONS)
    return generations


async def _start() -> _Started:
    """Build what both servers share, ONCE, before either of them listens.

    The HTTP lifespan and the gRPC start each used to build their own: they run concurrently under
    `asyncio.gather`, each found nothing built yet, and every start log carried two loads of the
    embedding model (measured 2026-10-08, starts a week apart). Two loads of bge-small cost ~130 MB;
    of multilingual-e5-large (ADR-199 stage 3) they would cost ~2.2 GB, and two readings of the
    generations could disagree mid-move. The ONNX models load eagerly so a missing cache or no
    network for the first download fails the start rather than the first search.
    """
    repository = QdrantRepository()
    await repository.connect()
    generations = await _load_generations(repository)
    embedder = Embedder()
    await asyncio.to_thread(embedder.warmup, generations.models())
    return _Started(repository, generations, embedder)


def create_app(started: _Started) -> FastAPI:
    """Create FastAPI application for health endpoints, over the state `_start` built."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        set_repository(started.repository)
        set_embedder(started.embedder)
        # Readiness's own Qdrant call every 30 s, so a Qdrant that stops answering shows on
        # /metrics while vector-service stays up (`DatastoreUnreachable`).
        probe = start_datastore_probe("qdrant", started.repository.ping)
        yield
        probe.cancel()
        await started.repository.close()

    app = FastAPI(
        title="Vector Service",
        description="Vector store service (Qdrant + fastembed)",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def _serve_grpc(started: _Started) -> None:
    """Start the gRPC server over the state `_start` built."""
    servicer = VectorServiceImpl(started.repository, started.embedder, started.generations)
    await serve_grpc([servicer], port=settings.grpc_port)


async def _carry_moves(started: _Started) -> None:
    """Carry every move between models the pointers record (ADR-199), beside the two servers.

    A failure here never stops the service: the serving generations keep answering whatever the move
    does, and a step that fails is retried inside the mover with its cause recorded in the pointer.
    """
    if not started.generations.moving():
        return
    try:
        await GenerationMover(started.generations, started.repository, started.embedder).run()
    except Exception:
        logger.exception("Generation moves stopped; the serving generations keep answering")


async def serve_http(started: _Started) -> None:
    """Start HTTP server for health endpoints."""
    app = create_app(started)
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=settings.http_port,
        log_level="info",
    )
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    """Start both servers in parallel."""
    logging.basicConfig(level=logging.INFO)
    setup_tracing(settings)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )
    started = await _start()
    await asyncio.gather(
        _serve_grpc(started),
        serve_http(started),
        _carry_moves(started),
    )


if __name__ == "__main__":
    asyncio.run(main())
