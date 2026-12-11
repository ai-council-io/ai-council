"""ticketing-service entrypoint (ADR-056).

Boots FastAPI health/metrics + a grpclib gRPC server hosting
:class:`~ticketing_service.servicer.TicketingServicer`.

ticketing-service is a thin, stateless ticket-system adapter.
It resolves per-user API keys from state-service per-RPC and holds no source
state of its own — the source bindings / watermark / journal live in
state-service, and the ``:Ticket`` graph projection is written via
graph-service (both wired in phase 3).
"""

from __future__ import annotations

import asyncio
import logging

import httpx
import uvicorn
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_shared.extensions import load_extension
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from ticketing_service.config import Settings, settings
from ticketing_service.credential_resolver import CredentialResolver, StateServiceCredentialResolver
from ticketing_service.extension import TicketingExtension
from ticketing_service.factory import adapters_with
from ticketing_service.health import router as health_router
from ticketing_service.servicer import TicketingServicer

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """Build the FastAPI application for health + metrics."""
    app = FastAPI(
        title="Ticketing Service",
        description="Ticket-system integration — pull + change detection (ADR-056)",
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


def build_servicer(
    *,
    settings: Settings,
    state_client: StateServiceStub,
    resolver: CredentialResolver,
    http: httpx.AsyncClient,
) -> TicketingServicer:
    """The servicer over this build's trackers: the open adapters plus its extension's (ADR-230)."""
    extension = load_extension("ticketing_service", TicketingExtension)
    return TicketingServicer(
        settings=settings,
        state_client=state_client,
        resolver=resolver,
        http=http,
        adapters=adapters_with(extension.adapters()),
    )


async def main() -> None:
    setup_tracing(settings)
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
    # Resolve per-user ticket credentials from state-service (``ticket_credential``,
    # decrypted api_key for internal callers). A missing row / state outage
    # degrades to NO_CREDENTIAL.
    http = httpx.AsyncClient(timeout=settings.request_timeout_seconds)
    servicer = build_servicer(
        settings=settings,
        state_client=state_stub,
        resolver=StateServiceCredentialResolver(state_stub),
        http=http,
    )
    try:
        await asyncio.gather(
            serve_grpc([servicer], port=settings.grpc_port),
            serve_http(),
        )
    finally:
        await servicer.close()
        await close_channel_safely(state_channel)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
