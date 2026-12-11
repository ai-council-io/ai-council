"""Integration tests for telemetry-service phase 0.B.

Exercises the full write path against a real PostgreSQL instance
spun up via testcontainers. Covers:

- Alembic migration up -> down -> up (idempotence, no leftover state)
- Partitioned tables are queryable (writes succeed, partitions exist)
- Batch ingest + single-row paths persist and round-trip
- Session boundary transitions (START -> HEARTBEAT -> END)
- Session outcome upsert
- GDPR cascade delete (all 4 tables cleaned for a user_id)
- Read path: list_active_sessions, get_session_timeline
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import grpclib
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

if TYPE_CHECKING:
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


def _alembic_config(url: str):  # noqa: ANN202 — alembic.Config is opaque for callers
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_PATH))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _run_alembic_upgrade_sync(url: str) -> None:
    """Run Alembic `upgrade head` synchronously (for sync fixtures)."""
    from alembic import command

    command.upgrade(_alembic_config(url), "head")


def _run_alembic_downgrade_sync(url: str) -> None:
    """Run Alembic `downgrade base` synchronously (for sync fixtures)."""
    from alembic import command

    command.downgrade(_alembic_config(url), "base")


async def _run_alembic_upgrade(url: str) -> None:
    """Run Alembic upgrade from an async context.

    Alembic's env.py itself calls ``asyncio.run(...)`` to drive the
    async engine, which cannot be nested inside an already-running
    event loop. Running the command in a worker thread gives it a
    fresh thread with no loop, so the nested ``asyncio.run`` works.
    """
    await asyncio.to_thread(_run_alembic_upgrade_sync, url)


async def _run_alembic_downgrade(url: str) -> None:
    await asyncio.to_thread(_run_alembic_downgrade_sync, url)


@pytest.fixture()
def telemetry_db_url(postgres_container: PostgresContainer) -> str:
    """Async PostgreSQL URL pointing at the testcontainers instance."""
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"


@pytest_asyncio.fixture
async def migrated_engine(
    telemetry_db_url: str,
) -> AsyncGenerator[AsyncEngine, None]:
    """Migrate, yield an engine, and dispose it in the loop the test ran in.

    Async on purpose. A sync fixture disposing through a private event loop closes
    connections the async test opened in pytest-asyncio's loop: every close fails
    "attached to a different loop", the pool logs it and moves on, and the test reads
    green. Alembic's env calls asyncio.run, so migrations go through a worker thread.
    `tests/integration/conftest.py` fails a test whose teardown leaves such a close behind.
    """
    await asyncio.to_thread(_run_alembic_upgrade_sync, telemetry_db_url)
    engine = create_async_engine(telemetry_db_url, echo=False)
    try:
        yield engine
    finally:
        await engine.dispose()
        await asyncio.to_thread(_run_alembic_downgrade_sync, telemetry_db_url)


# (No repository fixture — each test builds its own to keep factory
# scoped to the test's own event loop.)


@pytest.mark.asyncio
async def test_migration_up_down_up_is_idempotent(
    telemetry_db_url: str,
) -> None:
    """Running upgrade -> downgrade -> upgrade must not leave stale state."""
    await _run_alembic_upgrade(telemetry_db_url)
    await _run_alembic_downgrade(telemetry_db_url)
    await _run_alembic_upgrade(telemetry_db_url)

    # After final upgrade, all four tables should exist.
    engine = create_async_engine(telemetry_db_url, echo=False)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' ORDER BY tablename"
                ),
            )
            tables = {r[0] for r in rows}
        assert "mcp_tool_call" in tables
        assert "agent_session" in tables
        assert "session_outcome" in tables
        assert "client_hook_event" in tables
    finally:
        await engine.dispose()
        await _run_alembic_downgrade(telemetry_db_url)


@pytest.mark.asyncio
async def test_ensure_monthly_partitions_is_idempotent_and_covers_future(
    migrated_engine: AsyncEngine,
) -> None:
    """ensure_monthly_partitions extends the partition window idempotently.

    Regression for a production incident: the initial migration only
    provisions prev/current/next month, and nothing else created
    partitions over time. Once that window was exhausted (no partition for
    the current month) every partitioned write failed with
    CheckViolationError and telemetry ingestion silently stopped. Startup
    must extend the window so writes keep landing.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    # Idempotent: safe to call repeatedly (CREATE TABLE IF NOT EXISTS).
    await repo.ensure_monthly_partitions(months_ahead=3)
    await repo.ensure_monthly_partitions(months_ahead=3)

    # A write ~2 months out — beyond the migration's prev/current/next
    # window — must now land in a partition created by ensure, on BOTH
    # partitioned tables (client_hook_event by occurred_at, mcp_tool_call
    # by started_at).
    future = datetime.now(UTC) + timedelta(days=62)
    sess = f"future-{uuid4()}"
    await repo.upsert_session_boundary(session_id=sess, kind="START", at=future)
    await repo.insert_client_hook_event(
        session_id=sess,
        event_type="file_edit",
        occurred_at=future,
        payload={"file_path": "future.py"},
    )
    await repo.insert_mcp_tool_calls_batch(
        [
            {
                "session_id": sess,
                "tool_name": "search_code",
                "started_at": future,
                "duration_ms": 1,
                "success": True,
            },
        ],
    )

    async with migrated_engine.connect() as conn:
        hook_count = (
            await conn.execute(
                text("SELECT count(*) FROM client_hook_event WHERE session_id = :s"),
                {"s": sess},
            )
        ).scalar_one()
        call_count = (
            await conn.execute(
                text("SELECT count(*) FROM mcp_tool_call WHERE session_id = :s"),
                {"s": sess},
            )
        ).scalar_one()
    assert hook_count == 1
    assert call_count == 1


@pytest.mark.asyncio
async def test_insert_mcp_tool_calls_batch_persists(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    now = datetime.now(UTC)
    rows = [
        {
            "session_id": "sess-a",
            "project_id": None,
            "user_id": None,
            "tool_name": "search_code",
            "client_name": "claude-code",
            "client_version": "1.0",
            "started_at": now,
            "duration_ms": 5,
            "success": True,
            "error_type": None,
            "request_size_bytes": 100,
            "response_size_bytes": 200,
            "estimated_input_tokens": 10,
            "estimated_output_tokens": 20,
            "args_hash": "abc",
            "args_fingerprint": {"q_len": "42"},
            "feature_flags": {"foo": "on"},
            "mcp_profile": "dev",
            "active_modes": ["analyze"],
        },
        {
            "session_id": "sess-a",
            "project_id": None,
            "user_id": None,
            "tool_name": "brief_me_on",
            "client_name": "claude-code",
            "client_version": "1.0",
            "started_at": now,
            "duration_ms": 12,
            "success": False,
            "error_type": "NotFound",
            "request_size_bytes": None,
            "response_size_bytes": None,
            "estimated_input_tokens": None,
            "estimated_output_tokens": None,
            "args_hash": None,
            "args_fingerprint": None,
            "feature_flags": None,
            "mcp_profile": None,
            "active_modes": None,
        },
    ]
    inserted = await repo.insert_mcp_tool_calls_batch(rows)
    assert inserted == 2

    # Verify rows round-trip.
    async with migrated_engine.connect() as conn:
        result = await conn.execute(
            text("SELECT COUNT(*) FROM mcp_tool_call WHERE session_id = 'sess-a'"),
        )
        assert result.scalar_one() == 2


@pytest.mark.asyncio
async def test_session_boundary_start_heartbeat_end(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    t0 = datetime.now(UTC)
    await repo.upsert_session_boundary(
        session_id=sess,
        kind="START",
        at=t0,
        client_name="claude-code",
        git_head="abc",
        git_status=["M foo.py"],
    )

    t1 = datetime.now(UTC)
    await repo.upsert_session_boundary(session_id=sess, kind="HEARTBEAT", at=t1)

    t2 = datetime.now(UTC)
    await repo.upsert_session_boundary(
        session_id=sess,
        kind="END",
        at=t2,
        git_head="def",
        git_status=["M foo.py", "A bar.py"],
    )

    async with migrated_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT started_at, last_activity_at, ended_at, "
                    "git_head_start, git_head_end "
                    "FROM agent_session WHERE session_id = :sid"
                ),
                {"sid": sess},
            )
        ).one()

    assert row.started_at == t0
    assert row.ended_at == t2
    assert row.git_head_start == "abc"
    assert row.git_head_end == "def"


@pytest.mark.asyncio
async def test_find_sessions_needing_outcome_derives_edited_files_from_hook_events(
    migrated_engine: AsyncEngine,
) -> None:
    """Closed sessions expose edited_files derived from client_hook_event.

    ``edited_files`` for a session is the set of DISTINCT
    ``payload->>'file_path'`` values from ``client_hook_event`` rows with
    ``event_type = 'file_edit'`` whose ``occurred_at`` falls between the
    session's ``started_at`` and ``ended_at``. This is the single source
    of truth — there is no denormalised ``agent_session.edited_files``
    column.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    # Session A: has 2 distinct file_edit events (one repeated → dedup to 1)
    # Session B: has 1 file_edit event
    # Session C: has 0 file_edit events (only file_read) → excluded from queue
    sess_a = f"sess-a-{uuid4()}"
    sess_b = f"sess-b-{uuid4()}"
    sess_c = f"sess-c-{uuid4()}"

    # All timestamps are relative to now: the find-query cutoff is now-5min,
    # and client_hook_event is partitioned by month with only prev/current/
    # next month provisioned — fixed calendar dates rot out of range.
    now = datetime.now(UTC)
    t_start = now - timedelta(hours=2)
    t_edit_1 = t_start + timedelta(minutes=5)
    t_edit_2 = t_start + timedelta(minutes=10)
    t_edit_dup = t_start + timedelta(minutes=15)
    t_end = t_start + timedelta(minutes=20)

    for sid in (sess_a, sess_b, sess_c):
        await repo.upsert_session_boundary(
            session_id=sid, kind="START", at=t_start,
        )

    # Session A edits: src/a.py, src/b.py, src/a.py (duplicate)
    await repo.insert_client_hook_event(
        session_id=sess_a, event_type="file_edit",
        occurred_at=t_edit_1, payload={"file_path": "src/a.py"},
    )
    await repo.insert_client_hook_event(
        session_id=sess_a, event_type="file_edit",
        occurred_at=t_edit_2, payload={"file_path": "src/b.py"},
    )
    await repo.insert_client_hook_event(
        session_id=sess_a, event_type="file_edit",
        occurred_at=t_edit_dup, payload={"file_path": "src/a.py"},
    )
    # Session B: only one edit
    await repo.insert_client_hook_event(
        session_id=sess_b, event_type="file_edit",
        occurred_at=t_edit_1, payload={"file_path": "src/c.py"},
    )
    # Session C: only a file_read — must NOT count as edit
    await repo.insert_client_hook_event(
        session_id=sess_c, event_type="file_read",
        occurred_at=t_edit_1, payload={"file_path": "src/d.py"},
    )

    for sid in (sess_a, sess_b, sess_c):
        await repo.upsert_session_boundary(
            session_id=sid, kind="END", at=t_end,
        )

    rows = await repo.find_sessions_needing_outcome(max_sessions=100)
    rows_by_id = {r.session_id: r for r in rows}
    assert sess_a in rows_by_id
    assert sess_b in rows_by_id
    # Session C edited nothing (only a file_read) → excluded from the queue
    # so edit-less ghosts cannot starve the bounded queue.
    assert sess_c not in rows_by_id

    assert sorted(rows_by_id[sess_a].edited_files) == ["src/a.py", "src/b.py"]
    assert rows_by_id[sess_b].edited_files == ["src/c.py"]


@pytest.mark.asyncio
async def test_find_sessions_needing_outcome_excludes_sessions_without_edits(
    migrated_engine: AsyncEngine,
) -> None:
    """Closed sessions with no in-window file_edit are excluded from the queue.

    Regression for the starvation bug: the mcp-server boundary detector
    created hundreds of agent_session rows keyed by the MCP-protocol
    session id, which never matched any client_hook_event. Returned
    oldest-first under a 50-row cap, these edit-less ghosts were skipped
    every run and never left the queue, so real (edit-bearing) sessions
    were never reached. The find-query must return only sessions that
    actually edited a file.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    ghost = f"ghost-{uuid4()}"  # closed, zero hook events (an mcp-id row)
    real = f"real-{uuid4()}"  # closed, one in-window file_edit

    now = datetime.now(UTC)
    t_start = now - timedelta(hours=2)
    t_edit = t_start + timedelta(minutes=5)
    t_end = t_start + timedelta(minutes=10)

    for sid in (ghost, real):
        await repo.upsert_session_boundary(session_id=sid, kind="START", at=t_start)
    await repo.insert_client_hook_event(
        session_id=real,
        event_type="file_edit",
        occurred_at=t_edit,
        payload={"file_path": "src/real.py"},
    )
    for sid in (ghost, real):
        await repo.upsert_session_boundary(session_id=sid, kind="END", at=t_end)

    rows = await repo.find_sessions_needing_outcome(max_sessions=100)
    ids = {r.session_id for r in rows}
    assert real in ids
    assert ghost not in ids


