"""Retention verification: partition lifecycle for telemetry data.

Phase 0.G acceptance criteria (roadmap §0.G):
  - Create synthetic data >90 days old in dedicated partitions
  - Detach and drop old partitions (simulating ArchiveOldPartitionsWorkflow)
  - Verify detached data is no longer visible through normal queries
  - Verify current data remains accessible after partition drop

ArchiveOldPartitionsWorkflow is not yet implemented (deferred from 0.F).
These tests validate the underlying partition mechanics and serve as a
harness for when the workflow is built.

Tables tested:
  - mcp_tool_call (partitioned by started_at)
  - client_hook_event (partitioned by occurred_at)
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    create_async_engine,
)
from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration


_MIGRATIONS_PATH = (
    Path(__file__).parent.parent.parent
    / "services"
    / "telemetry-service"
    / "src"
    / "ai_council_telemetry"
    / "migrations"
)


def _run_alembic_sync(url: str, direction: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_PATH))
    cfg.set_main_option("sqlalchemy.url", url)
    if direction == "up":
        command.upgrade(cfg, "head")
    else:
        command.downgrade(cfg, "base")


@pytest.fixture()
def db_url(postgres_container: PostgresContainer) -> str:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"


@pytest_asyncio.fixture
async def migrated_engine(
    db_url: str,
) -> AsyncGenerator[AsyncEngine, None]:
    """Migrate, yield an engine, and dispose it in the loop the test ran in.

    Async on purpose. A sync fixture disposing through a private event loop closes
    connections the async test opened in pytest-asyncio's loop: every close fails
    "attached to a different loop", the pool logs it and moves on, and the test reads
    green. Alembic's env calls asyncio.run, so migrations go through a worker thread.
    `tests/integration/conftest.py` fails a test whose teardown leaves such a close behind.
    """
    await asyncio.to_thread(_run_alembic_sync, db_url, "up")
    engine = create_async_engine(db_url, echo=False)
    try:
        yield engine
    finally:
        await engine.dispose()
        await asyncio.to_thread(_run_alembic_sync, db_url, "down")


def _month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """Return (inclusive_start, exclusive_end) as timezone-aware datetimes.

    asyncpg's typed-codec path rejects bare ISO strings for TIMESTAMP bind
    params, so callers that feed these into ``:start`` / ``:end`` placeholders
    need real ``datetime`` objects.  PostgreSQL still accepts the same values
    when interpolated into literal partition DDL via ``str(...)``.
    """
    start = datetime(year, month, 1, tzinfo=UTC)
    end = (
        datetime(year + 1, 1, 1, tzinfo=UTC)
        if month == 12
        else datetime(year, month + 1, 1, tzinfo=UTC)
    )
    return start, end


def _old_partition_month() -> tuple[int, int]:
    """Return (year, month) for a month >90 days ago."""
    old_date = datetime.now(UTC) - timedelta(days=120)
    return old_date.year, old_date.month


@pytest.mark.asyncio
async def test_mcp_tool_call_partition_lifecycle(
    migrated_engine: AsyncEngine,
) -> None:
    """Create an old partition, insert data, detach, verify invisible."""
    year, month = _old_partition_month()
    start, end = _month_bounds(year, month)
    partition_name = f"mcp_tool_call_y{year:04d}m{month:02d}"

    # Timestamp within the old partition
    old_ts = datetime(year, month, 15, 12, 0, 0, tzinfo=UTC)

    async with migrated_engine.begin() as conn:
        # 1. Create partition for old month
        await conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS {partition_name} "
                f"PARTITION OF mcp_tool_call "
                f"FOR VALUES FROM ('{start}') TO ('{end}')"
            ),
        )

        # 2. Insert data into old partition
        await conn.execute(
            text(
                "INSERT INTO mcp_tool_call "
                "(session_id, tool_name, started_at, duration_ms, success) "
                "VALUES (:sid, :tool, :ts, :dur, :suc)"
            ),
            {
                "sid": f"retention-test-{uuid4()}",
                "tool": "search_code",
                "ts": old_ts,
                "dur": 42,
                "suc": True,
            },
        )

        # 3. Also insert current data (should survive partition drop)
        now = datetime.now(UTC)
        current_sid = f"retention-current-{uuid4()}"
        await conn.execute(
            text(
                "INSERT INTO mcp_tool_call "
                "(session_id, tool_name, started_at, duration_ms, success) "
                "VALUES (:sid, :tool, :ts, :dur, :suc)"
            ),
            {
                "sid": current_sid,
                "tool": "search_code",
                "ts": now,
                "dur": 10,
                "suc": True,
            },
        )

    # 4. Verify old data is visible
    async with migrated_engine.connect() as conn:
        old_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM mcp_tool_call "
                    "WHERE started_at >= :start AND started_at < :end"
                ),
                {"start": start, "end": end},
            )
        ).scalar_one()
    assert old_count >= 1, "Old data should be visible before detach"

    # 5. Detach and drop old partition (what ArchiveOldPartitionsWorkflow does)
    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(f"ALTER TABLE mcp_tool_call DETACH PARTITION {partition_name}"),
        )
        await conn.execute(text(f"DROP TABLE {partition_name}"))

    # 6. Verify old data is no longer visible through parent table
    async with migrated_engine.connect() as conn:
        old_count_after = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM mcp_tool_call "
                    "WHERE started_at >= :start AND started_at < :end"
                ),
                {"start": start, "end": end},
            )
        ).scalar_one()
    assert old_count_after == 0, "Old data should be invisible after partition drop"

    # 7. Verify current data still accessible
    async with migrated_engine.connect() as conn:
        current_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM mcp_tool_call "
                    "WHERE session_id = :sid"
                ),
                {"sid": current_sid},
            )
        ).scalar_one()
    assert current_count == 1, "Current data must survive old partition drop"


@pytest.mark.asyncio
async def test_client_hook_event_partition_lifecycle(
    migrated_engine: AsyncEngine,
) -> None:
    """Same lifecycle test for client_hook_event partitions."""
    year, month = _old_partition_month()
    start, end = _month_bounds(year, month)
    partition_name = f"client_hook_event_y{year:04d}m{month:02d}"

    old_ts = datetime(year, month, 15, 12, 0, 0, tzinfo=UTC)

    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS {partition_name} "
                f"PARTITION OF client_hook_event "
                f"FOR VALUES FROM ('{start}') TO ('{end}')"
            ),
        )

        await conn.execute(
            text(
                "INSERT INTO client_hook_event "
                "(session_id, event_type, occurred_at, payload) "
                "VALUES (:sid, :et, :ts, :payload)"
            ),
            {
                "sid": f"retention-hook-{uuid4()}",
                "et": "file_read",
                "ts": old_ts,
                "payload": '{"file_path": "old_file.py"}',
            },
        )

        now = datetime.now(UTC)
        current_sid = f"retention-hook-current-{uuid4()}"
        await conn.execute(
            text(
                "INSERT INTO client_hook_event "
                "(session_id, event_type, occurred_at, payload) "
                "VALUES (:sid, :et, :ts, :payload)"
            ),
            {
                "sid": current_sid,
                "et": "file_read",
                "ts": now,
                "payload": '{"file_path": "current_file.py"}',
            },
        )

    # Verify old data visible
    async with migrated_engine.connect() as conn:
        old_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event "
                    "WHERE occurred_at >= :start AND occurred_at < :end"
                ),
                {"start": start, "end": end},
            )
        ).scalar_one()
    assert old_count >= 1

    # Detach and drop
    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(f"ALTER TABLE client_hook_event DETACH PARTITION {partition_name}"),
        )
        await conn.execute(text(f"DROP TABLE {partition_name}"))

    # Old data invisible
    async with migrated_engine.connect() as conn:
        old_count_after = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event "
                    "WHERE occurred_at >= :start AND occurred_at < :end"
                ),
                {"start": start, "end": end},
            )
        ).scalar_one()
    assert old_count_after == 0

    # Current data survives
    async with migrated_engine.connect() as conn:
        current_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event "
                    "WHERE session_id = :sid"
                ),
                {"sid": current_sid},
            )
        ).scalar_one()
    assert current_count == 1


@pytest.mark.asyncio
async def test_read_only_user_cannot_write(
    migrated_engine: AsyncEngine,
    db_url: str,
) -> None:
    """Verify that a read-only user (simulating telemetry_reader) cannot INSERT.

    In production, Grafana connects as telemetry_reader with SELECT-only
    grants. This test creates a restricted user and verifies write rejection.
    """
    # Ephemeral testcontainer — password for throwaway container only
    reader_password = uuid4().hex[:16]

    # Create a read-only user (DO block doesn't support param binding)
    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(
                f"DO $$ BEGIN "
                f"  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'test_reader') THEN "
                f"    CREATE ROLE test_reader LOGIN PASSWORD '{reader_password}'; "
                f"  END IF; "
                f"END $$"
            ),
        )
        await conn.execute(
            text("GRANT USAGE ON SCHEMA public TO test_reader"),
        )
        await conn.execute(
            text("GRANT SELECT ON ALL TABLES IN SCHEMA public TO test_reader"),
        )

    # Build reader connection URL
    parts = db_url.split("@")
    reader_url = f"postgresql+asyncpg://test_reader:{reader_password}@{parts[1]}"

    reader_engine = create_async_engine(reader_url, echo=False)
    try:
        # SELECT should work
        async with reader_engine.connect() as conn:
            result = await conn.execute(
                text("SELECT COUNT(*) FROM mcp_tool_call"),
            )
            assert result.scalar_one() >= 0  # just verify query runs

        # INSERT should fail
        async with reader_engine.begin() as conn:
            with pytest.raises(Exception):  # noqa: B017 — any DB permission error
                await conn.execute(
                    text(
                        "INSERT INTO agent_session "
                        "(session_id, started_at, last_activity_at) "
                        "VALUES ('hacker', NOW(), NOW())"
                    ),
                )
    finally:
        await reader_engine.dispose()
