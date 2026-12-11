"""Entry point for task-workspace-service (ADR-034).

Mirrors state-service / telemetry-service shape: alembic-on-startup,
gRPC + HTTP serve in parallel.  Everything is wired here so individual
modules stay testable without globals.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import nats
import uvicorn
from ai_council_shared.db import create_service_engine
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
)

from task_workspace_service.cache import DiffCache, make_redis_client
from task_workspace_service.config import settings
from task_workspace_service.event_bus import TaskDiffEventBus
from task_workspace_service.health import router as health_router
from task_workspace_service.health import set_engine, set_redis
from task_workspace_service.nats_subscriber import (
    start_diff_changed_subscription,
)
from task_workspace_service.repository import TaskWorkspaceRepository
from task_workspace_service.servicer import TaskWorkspaceServiceImpl

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None


def _create_engine() -> AsyncEngine:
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
    """Stand up Postgres + Redis for the HTTP-only path."""
    global _engine
    _engine = _create_engine()
    set_engine(_engine)
    redis_client = make_redis_client(settings.redis_url)
    set_redis(redis_client)
    try:
        yield
    finally:
        await _engine.dispose()
        await redis_client.aclose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Task Workspace Service",
        description=(
            "Council-side intelligence layer over per-task git diff "
            "(ADR-034)."
        ),
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    instrument_fastapi(app)
    return app


async def _serve_grpc() -> None:
    global _engine
    if _engine is None:
        _engine = _create_engine()
        set_engine(_engine)
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    repository = TaskWorkspaceRepository(session_factory)

    redis_client = make_redis_client(settings.redis_url)
    set_redis(redis_client)
    cache = DiffCache(redis_client, default_ttl_seconds=settings.cache_ttl_seconds)

    # T-WD-010 — single bus instance shared between the NATS subscriber
    # (publishes events) and the servicer (subscribes per WatchTaskDiff
    # call).  NATS unavailability at boot does not block the gateway —
    # the push channel just stays dormant until reconnect, and pull
    # paths still work via the cache + agent dispatch.
    bus = TaskDiffEventBus()
    nats_conn = None
    try:
        nats_conn = await nats.connect(settings.nats_url)
        await start_diff_changed_subscription(
            # nats.aio.client.Client implements the ``subscribe`` method
            # the subscriber's narrow Protocol describes; structural-typing
            # mismatch is silenced at the seam.
            nats_conn,  # type: ignore[arg-type]
            cache=cache,
            bus=bus,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort startup
        logger.warning(
            "task.diff_changed subscription not opened "
            "(push channel disabled until reconnect): %s",
            exc,
        )

    servicer = TaskWorkspaceServiceImpl(repository, cache, event_bus=bus)
    try:
        await serve_grpc([servicer], port=settings.grpc_port)
    finally:
        if nats_conn is not None and nats_conn.is_connected:
            await nats_conn.drain()
            await nats_conn.close()


async def serve_http() -> None:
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
    setup_tracing(settings)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )
    await asyncio.gather(_serve_grpc(), serve_http())


def _run_migrations() -> None:
    """Run Alembic migrations before starting servers."""
    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config()
    migrations_path = str(Path(__file__).parent / "migrations")
    alembic_cfg.set_main_option("script_location", migrations_path)
    alembic_cfg.set_main_option("sqlalchemy.url", settings.database_url)

    logger.info("Running database migrations...")
    command.upgrade(alembic_cfg, "head")
    logger.info("Database migrations completed")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    _run_migrations()
    asyncio.run(main())