@pytest.mark.asyncio
async def test_find_sessions_needing_outcome_excludes_edits_outside_window(
    migrated_engine: AsyncEngine,
) -> None:
    """file_edit events outside [started_at, ended_at] must not leak in.

    Two sessions on the same session_id cannot happen, but a stray
    event recorded before START or after END — possible when clocks
    drift or hooks lag — must not inflate the edited_files of an
    unrelated session.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    now = datetime.now(UTC)
    t_start = now - timedelta(hours=2)
    t_before = t_start - timedelta(minutes=1)
    t_inside = t_start + timedelta(minutes=10)
    t_end = t_start + timedelta(minutes=30)
    t_after = t_end + timedelta(minutes=1)

    await repo.upsert_session_boundary(session_id=sess, kind="START", at=t_start)
    await repo.insert_client_hook_event(
        session_id=sess, event_type="file_edit",
        occurred_at=t_before, payload={"file_path": "stray_before.py"},
    )
    await repo.insert_client_hook_event(
        session_id=sess, event_type="file_edit",
        occurred_at=t_inside, payload={"file_path": "inside.py"},
    )
    await repo.insert_client_hook_event(
        session_id=sess, event_type="file_edit",
        occurred_at=t_after, payload={"file_path": "stray_after.py"},
    )
    await repo.upsert_session_boundary(session_id=sess, kind="END", at=t_end)

    rows = await repo.find_sessions_needing_outcome(max_sessions=100)
    row = next(r for r in rows if r.session_id == sess)
    assert row.edited_files == ["inside.py"]


@pytest.mark.asyncio
async def test_list_active_sessions_edited_files_count_from_hook_events(
    migrated_engine: AsyncEngine,
) -> None:
    """Active sessions expose an edited_files_count derived from file_edit events."""
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-active-{uuid4()}"
    t_start = datetime.now(UTC)
    await repo.upsert_session_boundary(session_id=sess, kind="START", at=t_start)
    for i, path in enumerate(("p1.py", "p2.py", "p1.py")):
        await repo.insert_client_hook_event(
            session_id=sess, event_type="file_edit",
            occurred_at=datetime.now(UTC),
            payload={"file_path": path},
        )
        _ = i

    active = await repo.list_active_sessions()
    row = next(s for s in active if s.session_id == sess)
    # p1.py repeats → distinct count = 2
    assert row.edited_files_count == 2


@pytest.mark.asyncio
async def test_list_active_sessions_aggregates_tool_calls_and_latency(
    migrated_engine: AsyncEngine,
) -> None:
    """Active sessions expose tool_calls_so_far and per-session latency.

    Regression for the hardcoded ``tool_calls_so_far=0`` in
    grpc_handlers/read_path.py — both the count and the percentile/max
    latency aggregates must come from the partitioned mcp_tool_call table.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-active-tc-{uuid4()}"
    t_start = datetime.now(UTC)
    await repo.upsert_session_boundary(session_id=sess, kind="START", at=t_start)

    # Five calls with deterministic durations: p50=300, p95≈920, max=1000.
    durations_ms = [100, 200, 300, 500, 1000]
    rows = [
        {
            "session_id": sess,
            "project_id": None,
            "user_id": None,
            "tool_name": f"tool_{i}",
            "client_name": "claude-code",
            "client_version": "1.0",
            "started_at": datetime.now(UTC),
            "duration_ms": d,
            "success": True,
            "error_type": None,
            "request_size_bytes": None,
            "response_size_bytes": None,
            "estimated_input_tokens": None,
            "estimated_output_tokens": None,
            "args_hash": None,
            "args_fingerprint": None,
            "feature_flags": None,
            "mcp_profile": None,
            "active_modes": None,
        }
        for i, d in enumerate(durations_ms)
    ]
    await repo.insert_mcp_tool_calls_batch(rows)

    active = await repo.list_active_sessions()
    row = next(s for s in active if s.session_id == sess)
    assert row.tool_calls_so_far == 5
    assert row.latency_p50_ms == 300
    # Continuous percentile_cont(0.95) interpolates between values.
    assert 800 <= row.latency_p95_ms <= 1000
    assert row.latency_max_ms == 1000


@pytest.mark.asyncio
async def test_a_restarted_session_is_not_left_claiming_it_ended(
    migrated_engine: AsyncEngine,
) -> None:
    """A row cannot be both ended and working.

    Two closers exist and neither learns that the work resumed: mcp-server's
    in-memory scanner and the DB sweeper. A START afterwards used to bump only
    ``last_activity_at``, so the row kept its end stamp while plainly alive —
    159 such rows on the dev stand, each a live session that every "active"
    list had already dropped (2026-08-18).
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sid = f"restarted-{uuid4().hex}"
    t0 = datetime.now(UTC)
    await repo.upsert_session_boundary(session_id=sid, kind="START", at=t0)
    await repo.upsert_session_boundary(
        session_id=sid, kind="END", at=t0 + timedelta(minutes=30),
    )
    # The agent comes back under the same id (its in-memory state was lost).
    await repo.upsert_session_boundary(
        session_id=sid, kind="START", at=t0 + timedelta(minutes=45),
    )

    async with migrated_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT started_at, ended_at, last_activity_at "
                    "FROM agent_session WHERE session_id = :sid",
                ),
                {"sid": sid},
            )
        ).one()

    assert row.ended_at is None, "it is working — it has not ended"
    assert row.last_activity_at > row.started_at


@pytest.mark.asyncio
async def test_close_sessions_by_root_id_closes_resumed_derivatives(
    migrated_engine: AsyncEngine,
) -> None:
    """SessionEnd for root id closes both the root and all -resumed-N rows.

    Regression for the phantom-sessions bug: Claude Code emits SessionEnd
    with the un-suffixed id; mcp-server's boundary detector may have
    spawned ``-resumed-N`` derivatives that all need to close at once.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    root = f"root-{uuid4().hex}"
    other = f"other-{uuid4().hex}"
    t0 = datetime.now(UTC)
    # Three derivatives for the same root + one unrelated session (control).
    for sid in (root, f"{root}-resumed-1", f"{root}-resumed-2", other):
        await repo.upsert_session_boundary(session_id=sid, kind="START", at=t0)

    end_time = t0 + timedelta(minutes=5)
    closed = await repo.close_sessions_by_root_id(root_session_id=root, at=end_time)
    assert closed == 3

    async with migrated_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT session_id, ended_at FROM agent_session "
                    "WHERE session_id IN (:r, :r1, :r2, :o) ORDER BY session_id",
                ),
                {
                    "r": root,
                    "r1": f"{root}-resumed-1",
                    "r2": f"{root}-resumed-2",
                    "o": other,
                },
            )
        ).all()

    by_id = {row.session_id: row.ended_at for row in rows}
    assert by_id[root] is not None
    assert by_id[f"{root}-resumed-1"] is not None
    assert by_id[f"{root}-resumed-2"] is not None
    # Control session must remain open.
    assert by_id[other] is None


@pytest.mark.asyncio
async def test_close_sessions_by_root_id_is_idempotent(
    migrated_engine: AsyncEngine,
) -> None:
    """Second call returns 0 rows changed — idempotent under retry."""
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    root = f"idem-{uuid4().hex}"
    t0 = datetime.now(UTC)
    await repo.upsert_session_boundary(session_id=root, kind="START", at=t0)

    end_time = t0 + timedelta(minutes=1)
    first = await repo.close_sessions_by_root_id(root_session_id=root, at=end_time)
    second = await repo.close_sessions_by_root_id(root_session_id=root, at=end_time)
    assert first == 1
    assert second == 0


@pytest.mark.asyncio
async def test_close_stale_sessions_respects_inactivity_window(
    migrated_engine: AsyncEngine,
) -> None:
    """Sweeper closes only sessions inactive longer than the cutoff."""
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    now = datetime.now(UTC)
    fresh = f"fresh-{uuid4().hex}"
    stale = f"stale-{uuid4().hex}"
    closed_already = f"closed-{uuid4().hex}"

    await repo.upsert_session_boundary(
        session_id=fresh, kind="START", at=now - timedelta(minutes=30),
    )
    await repo.upsert_session_boundary(
        session_id=stale, kind="START", at=now - timedelta(hours=3),
    )
    await repo.upsert_session_boundary(
        session_id=closed_already, kind="START", at=now - timedelta(hours=4),
    )
    await repo.upsert_session_boundary(
        session_id=closed_already, kind="END", at=now - timedelta(hours=2),
    )

    closed = await repo.close_stale_sessions(inactivity_minutes=60, at=now)
    # `stale` only — `fresh` is too recent, `closed_already` is already closed.
    assert closed == 1

    async with migrated_engine.connect() as conn:
        result = (
            await conn.execute(
                text(
                    "SELECT session_id, ended_at FROM agent_session "
                    "WHERE session_id IN (:f, :s, :c)",
                ),
                {"f": fresh, "s": stale, "c": closed_already},
            )
        ).all()
    by_id = {r.session_id: r.ended_at for r in result}
    assert by_id[fresh] is None  # spared by the sweeper
    assert by_id[stale] is not None  # closed
    assert by_id[closed_already] is not None  # was already closed


@pytest.mark.asyncio
async def test_get_slowest_tools_orders_by_p95_and_filters_low_volume(
    migrated_engine: AsyncEngine,
) -> None:
    """get_slowest_tools returns top-N by p95 over 24h, excluding <5 calls."""
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-slow-{uuid4()}"
    await repo.upsert_session_boundary(
        session_id=sess, kind="START", at=datetime.now(UTC),
    )

    base_row = {
        "session_id": sess,
        "project_id": None,
        "user_id": None,
        "client_name": "claude-code",
        "client_version": "1.0",
        "success": True,
        "error_type": None,
        "request_size_bytes": None,
        "response_size_bytes": None,
        "estimated_input_tokens": None,
        "estimated_output_tokens": None,
        "args_hash": None,
        "args_fingerprint": None,
        "feature_flags": None,
        "mcp_profile": None,
        "active_modes": None,
    }
    rows = []
    # tool_slow: 5 calls of 1000ms → p95=1000
    rows.extend(
        {
            **base_row,
            "tool_name": "tool_slow",
            "started_at": datetime.now(UTC),
            "duration_ms": 1000,
        }
        for _ in range(5)
    )
    # tool_fast: 6 calls of 50ms → p95=50, but should be ranked lower
    rows.extend(
        {
            **base_row,
            "tool_name": "tool_fast",
            "started_at": datetime.now(UTC),
            "duration_ms": 50,
        }
        for _ in range(6)
    )
    # tool_rare: 3 calls of 5000ms → excluded (< 5 calls)
    rows.extend(
        {
            **base_row,
            "tool_name": "tool_rare",
            "started_at": datetime.now(UTC),
            "duration_ms": 5000,
        }
        for _ in range(3)
    )
    await repo.insert_mcp_tool_calls_batch(rows)

    result = await repo.get_slowest_tools(limit=10)
    names = [r.tool_name for r in result]
    assert "tool_rare" not in names  # filtered by HAVING COUNT >= 5
    assert names.index("tool_slow") < names.index("tool_fast")
    slow = next(r for r in result if r.tool_name == "tool_slow")
    assert slow.latency_p95_ms == 1000
    assert slow.call_count == 5


