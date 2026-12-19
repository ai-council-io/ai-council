"""forge-service entrypoint (T1.5.e.vi.c, ADR-024).

Boots FastAPI health/metrics + a grpclib gRPC server hosting
:class:`~forge_service.servicer.ForgeServicer` wired up via
:func:`~forge_service.bootstrap.build_forge_deps`.

Lifecycle: build deps → connect to state-service → serve → close on
shutdown.  A single ``ForgeServiceDeps.close()`` call drains every
httpx pool and clears adapter caches.
"""

from __future__ import annotations

import asyncio
import logging

import uvicorn
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_shared.extensions import load_extension
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from forge_service.bootstrap import ForgeServiceDeps, build_forge_deps
from forge_service.config import Settings, settings
from forge_service.extension import ForgeExtension
from forge_service.health import router as health_router
from forge_service.provider_table import table_with

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Build the FastAPI application for health + metrics."""
    app = FastAPI(
        title="Forge Service",
        description="Git forge integration — OAuth + polling",
        version="0.1.0",
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def serve_http() -> None:
    config = uvicorn.Config(
        create_app(),
        host="0.0.0.0",
        port=settings.http_port,
        log_level=settings.log_level,
    )
    server = uvicorn.Server(config)
    await server.serve()


async def build_deps(settings: Settings, *, state_client: object) -> ForgeServiceDeps:
    """The service over this build's forges: the open ones plus its extension's (ADR-230)."""
    extension = load_extension("forge_service", ForgeExtension)
    forges = table_with(extension.user_scoped_forges())
    return await build_forge_deps(settings, state_client=state_client, forges=forges)


async def _serve_grpc(deps: ForgeServiceDeps) -> None:
    """Host :class:`ForgeServicer` on the grpclib server."""
    await serve_grpc([deps.servicer], port=settings.grpc_port)


async def main() -> None:
    setup_tracing(settings)
    # HTTPcore debug traces can include proxy headers and request details.
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )

    state_stub, state_channel = create_stub(
        StateServiceStub,
        f"{settings.state_service_host}:{settings.state_service_port}",
    )
    deps = await build_deps(settings, state_client=state_stub)
    try:
        await asyncio.gather(_serve_grpc(deps), serve_http())
    finally:
        await deps.close()
        await close_channel_safely(state_channel)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
