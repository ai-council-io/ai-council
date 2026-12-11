"""Telemetry service entry point — phase 0.B.

Runs Alembic migrations, creates the async engine + repository, and
starts the gRPC server (with the composed ``TelemetryServicer``) and the
HTTP server (FastAPI with ``/health/*`` + Prometheus ``/metrics``) in
parallel.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from ai_council_shared.db import create_service_engine
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
)

from ai_council_telemetry.config import settings
from ai_council_telemetry.health import router as health_router
from ai_council_telemetry.health import set_engine
from ai_council_telemetry.servicer import TelemetryServicer
from ai_council_telemetry.storage.repository import TelemetryRepository

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_repository: TelemetryRepository | None = None


def _create_engine() -> AsyncEngine:
    """Create the async SQLAlchemy engine bound to the ``telemetry`` DB."""
    # Through the shared helper, never SQLAlchemy's constructor: the helper is what
    # sets `pool_pre_ping`, without which the first request after any Postgres restart
    # is served a connection whose server is gone and answers 500.
    return create_service_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """FastAPI lifecycle hook: build engine + repository for HTTP-only runs."""
    global _engine, _repository
    if _engine is None:
        _engine = _create_engine()
    set_engine(_engine)
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    _repository = TelemetryRepository(session_factory)
    yield
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        set_engine(None)


def create_app() -> FastAPI:
    """Create the FastAPI application for health and metrics."""
    app = FastAPI(
        title="Telemetry Service",
        description=(
            "Operational metrics and analytics for AI Council "
            "(phase 0.B ingest + outcomes + GDPR)."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


def _run_migrations() -> None:
    """Apply Alembic migrations against the ``telemetry`` database."""
    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config()
    migrations_path = str(Path(__file__).parent / "migrations")
    alembic_cfg.set_main_option("script_location", migrations_path)
    alembic_cfg.set_main_option("sqlalchemy.url", settings.database_url)

    logger.info("Running telemetry database migrations...")
    command.upgrade(alembic_cfg, "head")
    logger.info("Telemetry database migrations completed")


async def _serve_grpc() -> None:
    """Start the gRPC server with the composed servicer."""
    global _engine, _repository
    if _engine is None:
        _engine = _create_engine()
    set_engine(_engine)
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    _repository = TelemetryRepository(session_factory)

    # Ensure the current + upcoming monthly partitions exist before serving.
    # The initial migration only provisions prev/current/next month; once
    # that window is exhausted, partitioned writes fail with
    # CheckViolationError and telemetry ingestion silently stops. Extending
    # the window on every startup makes a restart self-heal the gap. A
    # failure here must not prevent the service from starting.
    try:
        ensured = await _repository.ensure_monthly_partitions()
        logger.info("Ensured %d telemetry monthly partitions", len(ensured))
    except Exception:
        logger.exception("Failed to ensure telemetry partitions on startup")

    servicer = TelemetryServicer(_repository)
    await serve_grpc([servicer], port=settings.grpc_port)


async def _partition_maintenance_once() -> int:
    """Ensure upcoming monthly partitions once. Returns the count ensured.

    No-op if the repository is not yet built. Exposed separately from the
    loop so it can be unit-tested without an infinite ``sleep``.
    """
    if _repository is None:
        return 0
    ensured = await _repository.ensure_monthly_partitions()
    logger.info("Partition maintenance ensured %d partitions", len(ensured))
    return len(ensured)


async def _partition_maintenance(interval_seconds: float | None = None) -> None:
    """Periodically re-ensure monthly partitions (defense-in-depth).

    The startup ensure extends the window on every restart; this loop
    guarantees partitions never run out even if the service runs longer
    than the provisioned window without a restart — the failure mode that
    silently killed ingestion before. The loop sleeps first (the repository
    is created within milliseconds of startup by ``_serve_grpc``).
    """
    every = (
        interval_seconds
        if interval_seconds is not None
        else settings.partition_maintenance_interval_seconds
    )
    while True:
        await asyncio.sleep(every)
        try:
            await _partition_maintenance_once()
        except Exception:
            logger.exception("Partition maintenance run failed")


async def serve_http() -> None:
    """Start the HTTP server for health endpoints and Prometheus metrics."""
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
    """Run gRPC and HTTP servers in parallel."""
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
        _partition_maintenance(),
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    _run_migrations()
    asyncio.run(main())