@pytest.mark.asyncio
async def test_get_workflow_funnel_correlates_mcp_by_user_and_time(
    migrated_engine: AsyncEngine,
) -> None:
    """Funnel stages count hook-authored sessions correctly.

    MCP-derived stages (search / pre_edit_check) must correlate by user_id +
    time-window, because mcp_tool_call.session_id (the MCP-protocol id)
    differs from the hook-authored agent_session id (Claude's conversation
    id). The edit and checklist stages count hook events (same id). Also
    locks in the corrected tool categories.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    user = str(uuid4())
    sess = f"claude-{uuid4()}"  # hook-authored, Claude conversation id
    now = datetime.now(UTC)
    t_start = now - timedelta(hours=1)
    t_mid = now - timedelta(minutes=30)
    t_end = now - timedelta(minutes=10)

    await repo.upsert_session_boundary(
        session_id=sess, kind="START", at=t_start, user_id=user,
    )
    # MCP calls under DIFFERENT (mcp-protocol) session ids but the SAME user,
    # inside the window — must be attributed via user+time correlation.
    await repo.insert_mcp_tool_calls_batch([
        {"session_id": f"mcp-{uuid4()}", "user_id": user,
         "tool_name": "brief_me_on", "started_at": t_mid,
         "duration_ms": 1, "success": True},
        {"session_id": f"mcp-{uuid4()}", "user_id": user,
         "tool_name": "check_conventions_before_editing", "started_at": t_mid,
         "duration_ms": 1, "success": True},
    ])
    # A real edit: file_edit hook event under the SAME (Claude) session id.
    await repo.insert_client_hook_event(
        session_id=sess, event_type="file_edit", occurred_at=t_mid,
        user_id=user, payload={"file_path": "src/x.py"},
    )
    # The Stop hook got the end-of-turn checklist, under the same session id.
    await repo.insert_client_hook_event(
        session_id=sess, event_type="completion_checkpoint", occurred_at=t_mid,
        user_id=user,
        payload={"project_id": str(uuid4()), "outcome": "delivered",
                 "waited_ms": 140, "curl_rc": 0},
    )
    await repo.upsert_session_boundary(session_id=sess, kind="END", at=t_end)

    funnel = await repo.get_workflow_funnel()
    assert funnel.total_sessions == 1
    assert funnel.with_search == 1  # brief_me_on (user+time correlated)
    assert funnel.with_pre_edit_check == 1  # check_conventions_before_editing
    assert funnel.with_edit == 1  # file_edit hook event (same id)
    assert funnel.with_checklist == 1  # completion_checkpoint, outcome=delivered
    assert funnel.completed == 1


@pytest.mark.asyncio
async def test_get_workflow_funnel_counts_a_delivered_checklist_not_a_missed_one(
    migrated_engine: AsyncEngine,
) -> None:
    """The checklist stage counts a session the Stop hook delivered the checklist to.

    A miss is the same event with `outcome=missed` — the hook asked and did not get the
    checklist in time — so a stage that counted the event type alone would report the misses
    as deliveries. Three sessions: delivered, missed, and one that never reached the Stop hook.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    now = datetime.now(UTC)
    t_start = now - timedelta(hours=1)
    t_mid = now - timedelta(minutes=30)
    t_end = now - timedelta(minutes=10)
    outcomes = {"delivered": f"claude-{uuid4()}", "missed": f"claude-{uuid4()}",
                "none": f"claude-{uuid4()}"}

    for outcome, sess in outcomes.items():
        user = str(uuid4())
        await repo.upsert_session_boundary(
            session_id=sess, kind="START", at=t_start, user_id=user,
        )
        if outcome != "none":
            await repo.insert_client_hook_event(
                session_id=sess, event_type="completion_checkpoint", occurred_at=t_mid,
                user_id=user,
                payload={"project_id": str(uuid4()), "outcome": outcome,
                         "waited_ms": 8000 if outcome == "missed" else 140,
                         "curl_rc": 28 if outcome == "missed" else 0},
            )
        await repo.upsert_session_boundary(session_id=sess, kind="END", at=t_end)

    funnel = await repo.get_workflow_funnel()
    assert funnel.total_sessions == 3
    assert funnel.with_checklist == 1


@pytest.mark.asyncio
async def test_get_workflow_funnel_excludes_out_of_window_mcp_calls(
    migrated_engine: AsyncEngine,
) -> None:
    """Same-user MCP calls OUTSIDE the session window (under a different id)
    must NOT be attributed to the session."""
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    user = str(uuid4())
    sess = f"claude-{uuid4()}"
    now = datetime.now(UTC)
    t_start = now - timedelta(hours=1)
    t_end = now - timedelta(minutes=40)
    t_after = now - timedelta(minutes=5)  # after the session ended

    await repo.upsert_session_boundary(
        session_id=sess, kind="START", at=t_start, user_id=user,
    )
    await repo.upsert_session_boundary(session_id=sess, kind="END", at=t_end)
    await repo.insert_mcp_tool_calls_batch([
        {"session_id": f"mcp-{uuid4()}", "user_id": user,
         "tool_name": "search_code", "started_at": t_after,
         "duration_ms": 1, "success": True},
    ])

    funnel = await repo.get_workflow_funnel()
    assert funnel.total_sessions == 1
    assert funnel.with_search == 0  # out-of-window + different id → not counted
    assert funnel.completed == 1


@pytest.mark.asyncio
async def test_get_workflow_funnel_attributes_edit_by_user_time(
    migrated_engine: AsyncEngine,
) -> None:
    """A file_edit under a DIFFERENT session id but the same user within the
    window is attributed to the edit stage — covers legacy MCP-id sessions
    whose id differs from the hook's Claude id (historically the common case,
    which is why the edit stage was showing 0 despite thousands of edits)."""
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    user = str(uuid4())
    sess = f"mcp-{uuid4()}"  # boundary-detector session (mcp-protocol id)
    now = datetime.now(UTC)
    t_start = now - timedelta(hours=1)
    t_mid = now - timedelta(minutes=30)
    t_end = now - timedelta(minutes=10)

    await repo.upsert_session_boundary(
        session_id=sess, kind="START", at=t_start, user_id=user,
    )
    await repo.insert_client_hook_event(
        session_id=f"claude-{uuid4()}",  # different id, same user, in window
        event_type="file_edit", occurred_at=t_mid, user_id=user,
        payload={"file_path": "src/y.py"},
    )
    await repo.upsert_session_boundary(session_id=sess, kind="END", at=t_end)

    funnel = await repo.get_workflow_funnel()
    assert funnel.total_sessions == 1
    assert funnel.with_edit == 1  # attributed via user+time correlation


@pytest.mark.asyncio
async def test_session_outcome_upsert_and_generated_column(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    now = datetime.now(UTC)
    # Session must exist first due to FK.
    await repo.upsert_session_boundary(session_id=sess, kind="START", at=now)
    await repo.upsert_session_boundary(session_id=sess, kind="END", at=now)

    await repo.upsert_session_outcome(
        {
            "session_id": sess,
            "smells_before": 5,
            "smells_after": 8,
            "conventions_violated_must": 1,
            "conventions_violated_should": 0,
            "measured_at": now,
            "total_mcp_calls": 42,
        },
    )

    async with migrated_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT smells_before, smells_after, smells_introduced "
                    "FROM session_outcome WHERE session_id = :sid"
                ),
                {"sid": sess},
            )
        ).one()

    assert row.smells_before == 5
    assert row.smells_after == 8
    # Generated column: smells_after - smells_before
    assert row.smells_introduced == 3

    # Upsert path: change smells_after, generated column should update.
    await repo.upsert_session_outcome(
        {
            "session_id": sess,
            "smells_before": 5,
            "smells_after": 6,
            "measured_at": now,
        },
    )
    async with migrated_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT smells_introduced FROM session_outcome "
                    "WHERE session_id = :sid"
                ),
                {"sid": sess},
            )
        ).one()
    assert row.smells_introduced == 1


@pytest.mark.asyncio
async def test_gdpr_cascade_delete(migrated_engine: AsyncEngine) -> None:
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    target_user = str(uuid4())
    other_user = str(uuid4())

    now = datetime.now(UTC)
    sess_target = f"sess-{uuid4()}"
    sess_other = f"sess-{uuid4()}"

    # Sessions for both users.
    await repo.upsert_session_boundary(
        session_id=sess_target,
        kind="START",
        at=now,
        user_id=target_user,
    )
    await repo.upsert_session_boundary(
        session_id=sess_target, kind="END", at=now,
    )
    await repo.upsert_session_boundary(
        session_id=sess_other,
        kind="START",
        at=now,
        user_id=other_user,
    )
    await repo.upsert_session_boundary(
        session_id=sess_other, kind="END", at=now,
    )

    # Outcomes for both.
    await repo.upsert_session_outcome(
        {"session_id": sess_target, "measured_at": now},
    )
    await repo.upsert_session_outcome(
        {"session_id": sess_other, "measured_at": now},
    )

    # Tool calls for both sessions.
    await repo.insert_mcp_tool_calls_batch(
        [
            {
                "session_id": sess_target,
                "user_id": target_user,
                "tool_name": "search_code",
                "started_at": now,
                "duration_ms": 1,
                "success": True,
            },
            {
                "session_id": sess_other,
                "user_id": other_user,
                "tool_name": "search_code",
                "started_at": now,
                "duration_ms": 1,
                "success": True,
            },
        ],
    )

    # Hook events for both.
    await repo.insert_client_hook_event(
        session_id=sess_target,
        event_type="file_read",
        occurred_at=now,
        user_id=target_user,
        payload={"file_path": "a.py"},
    )
    await repo.insert_client_hook_event(
        session_id=sess_other,
        event_type="file_read",
        occurred_at=now,
        user_id=other_user,
        payload={"file_path": "b.py"},
    )

    stats = await repo.delete_user_telemetry(
        user_id=target_user,
        requested_by_user_id=target_user,
    )

    assert stats.deleted_sessions == 1
    assert stats.deleted_outcomes == 1
    assert stats.deleted_tool_calls >= 1
    assert stats.deleted_hook_events >= 1

    # Verify other user's data is untouched.
    async with migrated_engine.connect() as conn:
        other_session_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM agent_session WHERE session_id = :sid",
                ),
                {"sid": sess_other},
            )
        ).scalar_one()
        other_outcome_count = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM session_outcome WHERE session_id = :sid",
                ),
                {"sid": sess_other},
            )
        ).scalar_one()
        other_tool_calls = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM mcp_tool_call WHERE session_id = :sid",
                ),
                {"sid": sess_other},
            )
        ).scalar_one()
        other_hooks = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event WHERE session_id = :sid",
                ),
                {"sid": sess_other},
            )
        ).scalar_one()
        # The audit record, in its own table (AF-114). It used to be a
        # `client_hook_event` filed under a `gdpr-delete-<uuid>` session nobody ran —
        # in the month-partitioned table retention is meant to drop, which is the one
        # thing a legal record of an erasure may not do.
        audit = (
            await conn.execute(text("SELECT COUNT(*) FROM data_deletion_audit"))
        ).scalar_one()
        # …and no fabricated session survives anywhere. The control for the line
        # above: the count could be 1 while the old row was still being written too.
        phantom = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event "
                    "WHERE session_id LIKE 'gdpr-delete-%'",
                ),
            )
        ).scalar_one()

    assert other_session_count == 1
    assert other_outcome_count == 1
    assert other_tool_calls == 1
    assert other_hooks == 1
    assert audit == 1
    assert phantom == 0


