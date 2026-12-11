from __future__ import annotations

import asyncio
from logging.config import fileConfig

from ai_council_telemetry.config import settings
from ai_council_telemetry.storage.models import Base
from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# Alembic configuration.  ``alembic.ini``'s ``sqlalchemy.url`` is
# intentionally absent — pydantic ``settings.database_url`` is the
# default source of truth.  Integration tests can still inject a
# testcontainers URL via ``Config.set_main_option()`` BEFORE this
# module loads — the existing branch preserves that escape hatch.
config = context.config

if not config.get_main_option("sqlalchemy.url"):
    if not settings.database_url:
        msg = (
            "settings.database_url is empty — set AI_COUNCIL_DATABASE_URL "
            "or fix the dev default in ai_council_telemetry/config.py"
        )
        raise RuntimeError(msg)
    config.set_main_option("sqlalchemy.url", settings.database_url)

# Logging configuration
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Model metadata for autogenerate support. The actual DDL of phase 0.B
# revision 001 is hand-written raw SQL (partitioning, generated columns),
# but having Base here lets future autogenerate revisions compare against
# the current model state.
target_metadata = Base.metadata


# Service-specific version tracker.  In production each service owns its
# own database so the default ``alembic_version`` table is fine, but the
# integration test suite shares one PostgreSQL testcontainer between
# state-service and telemetry-service tests.  When state-service migrates
# first it leaves a version like "015" in the default table; telemetry's
# subsequent ``upgrade`` then fails because "015" is not part of its
# migration chain.  Namespacing the table keeps the two histories distinct.
_VERSION_TABLE = "telemetry_alembic_version"


def run_migrations_offline() -> None:
    """Run migrations in offline mode.

    Generates SQL scripts without connecting to the database.
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table=_VERSION_TABLE,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Execute migrations within a connection context."""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table=_VERSION_TABLE,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations in async mode."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in online mode with an async engine."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
