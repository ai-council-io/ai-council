from __future__ import annotations

import asyncio
import logging

import uvicorn
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from parser_service.config import settings
from parser_service.directories import router as directories_router
from parser_service.health import router as health_router
from parser_service.servicer import ParserServiceImpl

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Create a FastAPI application for health endpoints."""
    app = FastAPI(
        title="Parser Service",
        description="Source code parsing service powered by tree-sitter",
        version="0.1.0",
    )
    app.include_router(health_router)
    app.include_router(directories_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def serve_http() -> None:
    """Start the HTTP server for health endpoints."""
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
    """Start both servers concurrently."""
    logging.basicConfig(level=logging.INFO)
    setup_tracing(settings)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )
    servicer = ParserServiceImpl()
    await asyncio.gather(
        serve_grpc([servicer], port=settings.grpc_port),
        serve_http(),
    )


if __name__ == "__main__":
    asyncio.run(main())