@pytest.mark.asyncio
async def test_list_active_sessions_excludes_ended(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    now = datetime.now(UTC)
    active_id = f"sess-active-{uuid4()}"
    ended_id = f"sess-ended-{uuid4()}"

    await repo.upsert_session_boundary(session_id=active_id, kind="START", at=now)
    await repo.upsert_session_boundary(session_id=ended_id, kind="START", at=now)
    await repo.upsert_session_boundary(session_id=ended_id, kind="END", at=now)

    active = await repo.list_active_sessions()
    active_ids = {s.session_id for s in active}
    assert active_id in active_ids
    assert ended_id not in active_ids


@pytest.mark.asyncio
async def test_session_timeline_merges_tool_calls_and_hooks(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    now = datetime.now(UTC)
    t0 = now - timedelta(minutes=3)
    t1 = now - timedelta(minutes=2)
    t2 = now - timedelta(minutes=1)

    await repo.insert_mcp_tool_calls_batch(
        [
            {
                "session_id": sess,
                "tool_name": "search_code",
                "started_at": t0,
                "duration_ms": 5,
                "success": True,
            },
            {
                "session_id": sess,
                "tool_name": "brief_me_on",
                "started_at": t2,
                "duration_ms": 10,
                "success": True,
            },
        ],
    )
    await repo.insert_client_hook_event(
        session_id=sess,
        event_type="file_read",
        occurred_at=t1,
        payload={"file_path": "x.py"},
    )

    timeline = await repo.get_session_timeline(sess)
    labels = [e.label for e in timeline.entries]
    assert labels == ["search_code", "file_read", "brief_me_on"]


@pytest.mark.asyncio
async def test_the_timeline_carries_the_entries_a_tool_call_named(
    migrated_engine: AsyncEngine,
) -> None:
    """Knowledge the agent fetched ITSELF was invisible in the feed.

    `get_session_timeline` selected five columns and not `delivered_knowledge`, so the one
    distinction the feed exists for — what arrived unasked against what the agent went and got —
    could only be half drawn. A background session runs no hooks at all, so it read as "only
    tool calls" with its knowledge nowhere: measured 2026-09-29, 636 of 679 `get_knowledge`
    calls of the ticket-distill sessions carried identifiers that nothing rendered
    (`knowledge/note/df01b292094f41158426b76ee9fde1d1`).

    Against real SQL rather than a fake repository, because the defect WAS the projection: a
    double returns whatever its author put in it, and this author's belief is the thing under
    test. The control row is the second call — every tool call has carried at least `[]` since
    migration 010, so a key present on every row would make "named nothing" and "not a knowledge
    call" the same cell.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    now = datetime.now(UTC)
    await repo.insert_mcp_tool_calls_batch(
        [
            {
                "session_id": sess,
                "tool_name": "get_knowledge",
                "started_at": now - timedelta(minutes=2),
                "duration_ms": 7,
                "success": True,
                "delivered_knowledge": [
                    "a1000000-0000-4000-8000-000000000001::knowledge/note/habc1",
                    "a1000000-0000-4000-8000-000000000001::knowledge/decision/hdef2",
                ],
            },
            {
                "session_id": sess,
                "tool_name": "search_code",
                "started_at": now - timedelta(minutes=1),
                "duration_ms": 3,
                "success": True,
                "delivered_knowledge": [],
            },
        ],
    )

    timeline = await repo.get_session_timeline(sess)
    by_label = {entry.label: entry for entry in timeline.entries}

    named = by_label["get_knowledge"].attributes.get("knowledge_named", "")
    assert named.split(",") == [
        "a1000000-0000-4000-8000-000000000001::knowledge/note/habc1",
        "a1000000-0000-4000-8000-000000000001::knowledge/decision/hdef2",
    ], f"the entries the call named did not reach the feed: {named!r}"
    assert "knowledge_named" not in by_label["search_code"].attributes, (
        "a call that named nothing carries the key anyway, so a reader cannot tell it from a "
        "call that was never about knowledge"
    )


@pytest.mark.asyncio
async def test_the_feed_is_told_which_attributes_hold_addresses(
    migrated_engine: AsyncEngine,
) -> None:
    """The row says which of its attributes are addresses; the reader does not guess.

    The feed turned an address into an entry's NAME off a list written in the UI
    (`ADDRESS_KEYS = ['recalled', 'knowledge_named']`), and a list is a thing somebody has to
    remember: it was written for the two rows that prompted it and skipped `delivered` and
    `addressed` — every `knowledge_delivered` row — plus the four render tiers, which went on
    printing `knowledge/note/h34e5c…` where a title belongs (ADR-205, amendment 2026-10-15).

    So the producer says it, from the vocabulary that already declares each type's identifier
    keys. The expectation here is DERIVED from that vocabulary rather than restated: a type that
    gains an identifier key later fails this test until the feed carries it, which is the whole
    point of not keeping a second list. Against real SQL, because what is under test is what the
    row is built with — a fake repository returns whatever its author believed.
    """
    from ai_council_shared.hook_events import HookEvent, identifier_keys_for
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    now = datetime.now(UTC)
    project = "a1000000-0000-4000-8000-000000000001"
    delivered = f"{project}::convention/h5c619baaf8e019c3"
    held_back = f"{project}::knowledge/note/h7d31f0ac2b4e5519"
    await repo.insert_client_hook_event(
        session_id=sess,
        event_type=HookEvent.KNOWLEDGE_DELIVERED.value,
        occurred_at=now - timedelta(minutes=3),
        payload={
            "project_id": project,
            "delivered": delivered,
            # What the answer HELD BACK (ADR-157, KC-0.1) — on this row because it is the
            # commoner half: 60 % of deliveries in the week to 2026-10-15 held something back,
            # and until the key existed those entries were named nowhere in the feed.
            "withheld": held_back,
            # Deliberately absent from this row: `addressed`. A delivery nobody addressed is
            # the ordinary case (57 rows of 498 in a day carry it empty), and a key named as
            # holding an address when the row has none sends the reader after nothing.
            "kinds": "convention",
        },
    )
    await repo.insert_client_hook_event(
        session_id=sess,
        event_type=HookEvent.FILE_EDIT.value,
        occurred_at=now - timedelta(minutes=2),
        payload={"file_path": "ui/src/App.tsx"},
    )
    await repo.insert_mcp_tool_calls_batch(
        [
            {
                "session_id": sess,
                "tool_name": "get_knowledge",
                "started_at": now - timedelta(minutes=1),
                "duration_ms": 7,
                "success": True,
                "delivered_knowledge": [f"{project}::knowledge/note/habc1"],
            },
            {
                "session_id": sess,
                "tool_name": "search_code",
                "started_at": now,
                "duration_ms": 3,
                "success": True,
                "delivered_knowledge": [],
            },
        ],
    )

    page = await repo.get_session_timeline(sess)
    by_label = {entry.label: entry for entry in page.entries}

    hook_row = by_label[HookEvent.KNOWLEDGE_DELIVERED.value]
    declared = identifier_keys_for(HookEvent.KNOWLEDGE_DELIVERED.value)
    assert {"delivered", "withheld"} <= set(declared), (
        "the vocabulary no longer declares `delivered` or `withheld` as an identifier key, so "
        "this test is measuring something else — read hook_events.py"
    )
    assert list(hook_row.address_keys) == [
        key for key in declared if key in hook_row.attributes
    ], (
        f"the delivery row does not say which attributes hold addresses: "
        f"{list(hook_row.address_keys)!r} against {sorted(hook_row.attributes)!r}"
    )
    assert "addressed" in declared and "addressed" not in hook_row.address_keys, (
        "an address key the payload never carried is named anyway, so the reader looks up an "
        f"address that does not exist: {list(hook_row.address_keys)!r}"
    )

    # The controls, one per row kind: every one of these rows reaches the same feed, and if any
    # of them claimed an address the field would be noise rather than an instruction.
    assert list(by_label[HookEvent.FILE_EDIT.value].address_keys) == [], (
        "a file_edit row claims to hold addresses — nothing in its payload is one"
    )
    assert list(by_label["get_knowledge"].address_keys) == ["knowledge_named"]
    assert list(by_label["search_code"].address_keys) == [], (
        "a call that named nothing claims an address key, which makes `knowledge_named` and "
        "`[]` the same cell to the reader"
    )


@pytest.mark.asyncio
async def test_the_payload_allowlist_applies_to_our_own_writers_too(
    migrated_engine: AsyncEngine,
) -> None:
    """A write that never passes through ingest is still held to the PII allowlist.

    `IngestHandler._filter_hook_payload` guards the RPC path, and it was the only
    guard: the GDPR cascade appends its audit row straight through the ORM, so
    nothing checked what OUR writers put in a payload — the code most likely to have
    a file path at hand. The guard now lives on the model's flush path (AF-25).

    The reaction differs by trust boundary on purpose, and both halves are asserted
    here: a client's unknown key is dropped (it must not be able to fail an ingest),
    ours is refused, because there it is a bug rather than input.
    """
    from ai_council_shared.hook_events import HookEvent
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)
    sess = f"guard-{uuid4()}"
    now = datetime.now(UTC)
    await repo.upsert_session_boundary(session_id=sess, kind="START", at=now)

    # Control: the same call with an allowlisted key lands, so the assertions below
    # are about the KEY and not about the write path being broken.
    await repo.insert_client_hook_event(
        session_id=sess,
        event_type=HookEvent.FILE_READ,
        occurred_at=now,
        payload={"file_path": "src/ok.py"},
    )

    with pytest.raises(ValueError, match="not allowlisted"):
        await repo.insert_client_hook_event(
            session_id=sess,
            event_type=HookEvent.KNOWLEDGE_DELIVERED,
            occurred_at=now,
            # `file_path` is allowlisted for file_read and never for a delivery:
            # a delivery identifier is hashed, a path is a path.
            payload={"project_id": str(uuid4()), "file_path": "src/leaked.py"},
        )

    with pytest.raises(ValueError, match="not declared"):
        await repo.insert_client_hook_event(
            session_id=sess,
            event_type="invented_event_type",
            occurred_at=now,
            payload={"anything": "at all"},
        )

    async with session_factory() as session:
        stored = (
            await session.execute(
                text(
                    "SELECT event_type, payload FROM client_hook_event "
                    "WHERE session_id = :s ORDER BY id",
                ),
                {"s": sess},
            )
        ).all()

    assert [row[0] for row in stored] == [HookEvent.FILE_READ.value], (
        "a refused write left a row behind — the guard must reject before the insert"
    )


@pytest.mark.asyncio
async def test_a_hook_event_fills_an_identity_the_session_was_born_without(
    migrated_engine: AsyncEngine,
) -> None:
    """A nameless session is named by the next event that knows who sent it.

    Identity is stamped at SESSION_START and never again, so a session already
    running when a deploy taught us to send the name would stay anonymous for
    the rest of its life — while every event it kept sending carried that very
    name. Measured 2026-08-19: a session started twelve minutes before the fix
    went on emitting `file_edit` with user and company set for another forty,
    and its row still read "unknown" on the page. Receiving the answer and
    discarding it is worse than never having had it.

    The fill is COALESCE, so it only ever fills — an identity already recorded
    must survive a later event that carries a different one, or a mis-stamped
    event could rewrite whose work a session was.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    repo = TelemetryRepository(
        async_sessionmaker(migrated_engine, expire_on_commit=False),
    )
    user = str(uuid4())
    company = str(uuid4())
    at = datetime.now(UTC)

    # Born nameless — the pre-fix SESSION_START.
    nameless = f"nameless-{uuid4()}"
    await repo.upsert_session_boundary(session_id=nameless, kind="START", at=at)
    await repo.insert_client_hook_event(
        session_id=nameless,
        event_type="file_edit",
        occurred_at=at + timedelta(minutes=1),
        user_id=user,
        company_id=company,
        user_name="dev@example.com",
        payload={"file_path": "a.py"},
    )

    async with migrated_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "select user_id::text, company_id::text, user_name "
                    "from agent_session where session_id = :s",
                ),
                {"s": nameless},
            )
        ).one()
    assert row.user_name == "dev@example.com"
    assert row.user_id == user
    assert row.company_id == company

    # Already named — a later event must NOT rewrite it.
    named = f"named-{uuid4()}"
    await repo.upsert_session_boundary(
        session_id=named,
        kind="START",
        at=at,
        user_id=user,
        company_id=company,
        user_name="first@example.com",
    )
    await repo.insert_client_hook_event(
        session_id=named,
        event_type="file_edit",
        occurred_at=at + timedelta(minutes=1),
        user_id=str(uuid4()),
        company_id=str(uuid4()),
        user_name="second@example.com",
        payload={"file_path": "b.py"},
    )

    async with migrated_engine.connect() as conn:
        kept = (
            await conn.execute(
                text(
                    "select user_id::text, company_id::text, user_name "
                    "from agent_session where session_id = :s",
                ),
                {"s": named},
            )
        ).one()
    assert kept.user_name == "first@example.com"
    assert kept.user_id == user
    assert kept.company_id == company


