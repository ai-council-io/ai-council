from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import redis.asyncio as redis
import uvicorn
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from rag_service.assembler import ContextAssembler
from rag_service.config import settings
from rag_service.grpc_server import RAGServiceServicer
from rag_service.health import router as health_router
from rag_service.health import set_redis_client
from rag_service.router import QueryRouter
from rag_service.servicer import RagServiceImpl

logger = logging.getLogger(__name__)

_redis_client: redis.Redis | None = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Lifecycle management: connect to Redis."""
    global _redis_client
    try:
        _redis_client = redis.from_url(
            settings.redis_url,
            decode_responses=True,
        )
        # redis-py async typeshed regression — runtime is awaitable.
        await _redis_client.ping()  # pyright: ignore[reportGeneralTypeIssues]
        set_redis_client(_redis_client)
        logger.info("Connected to Redis: %s", settings.redis_url)
    except Exception as exc:
        logger.warning("Redis unavailable, cache disabled: %s", exc)
        _redis_client = None
    yield
    if _redis_client:
        await _redis_client.aclose()


def create_app() -> FastAPI:
    """Create FastAPI application for health endpoints."""
    app = FastAPI(
        title="RAG Service",
        description="RAG pipeline for architecture questions",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


def _create_servicer() -> RagServiceImpl:
    """Create the gRPC servicer."""
    inner = RAGServiceServicer(
        router=QueryRouter(),
        assembler=ContextAssembler(),
        redis_client=_redis_client,
    )
    return RagServiceImpl(inner)


async def _serve_grpc() -> None:
    """Start gRPC server."""
    servicer = _create_servicer()
    await serve_grpc([servicer], port=settings.grpc_port)


async def serve_http() -> None:
    """Start HTTP server for health endpoints."""
    app = create_app()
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
    await asyncio.gather(
        _serve_grpc(),
        serve_http(),
    )


if __name__ == "__main__":
    asyncio.run(main())
