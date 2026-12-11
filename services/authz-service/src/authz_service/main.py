from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from ai_council_shared.db import create_service_engine
from ai_council_shared.extensions import load_extension
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
)

from authz_service.config import settings
from authz_service.extension import AuthzExtension
from authz_service.health import router as health_router
from authz_service.health import set_engine
from authz_service.repository import AuthzRepository
from authz_service.servicer import AuthzServiceImpl

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None


def _create_engine() -> AsyncEngine:
    """Create an async SQLAlchemy engine."""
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
    """Lifecycle management: open/close the PostgreSQL engine for health checks."""
    global _engine
    if _engine is None:
        _engine = _create_engine()
    set_engine(_engine)
    yield
    await _engine.dispose()


def create_app() -> FastAPI:
    """Create a FastAPI application for health endpoints."""
    app = FastAPI(
        title="Authz Service",
        description="Authorization service — RBAC + multi-tenancy (ADR-041)",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def _seed_default_company(repository: AuthzRepository) -> None:
    """Ensure the deterministic default company exists (ADR-041, phase 1.4)."""
    company = await repository.ensure_company(
        settings.default_company_id,
        settings.default_company_name,
    )
    logger.info("Default company ready: id=%s", company.id)


async def _backfill_builtin_roles(repository: AuthzRepository) -> None:
    """Seed the built-in roles of every company, the default one included (OC-5.1).

    ``CreateCompany`` seeds a new company; this pass brings every existing one to the roles and
    grants of this build: a role added later reaches companies created before it, and a grant
    added to or removed from the catalog reaches every company's built-in roles. The roles are
    NOT assigned to anyone — access is strict default-deny (ADR-041 phase 2.4-rev). Runs before the
    gRPC server accepts calls, so it does not race ``CreateCompany``.
    """
    offset, page_size, seeded = 0, 100, 0
    while True:
        companies, total = await repository.list_companies(offset=offset, limit=page_size)
        if not companies:
            break
        for company in companies:
            await repository.ensure_builtin_roles(company.id)
            seeded += 1
        offset += len(companies)
        if offset >= total:
            break
    logger.info("Built-in roles seeded for %d companies", seeded)


def build_servicer(repository: AuthzRepository) -> AuthzServiceImpl:
    """The servicer with this build's extension (ADR-230); the contract's own when none is installed."""
    return AuthzServiceImpl(repository, extension=load_extension("authz_service", AuthzExtension))


async def _serve_grpc() -> None:
    """Start the gRPC server."""
    global _engine
    if _engine is None:
        _engine = _create_engine()
    set_engine(_engine)
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    repository = AuthzRepository(session_factory)
    try:
        await _seed_default_company(repository)
    except Exception:
        logger.exception("Failed to seed default company")
    try:
        await _backfill_builtin_roles(repository)
    except Exception:
        logger.exception("Failed to seed built-in roles")
    await serve_grpc([build_servicer(repository)], port=settings.grpc_port)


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
    """Start both servers in parallel."""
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


def _run_migrations() -> None:
    """Run Alembic database migrations before starting servers."""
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