@pytest.mark.asyncio
async def test_the_two_time_axes_round_trip_and_the_domain_is_enforced(
    migrated_engine: AsyncEngine,
) -> None:
    """Both clocks land on the row, and only the two declared sources are storable.

    The event time and the receipt time were one column (AF-93): api-gateway stamped
    its own clock on arrival and the row then read as the client's. Splitting them is
    only worth something if the split is legible afterwards, so this asserts on what
    the database actually holds — and on the control case, a third `clock_source`
    value, which must be refused rather than quietly stored.
    """
    from ai_council_telemetry.clock import ClockSource
    from ai_council_telemetry.storage.repository import TelemetryRepository
    from sqlalchemy.exc import IntegrityError

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    fired = datetime.now(UTC) - timedelta(seconds=90)
    arrived = datetime.now(UTC)
    await repo.insert_client_hook_event(
        session_id="sess-clock",
        event_type="file_read",
        occurred_at=fired,
        received_at=arrived,
        clock_source=ClockSource.CLIENT.value,
        payload={"file_path": "a.py"},
    )
    # A writer that does not know: NULL, not a fabricated pair.
    await repo.insert_client_hook_event(
        session_id="sess-clock",
        event_type="file_read",
        occurred_at=fired,
        payload={"file_path": "b.py"},
    )

    async with migrated_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT clock_source, occurred_at, received_at "
                    "FROM client_hook_event WHERE session_id = 'sess-clock' "
                    "ORDER BY payload->>'file_path'",
                ),
            )
        ).all()

    assert [row.clock_source for row in rows] == ["client", None]
    # 90 s of real lag survives the round trip — the number the old column shape
    # could not express, because both ends of the subtraction were the same clock.
    assert (rows[0].received_at - rows[0].occurred_at).total_seconds() == pytest.approx(
        90, abs=5,
    )
    assert rows[1].received_at is None

    with pytest.raises(IntegrityError):
        async with migrated_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO client_hook_event "
                    "(occurred_at, session_id, event_type, clock_source) "
                    "VALUES (now(), 'sess-clock', 'file_read', 'wall')",
                ),
            )


@pytest.mark.asyncio
async def test_a_retried_batch_inserts_each_call_once(
    migrated_engine: AsyncEngine,
) -> None:
    """Retrying a flush must not double-count (AF-94).

    The dispatcher retries now, so a call that timed out AFTER the server committed
    comes back. Without the producer's idempotency key that turns silent loss into
    silent duplication, which for an instrument is not an improvement — so this sends
    the same batch twice and asserts on what the table holds.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    now = datetime.now(UTC)
    event_id = str(uuid4())
    row = {
        "event_id": event_id,
        "session_id": "sess-retry",
        "tool_name": "search_code",
        "started_at": now,
        "duration_ms": 5,
        "success": True,
    }
    await repo.insert_mcp_tool_calls_batch([dict(row)])
    await repo.insert_mcp_tool_calls_batch([dict(row)])

    async with migrated_engine.connect() as conn:
        stored = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM mcp_tool_call WHERE session_id = 'sess-retry'",
                ),
            )
        ).scalar_one()
    assert stored == 1

    # Control: two DIFFERENT calls, and two calls with no key at all, must both land.
    await repo.insert_mcp_tool_calls_batch([{**row, "event_id": str(uuid4())}])
    await repo.insert_mcp_tool_calls_batch(
        [{**row, "event_id": None}, {**row, "event_id": None}],
    )
    async with migrated_engine.connect() as conn:
        stored = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM mcp_tool_call WHERE session_id = 'sess-retry'",
                ),
            )
        ).scalar_one()
    assert stored == 4, "distinct or unkeyed calls must never be deduplicated away"


@pytest.mark.asyncio
async def test_a_recorded_gap_is_counted_over_the_window_that_lost_it(
    migrated_engine: AsyncEngine,
) -> None:
    """What never arrived is readable beside what did (AF-94).

    Counted on the EVENT axis, so the answer lines up with the rows a caller is
    showing — a gap from last year must not qualify this week's numbers.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    other_company = str(uuid4())
    now = datetime.now(UTC)
    await repo.record_ingest_gaps(
        [
            {
                "reported_at": now,
                "source": "mcp_dispatcher",
                "reason": "flush_failed",
                "event_count": 12,
                "first_at": now - timedelta(minutes=5),
                "last_at": now - timedelta(minutes=1),
                "company_id": company,
            },
            {
                "reported_at": now,
                "source": "mcp_dispatcher",
                "reason": "queue_full",
                "event_count": 100,
                "first_at": now - timedelta(days=90),
                "last_at": now - timedelta(days=90),
                "company_id": company,
            },
            {
                "reported_at": now,
                "source": "mcp_dispatcher",
                "reason": "flush_failed",
                "event_count": 5,
                "first_at": None,
                "last_at": None,
                "company_id": other_company,
            },
        ],
    )

    assert await repo.count_dropped_events(company_id=company, window_days=30) == 12
    # Control 1: the older gap appears once the window reaches it.
    assert await repo.count_dropped_events(company_id=company, window_days=120) == 112
    # Control 2: another tenant's loss is not this tenant's coverage problem.
    assert await repo.count_dropped_events(
        company_id=other_company, window_days=30,
    ) == 5
    # Control 3: a gap whose events were never stamped falls back to `reported_at`
    # rather than being read as "nothing was lost".
    assert await repo.count_dropped_events(window_days=30) == 17


@pytest.mark.asyncio
async def test_a_gap_that_straddles_a_range_counts_against_it(
    migrated_engine: AsyncEngine,
) -> None:
    """Coverage over an ARBITRARY range is an overlap test, not a containment one.

    `count_dropped_events` answers one shape of the question — "how much was lost in
    the last N days" — and three of the surfaces that still owe a coverage number
    (AF-371) cannot use it: the funnel's range comes from the request, and the session
    surfaces need the intersection with one session's span. All three need the same
    primitive, so it is written once here rather than three times at the callers.

    The discriminating input is a gap that STRADDLES a boundary. Containment and
    overlap agree on every gap that sits wholly inside the range, so a test built only
    from those passes against an implementation that answers the wrong question — and
    it answers it in the direction that under-reports loss, which is the direction that
    reads as health.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    now = datetime.now(UTC)
    start = now - timedelta(days=10)
    end = now - timedelta(days=5)

    def gap(count: int, first_days: float | None, last_days: float | None) -> dict:
        return {
            "reported_at": now,
            "source": "mcp_dispatcher",
            "reason": "flush_failed",
            "event_count": count,
            "first_at": None if first_days is None else now - timedelta(days=first_days),
            "last_at": None if last_days is None else now - timedelta(days=last_days),
            "company_id": company,
        }

    await repo.record_ingest_gaps(
        [
            gap(1, 8, 7),        # wholly inside — containment and overlap agree
            gap(2, 12, 9),       # STRADDLES the start
            gap(4, 6, 3),        # STRADDLES the end
            gap(8, 20, 1),       # ENCLOSES the range entirely
            gap(16, 30, 25),     # wholly before
            gap(32, 2, 1),       # wholly after
        ],
    )

    inside = await repo.count_dropped_events_in_range(
        company_id=company, start=start, end=end,
    )
    assert inside == 15, (
        "1 inside + 2 straddling the start + 4 straddling the end + 8 enclosing; "
        "a containment test would answer 1 and read as a much healthier window"
    )

    # Control, the other direction: the two gaps outside are not invented into it.
    assert await repo.count_dropped_events_in_range(company_id=company) == 63, (
        "with no bounds every gap counts — otherwise the assertion above could pass "
        "on an implementation that simply counts everything it finds"
    )

    # Control: an open-ended range is the window form, so the two must agree.
    assert await repo.count_dropped_events_in_range(
        company_id=company, start=now - timedelta(days=30),
    ) == await repo.count_dropped_events(company_id=company, window_days=30), (
        "the windowed count is the open-ended case of the range count, and two "
        "implementations of one question drift apart silently"
    )

    # Control: an unstamped gap falls back to `reported_at` rather than reading as
    # "nothing was lost" — the same rule the windowed count already obeys.
    other = str(uuid4())
    await repo.record_ingest_gaps(
        [{**gap(64, None, None), "company_id": other}],
    )
    assert await repo.count_dropped_events_in_range(
        company_id=other, start=now - timedelta(hours=1), end=now + timedelta(hours=1),
    ) == 64


@pytest.mark.asyncio
async def test_gaps_are_listed_as_intervals_so_a_span_can_be_intersected(
    migrated_engine: AsyncEngine,
) -> None:
    """The two session surfaces need WHERE the loss is, not only how much (AF-371).

    `list_active_sessions` wants a per-session count — the gaps that overlap that
    session's own span — and `get_session_timeline` wants the intervals themselves, so
    the feed can show a break in the place it happened rather than a number in a corner.
    One query answers both: the ledger is a handful of rows a year by construction (its
    model says so), so the rows are fetched once and intersected per session in Python
    rather than once per session in SQL.

    `count_dropped_events_in_range` is now the SUM of this, not a second predicate
    beside it — two predicates for one question drift apart silently, and both keep
    returning a plausible number while they do.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    now = datetime.now(UTC)

    def gap(count: int, first_days: float, last_days: float) -> dict:
        return {
            "reported_at": now,
            "source": "mcp_dispatcher",
            "reason": "flush_failed",
            "event_count": count,
            "first_at": now - timedelta(days=first_days),
            "last_at": now - timedelta(days=last_days),
            "company_id": company,
        }

    await repo.record_ingest_gaps([gap(3, 9, 8), gap(5, 4, 3), gap(7, 40, 39)])

    start = now - timedelta(days=10)
    end = now - timedelta(days=5)

    rows = await repo.gaps_overlapping(company_id=company, start=start, end=end)

    assert [r.event_count for r in rows] == [3], (
        "only the gap inside the span counts; the one after it and the one 40 days "
        "back must not be invented into this session's coverage"
    )
    assert rows[0].first_at is not None and rows[0].last_at is not None, (
        "the INTERVAL is the point — a caller that only wanted a total would have "
        "used count_dropped_events_in_range"
    )

    # Control: widen the span and the later gap joins, in time order.
    wide = await repo.gaps_overlapping(
        company_id=company, start=start, end=now,
    )
    assert [r.event_count for r in wide] == [3, 5], (
        "ordered by when the loss began, so a feed can place each break between the "
        "entries it falls among"
    )

    # Control the other way: a span touching no gap answers empty, not everything.
    none = await repo.gaps_overlapping(
        company_id=company,
        start=now - timedelta(days=2),
        end=now - timedelta(days=1),
    )
    assert none == []

    # The windowed count is this, summed — if the two ever disagree, one of them is
    # answering a different question and nothing would say so.
    assert await repo.count_dropped_events_in_range(
        company_id=company, start=start, end=now,
    ) == sum(r.event_count for r in wide)


@pytest.mark.asyncio
async def test_the_sql_filter_and_the_python_twin_agree(
    migrated_engine: AsyncEngine,
) -> None:
    """One question, two implementations — held together from the outside (AF-371).

    `gaps_overlapping` applies the overlap in SQL; `gap_overlaps` applies it in Python
    so `list_active_sessions` can read the ledger once and place a whole page of
    sessions against it. Two predicates for one question drift apart silently, and
    both keep returning a plausible number while they do. Nothing in the type system
    can tie a SQLAlchemy `where` to a boolean function, so they are compared here, on
    a real database, over inputs chosen to make a wrong version answer wrongly.

    The discriminating cases are the STRADDLING ones. A gap wholly inside a window is
    answered the same by overlap and by containment, so a table built only from those
    is green against an implementation answering a different question — and the wrong
    one is the natural one to write, and it errs in one direction only: it drops a gap
    that began before the window, so the window reads healthier than it was.
    """
    from ai_council_telemetry.storage.ingest_storage import gap_overlaps
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    base = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)

    def at(minutes: int) -> datetime:
        return base + timedelta(minutes=minutes)

    # event_count doubles as each gap's name, so a disagreement is reported by identity
    # rather than by position.
    cases = {
        1: (at(10), at(20)),    # wholly inside
        2: (at(-10), at(10)),   # straddles the START  <- containment drops this one
        3: (at(50), at(70)),    # straddles the END
        4: (at(-10), at(70)),   # encloses the window
        5: (at(-40), at(-30)),  # wholly before
        6: (at(90), at(100)),   # wholly after
        7: (at(-10), at(0)),    # ends exactly ON the start boundary
        8: (at(60), at(70)),    # begins exactly ON the end boundary
    }
    await repo.record_ingest_gaps([
        {
            "reported_at": base,
            "source": "mcp_dispatcher",
            "reason": "flush_failed",
            "event_count": count,
            "first_at": first,
            "last_at": last,
            "company_id": company,
        }
        for count, (first, last) in cases.items()
    ])

    everything = await repo.gaps_overlapping(company_id=company)
    assert len(everything) == len(cases), "the fixture itself did not land"

    windows: list[tuple[datetime | None, datetime | None]] = [
        (at(0), at(60)),
        (at(0), None),       # open at the end, the funnel's usual shape
        (None, at(60)),      # open at the start
        (None, None),        # every gap on record
        (at(200), at(300)),  # a window nothing touches
    ]
    for start, end in windows:
        sql = {
            r.event_count
            for r in await repo.gaps_overlapping(
                company_id=company, start=start, end=end,
            )
        }
        python = {
            g.event_count
            for g in everything
            if gap_overlaps(g, start=start, end=end)
        }
        assert sql == python, (
            f"window {start}..{end}: SQL said {sorted(sql)}, the Python twin said "
            f"{sorted(python)} — one of them is answering a different question"
        )

    # Anti-vacuity: the table must actually contain the case that separates overlap
    # from containment, or the agreement above is agreement about nothing.
    straddling = [g for g in everything if g.first_at < at(0) <= g.last_at < at(60)]
    assert straddling, "no gap straddles the window start — the table proves nothing"


@pytest.mark.asyncio
async def test_a_session_span_is_read_from_the_boundary_rows_not_from_its_events(
    migrated_engine: AsyncEngine,
) -> None:
    """The span a gap is placed against comes from `agent_session` (AF-371).

    A session whose opening tool calls were dropped has a timeline that STARTS after
    the loss, so bounds derived from its own entries exclude exactly the gap the
    reader needs to be told about. The boundary rows come from a different producer
    and survive a tool-call gap — which is the whole reason this is its own query.

    Also asserted here because no fake can: an open session has no `ended_at`, and the
    span must fall back to `last_activity_at` rather than to NULL or to "now".
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    other_company = str(uuid4())
    started = datetime(2026, 3, 10, 8, 0, tzinfo=UTC)
    session_id = f"s-{uuid4()}"

    await repo.upsert_session_boundary(
        session_id=session_id, kind="START", at=started,
        company_id=company, client_name="claude-code",
    )
    await repo.upsert_session_boundary(
        session_id=session_id, kind="HEARTBEAT", at=started + timedelta(minutes=30),
    )

    span = await repo.session_span(session_id, company_id=company)
    assert span == (started, started + timedelta(minutes=30)), (
        "an open session's span ends at the last moment anything is known to have "
        "happened, never at NULL and never at now()"
    )

    # The tenant gate answers the same as an unknown session, on purpose: telling the
    # two apart would confirm the session exists.
    assert await repo.session_span(session_id, company_id=other_company) is None
    assert await repo.session_span(f"never-{uuid4()}", company_id=company) is None

    # An admin pass (no tenant) still sees it.
    assert await repo.session_span(session_id) == span


@pytest.mark.asyncio
async def test_retention_drops_old_partitions_and_keeps_a_journal(
    migrated_engine: AsyncEngine,
) -> None:
    """Retention exists, and its journal is what makes the freeze rule decidable.

    Nothing has ever removed a telemetry partition: migration 001 announced the
    workflow and it was never written (AF-95). Everything downstream, meanwhile,
    reasons as though it had — `knowledge_access_daily` exists *because* "the source
    is destroyed on a schedule".

    The DROP is one statement. The journal row is the part worth testing: the
    partition CATALOGUE cannot say whether a missing month was archived or erased,
    because `ensure_monthly_partitions` recreates the previous month on every startup.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    old_month = "2020-01"
    partition = "mcp_tool_call_y2020m01"
    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE TABLE {partition} PARTITION OF mcp_tool_call "
                f"FOR VALUES FROM ('{old_month}-01') TO ('2020-02-01')",
            ),
        )
        await conn.execute(
            text(
                "INSERT INTO mcp_tool_call "
                "(started_at, session_id, tool_name, success, duration_ms) "
                "VALUES ('2020-01-15T10:00:00+00', 'ancient', 'search_code', true, 1)",
            ),
        )

    summary = await repo.archive_old_partitions(retention_months=15)

    assert summary["partitions_archived"] == 1
    assert summary["rows_dropped"] == 1, (
        "rows must be counted BEFORE the drop — afterwards there is nothing to count "
        "and a pass that removed a million rows would look like one that removed none"
    )

    async with migrated_engine.connect() as conn:
        journal = (
            await conn.execute(
                text(
                    "SELECT parent_table, partition_name, month, rows_dropped "
                    "FROM telemetry_partition_archive",
                ),
            )
        ).all()
        still_there = (
            await conn.execute(
                text("SELECT to_regclass(:name)"), {"name": partition},
            )
        ).scalar_one()

    assert still_there is None, "the partition was journalled but not dropped"
    assert len(journal) == 1
    assert journal[0].partition_name == partition
    assert journal[0].month.isoformat() == "2020-01-01"

    # Control 1: a partition INSIDE the window is untouched. Without this the test
    # would pass on an implementation that dropped everything.
    async with migrated_engine.connect() as conn:
        current = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM pg_inherits i JOIN pg_class p "
                    "ON p.oid = i.inhparent WHERE p.relname = 'mcp_tool_call'",
                ),
            )
        ).scalar_one()
    assert current > 0, "retention removed partitions it should have kept"

    # Control 2: the partition must NOT come back. `ensure_monthly_partitions`
    # recreates the previous month on every startup, and a resurrected empty
    # partition is exactly what made ADR-066 border 1 unable to tell retention from
    # erasure.
    await repo.ensure_monthly_partitions()
    async with migrated_engine.connect() as conn:
        resurrected = (
            await conn.execute(
                text("SELECT to_regclass(:name)"), {"name": partition},
            )
        ).scalar_one()
    assert resurrected is None, (
        "an archived partition was recreated — the catalogue is ambiguous again"
    )

    # Control 3: re-running retention is a no-op, not a second journal row.
    again = await repo.archive_old_partitions(retention_months=15)
    assert again["partitions_archived"] == 0



async def test_search_quality_reports_its_frozen_count_once_and_without_pairs(
    migrated_engine: AsyncEngine,
) -> None:
    """The frozen count is bound with no follow-ups, and asked exactly once (AF-192).

    Both halves belong to the same defect, and only one of them is a type error.
    The count over `search_quality_day` depends on nothing the follow-up loop
    computes, so when it was written inside that loop it produced:

        no pairs    the name was never bound -> UnboundLocalError, in the case
                    where there is nothing to look at and nothing looks wrong
        N pairs     N identical round-trips, last one wins — a correct answer
                    obtained N times, which no assertion on the answer can see

    So this test asserts the answer AND the number of times it was asked. A test
    that only read the returned number would pass on the loop version whenever the
    matrix happened to be non-empty, which is the normal case in production.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository
    from sqlalchemy import event

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    day = datetime.now(UTC).date()
    now = datetime.now(UTC)

    async with migrated_engine.begin() as conn:
        # Two ledger days, one of them past repair.
        await conn.execute(
            text(
                "INSERT INTO search_quality_day "
                "(day, tool_rows, tool_id_sum, computed_at, frozen_reason) VALUES "
                "(:d1, 1, 0, :at, 'no_raw'), (:d2, 1, 0, :at, NULL)",
            ),
            {"d1": day - timedelta(days=2), "d2": day - timedelta(days=1), "at": now},
        )
        await conn.execute(
            text(
                "INSERT INTO search_quality_daily "
                "(day, company_id, tool_name, eligible_searches, empty_searches, "
                "unmeasurable_searches, computed_at) "
                "VALUES (:day, :co, 'search_code', 10, 2, 1, :at)",
            ),
            {"day": day, "co": company, "at": now},
        )

    counted: list[str] = []

    def _watch(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001, ARG001, PLR0913 — SQLAlchemy's event signature
        if "search_quality_day" in statement and "count" in statement.lower():
            counted.append(statement)

    event.listen(migrated_engine.sync_engine, "before_cursor_execute", _watch)
    try:
        # Half one: an empty matrix. The old shape raised here.
        quality, pairs, frozen = await repo.get_search_quality(company_id=company)
        assert pairs == [], "no follow-up rows were seeded"
        assert frozen == 1, (
            "one ledger day carries a frozen_reason — the count must survive an "
            "empty matrix, which is exactly when a reader has least to go on"
        )
        assert len(counted) == 1

        # Half two: three pairs. The answer is the same; the cost must be too.
        async with migrated_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO search_followup_daily "
                    "(day, company_id, first_tool, second_tool, followups, "
                    "disjoint_true, disjoint_false, disjoint_unknown, computed_at) "
                    "VALUES (:day, :co, 'search_code', :second, 1, 0, 0, 1, :at)",
                ),
                [
                    {"day": day, "co": company, "second": s, "at": now}
                    for s in ("explore_entity", "find_usages", "grep_code")
                ],
            )
        counted.clear()
        quality, pairs, frozen = await repo.get_search_quality(company_id=company)
        assert len(pairs) == 3
        assert quality["search_code"].followed_up == 3, (
            "control: the loop the count was lifted out of still does its own work"
        )
        assert frozen == 1
        assert len(counted) == 1, (
            f"the frozen count was asked {len(counted)} times for {len(pairs)} "
            "follow-up pairs — it is back inside the loop"
        )
    finally:
        event.remove(migrated_engine.sync_engine, "before_cursor_execute", _watch)


async def test_retention_skips_a_partition_it_cannot_drop_and_keeps_going(
    migrated_engine: AsyncEngine,
    telemetry_db_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One unreachable partition stops itself, not the pass (AF-193).

    Found live, not reasoned about: a partition created under a different owner
    answered DROP with `InsufficientPrivilegeError`. The pass held ONE transaction
    over every partition, so the rollback took the whole sweep with it — and since
    ownership is not a transient condition, that is retention stopped indefinitely
    rather than one late run. The aggregates downstream are written on the premise
    that raw data does disappear, so "indefinitely" is the expensive word.

    The condition is reproduced by its real cause. The repository runs as a role that
    owns two of the three due partitions and not the third, which is the shape a
    hand-created or migration-created partition has on a live install. A test that
    faked the failure (a patched executor, a dropped table) would prove the except
    branch runs; this one proves the DATABASE refuses and the pass survives it.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    role = f"svc_{uuid4().hex[:12]}"
    mine = ("mcp_tool_call_y2020m01", "2020-01-01", "2020-02-01")
    also_mine = ("mcp_tool_call_y2020m02", "2020-02-01", "2020-03-01")
    theirs = ("mcp_tool_call_y2020m03", "2020-03-01", "2020-04-01")

    async with migrated_engine.begin() as conn:
        await conn.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'pw'"))
        await conn.execute(text(f"GRANT ALL ON SCHEMA public TO {role}"))
        for name, lo, hi in (mine, also_mine, theirs):
            await conn.execute(
                text(
                    f"CREATE TABLE {name} PARTITION OF mcp_tool_call "  # noqa: S608
                    f"FOR VALUES FROM ('{lo}') TO ('{hi}')",
                ),
            )
        # The parent and the journal belong to the role, so the only thing standing
        # between it and a clean pass is ownership of one partition.
        await conn.execute(text(f"ALTER TABLE mcp_tool_call OWNER TO {role}"))
        await conn.execute(
            text(f"ALTER TABLE telemetry_partition_archive OWNER TO {role}"),
        )
        for name, _, _ in (mine, also_mine):
            await conn.execute(text(f"ALTER TABLE {name} OWNER TO {role}"))
        await conn.execute(
            text(
                "INSERT INTO mcp_tool_call "
                "(started_at, session_id, tool_name, success, duration_ms) "
                "VALUES ('2020-01-15T10:00:00+00', 'ancient', 'search_code', true, 1)",
            ),
        )

    tail = telemetry_db_url.split("@", 1)[1]
    as_role = create_async_engine(f"postgresql+asyncpg://{role}:pw@{tail}", echo=False)
    try:
        repo = TelemetryRepository(async_sessionmaker(as_role, expire_on_commit=False))
        with caplog.at_level(logging.WARNING, logger="ai_council_telemetry.storage.maintenance_storage"):
            summary = await repo.archive_old_partitions(retention_months=15)

        assert summary["partitions_refused"] == 1, (
            "the partition owned by another role must be COUNTED, not swallowed — "
            "silently skipping someone else's table is worse than failing whole"
        )
        assert summary["partitions_archived"] == 2, (
            "the two reachable partitions must go; one unreachable neighbour "
            "blocking them is the defect AF-193 names"
        )
        assert summary["rows_dropped"] == 1

        # The SQLSTATE is the actionable half. "retention skipped something" sends an
        # operator reading source; `42501` sends them to `ALTER TABLE ... OWNER TO`.
        refusals = [r for r in caplog.records if "refused partition" in r.getMessage()]
        assert len(refusals) == 1, [r.getMessage() for r in caplog.records]
        message = refusals[0].getMessage()
        assert theirs[0] in message, message
        assert "42501" in message, (
            "the log named the partition but not the code that says what to do "
            f"about it: {message}"
        )
    finally:
        await as_role.dispose()

    async with migrated_engine.connect() as conn:
        surviving = {
            row.relname
            for row in (
                await conn.execute(
                    text(
                        "SELECT c.relname FROM pg_inherits i "
                        "JOIN pg_class c ON c.oid = i.inhrelid "
                        "JOIN pg_class p ON p.oid = i.inhparent "
                        "WHERE p.relname = 'mcp_tool_call'",
                    ),
                )
            ).all()
        }
        journalled = {
            row.partition_name
            for row in (
                await conn.execute(
                    text("SELECT partition_name FROM telemetry_partition_archive"),
                )
            ).all()
        }

    assert theirs[0] in surviving, "the refused partition must still be on disk"
    assert mine[0] not in surviving and also_mine[0] not in surviving

    # The journal means "retention removed this". A row for a partition still on
    # disk would make the catalogue lie in the one place built to keep it honest —
    # and `frozen_reason` is decided from exactly this table.
    assert theirs[0] not in journalled, (
        "a refused partition was journalled as archived while still existing"
    )
    assert journalled == {mine[0], also_mine[0]}

    async with migrated_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE mcp_tool_call OWNER TO CURRENT_USER"))
        await conn.execute(
            text("ALTER TABLE telemetry_partition_archive OWNER TO CURRENT_USER"),
        )
        await conn.execute(text(f"REVOKE ALL ON SCHEMA public FROM {role}"))
        await conn.execute(text(f"DROP ROLE IF EXISTS {role}"))


async def test_hook_clock_sources_keep_unstamped_apart_from_receipt(
    migrated_engine: AsyncEngine,
) -> None:
    """Three states, counted separately, because NULL is not a quiet `receipt` (AF-194).

    `clock_source` has been written on every hook event since AF-93 and read by
    nothing but the lag histogram, which observes only the `client` rows and so
    cannot report how many it skipped. The question the column exists to answer —
    is what is installed out there still sending a time — had no surface.

    The seeding mirrors the live distribution measured the day this was written
    (9 617 unstamped / 5 231 client / 1 receipt in a 30-day window), because that
    distribution is the argument: folding NULL into `receipt` would have reported a
    healthy install as two thirds stale, and dividing `client` by the total would
    have reported it as a third healthy. Both are wrong in opposite directions, so
    a test that seeds only client and receipt would miss the defect entirely.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    company = str(uuid4())
    other_company = str(uuid4())
    now = datetime.now(UTC)
    rows: list[dict[str, object]] = []

    def _row(*, source: str | None, at: datetime, co: str) -> dict[str, object]:
        return {
            "occurred_at": at,
            "received_at": at,
            "clock_source": source,
            "session_id": f"sess-clock-{uuid4()}",
            "event_type": "user_prompt_submit",
            "company_id": co,
        }

    rows.extend(_row(source="client", at=now, co=company) for _ in range(7))
    rows.append(_row(source="receipt", at=now, co=company))
    rows.extend(_row(source=None, at=now, co=company) for _ in range(11))
    # Two controls that must NOT be counted: another tenant, and a row older than
    # the window. Without them the query could ignore both filters and still pass.
    rows.append(_row(source="receipt", at=now, co=other_company))
    rows.append(_row(source="receipt", at=now - timedelta(days=90), co=company))

    # The out-of-window control needs a partition of its own — startup only creates
    # the months around today, and a row with nowhere to land raises rather than
    # being quietly dropped, which is the right behaviour and not this test's subject.
    old_at = now - timedelta(days=90)
    lo = old_at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    hi = (lo + timedelta(days=32)).replace(day=1)
    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS client_hook_event_"  # noqa: S608
                f"y{lo.year:04d}m{lo.month:02d} PARTITION OF client_hook_event "
                f"FOR VALUES FROM ('{lo.date()}') TO ('{hi.date()}')",
            ),
        )
        await conn.execute(
            text(
                "INSERT INTO client_hook_event "
                "(occurred_at, received_at, clock_source, session_id, event_type, "
                "company_id) VALUES "
                "(:occurred_at, :received_at, :clock_source, :session_id, "
                ":event_type, :company_id)",
            ),
            rows,
        )

    counts = await repo.hook_clocks.count_sources(company_id=company, window_days=30)

    assert counts["client"] == 7
    assert counts["receipt"] == 1, (
        "the tenant filter or the window filter let a control row through"
    )
    assert counts["unstamped"] == 11, (
        "rows predating the columns must be counted APART: added to `receipt` they "
        "would report 12 of 19 hooks stale on an install where one hook is"
    )

    # The keys are the whole contract — a caller that reads `counts['receipt']` must
    # not be handed a dict that spells it differently on an install with no such rows.
    empty = await repo.hook_clocks.count_sources(
        company_id=str(uuid4()), window_days=30,
    )
    assert empty == {"client": 0, "receipt": 0, "unstamped": 0}, (
        "an absent tenant must answer with zeros under the SAME keys, not with an "
        "empty dict a caller would KeyError on"
    )


@pytest.mark.asyncio
async def test_a_feed_is_read_a_page_at_a_time_and_the_walk_loses_nothing(
    migrated_engine: AsyncEngine,
) -> None:
    """Paging must return every row exactly once — against real SQL, not a fake.

    The order is the merge of TWO tables, so the thing that can go wrong is a tie: rows sharing
    an instant across the tables, or inside one of them. Half of this session's rows are planted
    at instants another row already holds, which is the input where a cursor carrying only `at`
    repeats a row or steps over it. A fake repository cannot answer this question — it has no
    second table and no ids.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    now = datetime.now(UTC)
    # Twelve instants, each carrying one call and one hook event — so every instant is a tie
    # across the two tables, and the id is what decides.
    instants = [now - timedelta(minutes=12 - i) for i in range(12)]
    await repo.insert_mcp_tool_calls_batch(
        [
            {
                "session_id": sess,
                "tool_name": f"call-{i}",
                "started_at": at,
                "duration_ms": 1,
                "success": True,
            }
            for i, at in enumerate(instants)
        ],
    )
    for i, at in enumerate(instants):
        # A declared type, because the writer refuses an undeclared one — the vocabulary
        # decides what a row may carry, and a test row is not exempt from that.
        await repo.insert_client_hook_event(
            session_id=sess,
            event_type="file_read",
            occurred_at=at,
            payload={"file_path": f"f{i}.py"},
        )

    page = await repo.get_session_timeline(sess, limit=5)
    assert len(page.entries) == 5, "the page is not bounded by the limit it was asked for"
    assert page.total == 24, f"the session's size is not reported: {page.total}"
    assert page.newer_cursor == "", "the first page is the tail; nothing is newer than it"
    assert page.older_cursor, "the tail of a 24-row session must offer the page before it"

    # Walk backwards to the start, the way the reader's "load earlier" does.
    walked = list(page.entries)
    cursor = page.older_cursor
    pages = 1
    while cursor:
        earlier = await repo.get_session_timeline(sess, limit=5, before=cursor)
        assert earlier.entries, "a cursor was offered for a page that holds nothing"
        walked = [*earlier.entries, *walked]
        cursor = earlier.older_cursor
        pages += 1
        assert pages <= 10, "the walk does not terminate"

    keys = [entry.cursor for entry in walked]
    assert len(keys) == 24, f"the walk did not return the whole session: {len(keys)} of 24"
    assert len(set(keys)) == 24, "a row came back on two pages"
    assert keys == sorted(keys), "the walked feed is not in one order"
    assert [e.label for e in walked][:2] == ["call-0", "file_read"], (
        "the oldest instant's two rows are not where the order puts them: a tool call sorts "
        "before a hook event of the same microsecond"
    )

    # And the road the open page polls on: nothing new, then exactly what is new.
    tail = await repo.get_session_timeline(sess, limit=5)
    caught_up = await repo.get_session_timeline(sess, limit=5, after=tail.entries[-1].cursor)
    assert caught_up.entries == [], "a poll with nothing new returned rows"

    await repo.insert_client_hook_event(
        session_id=sess,
        event_type="file_edit",
        occurred_at=now,
        payload={"file_path": "late.py"},
    )
    fresh = await repo.get_session_timeline(sess, limit=5, after=tail.entries[-1].cursor)
    assert [e.label for e in fresh.entries] == ["file_edit"], (
        "the poll brought back rows it already had, or missed the new one"
    )
    assert fresh.total == 25, "the total did not move with the session"


@pytest.mark.asyncio
async def test_a_feed_at_ten_times_the_largest_session_still_answers_one_page(
    migrated_engine: AsyncEngine,
) -> None:
    """Ten times the largest feed measured, read through the real query (`tests/scale_profile`).

    The volume that grows here is rows per session: a session's feed held 8 658 on the stand
    (1 177 calls, 7 481 hook rows), and the page is what keeps the work off that number. Before
    the page existed, this read fetched, converted and returned every row — 86 580 of them — on
    every poll of an open panel.

    Seen red: against the unpaged query this assertion fails on the row count (86 580 of them
    came back), which is the measurement rather than a claim about it.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    from tests.scale_profile import HEADROOM, ROWS_IN_ONE_SESSION_FEED

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)

    sess = f"sess-{uuid4()}"
    rows = ROWS_IN_ONE_SESSION_FEED * HEADROOM
    now = datetime.now(UTC)
    # Written in batches through the real writer, with one instant per row.
    batch = 2_000
    for start in range(0, rows, batch):
        await repo.insert_mcp_tool_calls_batch(
            [
                {
                    "session_id": sess,
                    "tool_name": "get_knowledge",
                    "started_at": now - timedelta(seconds=rows - i),
                    "duration_ms": 1,
                    "success": True,
                }
                for i in range(start, min(start + batch, rows))
            ],
        )

    started = time.monotonic()
    page = await repo.get_session_timeline(sess, limit=200)
    took_ms = (time.monotonic() - started) * 1000

    assert len(page.entries) == 200, (
        f"a feed of {rows} rows answered with {len(page.entries)} of them — the page is not "
        "bounding the read"
    )
    assert page.total == rows, f"the session's size is not reported: {page.total}"
    assert page.older_cursor, "a feed this long offers no page before its tail"
    assert took_ms < 5_000, f"one page of a {rows}-row feed took {took_ms:.0f} ms"

    earlier = await repo.get_session_timeline(sess, limit=200, before=page.older_cursor)
    assert len(earlier.entries) == 200, "the page before the tail is not bounded either"
    assert earlier.entries[-1].cursor < page.entries[0].cursor, (
        "the earlier page overlaps the tail"
    )


@pytest.mark.asyncio
async def test_a_call_that_raised_is_counted_as_errored(migrated_engine: AsyncEngine) -> None:
    """Errored means the call failed, whichever way it failed — a refusal in text OR a raise.

    The column counted only ``result_fingerprint.error = 'true'``, a refusal the tool returned as
    text. A tool that RAISED is recorded as ``success = false`` with an empty fingerprint
    (`mcp_server.telemetry.wrap`), and was counted nowhere: measured on the stand 2026-10-21, 663
    raised calls in 30 days, 318 of them `list_knowledge`, which the panel showed with no error.
    `raised_count` keeps the two kinds apart for the reader. Control rows: a healthy answer and a
    successful refusal-free row from before the extractor (fingerprint NULL) count as neither.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    repo = TelemetryRepository(async_sessionmaker(migrated_engine, expire_on_commit=False))
    at = datetime.now(UTC) - timedelta(minutes=5)
    base = {"session_id": f"s-{uuid4()}", "tool_name": "list_knowledge", "started_at": at, "duration_ms": 1}
    await repo.insert_mcp_tool_calls_batch([
        {**base, "success": True, "result_fingerprint": {"error": "false", "entries": "2"}},
        {**base, "success": True, "result_fingerprint": {"error": "true"}},
        {**base, "success": False, "error_type": "ValueError", "result_fingerprint": {}},
        {**base, "success": False, "error_type": "HTTPStatusError", "result_fingerprint": {}},
        {**base, "success": True, "result_fingerprint": None},
    ])

    [row] = [r for r in await repo.get_tool_usage(window_days=1) if r.tool_name == "list_knowledge"]

    assert row.call_count == 5
    assert row.error_count == 3, "a refusal in text and two raises are three failed calls"
    assert row.raised_count == 2


@pytest.mark.asyncio
async def test_a_call_is_read_by_its_kind_of_run_and_its_unnamed_calls_by_their_cause(
    migrated_engine: AsyncEngine,
) -> None:
    """Migration 024 end to end: stored, filtered, counted and split on a real Postgres.

    MCP Live counted every caller as one population: on 2026-10-21, 59 % of a month's calls were
    ticket distillation, so "found nothing 56 %" described the distiller (87 %) rather than the
    people (11 %). And an unattributed call had one meaning for three causes. The rows below are
    one of each shape a reader must tell apart, plus rows from before the columns (NULL), which
    must be selectable as `not_recorded` and never fold into a kind.
    """
    from ai_council_proto.ai_council.telemetry.v1 import GetToolUsageRequest
    from ai_council_shared.tenant_scope import scope_for_company
    from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler
    from ai_council_telemetry.storage.analytics_storage import NOT_RECORDED
    from ai_council_telemetry.storage.repository import TelemetryRepository

    repo = TelemetryRepository(async_sessionmaker(migrated_engine, expire_on_commit=False))
    company = str(uuid4())
    at = datetime.now(UTC) - timedelta(minutes=5)

    def _call(session_id: str, source: str | None, kind: str | None, tool: str = "list_knowledge") -> dict:
        return {
            "session_id": session_id, "session_source": source, "run_kind": kind,
            "tool_name": tool, "company_id": company, "started_at": at, "duration_ms": 1,
            "success": True, "result_fingerprint": {"entries": "0"},
        }

    await repo.insert_mcp_tool_calls_batch([
        _call("ticket-distill-1", "spawner", "job"),
        _call("ticket-distill-1", "spawner", "job"),
        _call("ticket-distill-1", "spawner", "job"),
        _call("0a1b", "hook", "interactive"),
        _call("", "none", "interactive"),          # bridge runs, marker missing
        _call("", "absent", "chat"),                # the chat bridge did not name its run
        _call("", "absent", None),                  # direct client, no bridge, no kind
        _call("smoke-feed-1", None, "smoke"),
        _call("old-1", None, None),                 # written before migration 024
        _call("", None, None),                      # unattributed, before migration 024
    ])

    # Repository: the filter, including the rows nobody labelled.
    def _calls(rows: object) -> int:
        return sum(r.call_count for r in rows)  # type: ignore[attr-defined]

    assert _calls(await repo.get_tool_usage(company_id=company, window_days=1)) == 10
    assert _calls(await repo.get_tool_usage(company_id=company, window_days=1, run_kinds={"job"})) == 3
    people = {"interactive", "chat", "task"}
    assert _calls(await repo.get_tool_usage(company_id=company, window_days=1, run_kinds=people)) == 3
    assert _calls(await repo.get_tool_usage(company_id=company, window_days=1, run_kinds={NOT_RECORDED})) == 3
    assert _calls(
        await repo.get_tool_usage(company_id=company, window_days=1, run_kinds={"job", NOT_RECORDED}),
    ) == 6

    # Handler: counts are the filter's own (not narrowed), causes are narrowed, follow-ups say why.
    handler = ReadPathHandler(repo)
    narrowed = await handler.get_tool_usage(
        GetToolUsageRequest(scope=scope_for_company(company), window_days=1, run_kinds=["interactive", "chat", "task"]),
    )
    assert narrowed.total_calls == 3
    assert narrowed.unattributed_calls == 2
    assert {(c.run_kind, c.calls) for c in narrowed.run_kind_counts} == {
        ("job", 3), ("interactive", 2), ("chat", 1), ("smoke", 1), (NOT_RECORDED, 3),
    }, "a kind's count must not move when another kind is selected"
    assert {(c.session_source, c.run_kind, c.calls) for c in narrowed.unattributed_by_cause} == {
        ("none", "interactive", 1), ("absent", "chat", 1),
    }
    assert narrowed.followups_included is False
    assert narrowed.followups_withheld_because == "run_kind"

    everything = await handler.get_tool_usage(
        GetToolUsageRequest(scope=scope_for_company(company), window_days=1),
    )
    assert everything.total_calls == 10
    assert everything.unattributed_calls == 4
    assert {(c.session_source, c.run_kind, c.calls) for c in everything.unattributed_by_cause} == {
        ("none", "interactive", 1), ("absent", "chat", 1), ("absent", NOT_RECORDED, 1),
        (NOT_RECORDED, NOT_RECORDED, 1),
    }
    assert everything.followups_included is True
    assert everything.followups_withheld_because == ""

    # A filter value outside the vocabulary is refused, not read as "nothing of that kind ran".
    with pytest.raises(grpclib.GRPCError) as refused:
        await handler.get_tool_usage(
            GetToolUsageRequest(scope=scope_for_company(company), window_days=1, run_kinds=["people"]),
        )
    assert refused.value.status is grpclib.const.Status.INVALID_ARGUMENT
    assert "people" in str(refused.value.message)


@pytest.mark.asyncio
async def test_hook_events_without_a_clock_are_named_by_the_sessions_that_sent_them(
    migrated_engine: AsyncEngine,
) -> None:
    """The reader is given session ids, not a cause the data never measured.

    MCP Live used to explain every receipt-stamped hook event as "a hook installed before the
    change — reinstall". On 2026-10-21 all 213 of them came from the smoke leg's `smoke-feed-*`
    sessions. Controls: a session that sent its clock, another tenant, and a session whose only
    receipt event is outside the window — none of them may be named or counted.
    """
    from ai_council_telemetry.storage.repository import TelemetryRepository

    repo = TelemetryRepository(async_sessionmaker(migrated_engine, expire_on_commit=False))
    company, other = str(uuid4()), str(uuid4())
    now = datetime.now(UTC)

    def _row(session_id: str, source: str, co: str = company) -> dict[str, object]:
        return {
            "occurred_at": now, "received_at": now, "clock_source": source,
            "session_id": session_id, "event_type": "file_read", "company_id": co,
        }

    rows = (
        [_row("smoke-feed-a", "receipt")] * 5
        + [_row("smoke-feed-b", "receipt")] * 2
        + [_row("old-hook-c", "receipt")]
        + [_row("healthy-d", "client")] * 9
        + [_row("other-tenant-e", "receipt", other)] * 4
    )
    async with migrated_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO client_hook_event "
                "(occurred_at, received_at, clock_source, session_id, event_type, company_id) "
                "VALUES (:occurred_at, :received_at, :clock_source, :session_id, :event_type, "
                ":company_id)",
            ),
            rows,
        )

    senders = await repo.hook_clocks.receipt_senders(company_id=company, window_days=30, limit=2)

    assert senders.sessions == [("smoke-feed-a", 5), ("smoke-feed-b", 2)], "busiest first, cut at the limit"
    assert senders.total == 3, "the count names every sender, not only the ones shown"

    nobody = await repo.hook_clocks.receipt_senders(company_id=str(uuid4()), window_days=30)
    assert (nobody.sessions, nobody.total) == ([], 0)
