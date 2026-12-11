"""End-to-end GDPR deletion test through the full gRPC servicer layer.

Phase 0.G acceptance criteria (roadmap §0.G):
  - Create test user with synthetic events in ALL 4 tables
  - Call DeleteUserTelemetry through gRPC servicer
  - Verify all 4 tables cleaned in one transaction
  - Verify the audit record lands in `data_deletion_audit` (AF-114)
  - Verify other users' data is completely untouched

This test exercises the full path:
  gRPC servicer → handler → repository → PostgreSQL

Unlike the repository-level test in test_telemetry_service.py, this
test goes through the GdprHandler's validation, UUID normalisation,
and audit logging.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from testcontainers.community.postgres import PostgresContainer

if TYPE_CHECKING:
    from ai_council_telemetry.storage.repository import TelemetryRepository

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


async def _seed_user_data(
    repo: TelemetryRepository,
    user_id: str,
    session_count: int = 2,
    tool_calls_per_session: int = 5,
    hook_events_per_session: int = 3,
) -> dict[str, int]:
    """Seed a user with data across all 4 tables. Returns expected counts."""
    now = datetime.now(UTC)
    total_tool_calls = 0
    total_hook_events = 0
    total_sessions = 0
    total_outcomes = 0

    for s in range(session_count):
        sess_id = f"gdpr-e2e-{user_id[:8]}-{s}"
        t_start = now - timedelta(hours=session_count - s)

        # 1. Session boundary START + END
        await repo.upsert_session_boundary(
            session_id=sess_id,
            kind="START",
            at=t_start,
            user_id=user_id,
            project_id=str(uuid4()),
            client_name="claude-code",
            git_head=f"abc{s}",
            git_status=[f"M file_{s}.py"],
        )
        await repo.upsert_session_boundary(
            session_id=sess_id,
            kind="END",
            at=t_start + timedelta(minutes=30),
            git_head=f"def{s}",
        )
        total_sessions += 1

        # 2. Tool call events
        tool_rows = [
            {
                "session_id": sess_id,
                "user_id": user_id,
                "tool_name": f"tool_{i}",
                "client_name": "claude-code",
                "client_version": "1.0",
                "started_at": t_start + timedelta(seconds=i),
                "duration_ms": 10 + i,
                "success": True,
                "args_fingerprint": {"entity_type": "Class", "query_length": str(50 + i)},
            }
            for i in range(tool_calls_per_session)
        ]
        await repo.insert_mcp_tool_calls_batch(tool_rows)
        total_tool_calls += tool_calls_per_session

        # 3. Hook events
        for h in range(hook_events_per_session):
            await repo.insert_client_hook_event(
                session_id=sess_id,
                event_type="file_read" if h % 2 == 0 else "file_edit",
                occurred_at=t_start + timedelta(seconds=h),
                user_id=user_id,
                payload={"file_path": f"src/module_{h}.py"},
            )
        total_hook_events += hook_events_per_session

        # 4. Session outcome
        await repo.upsert_session_outcome(
            {
                "session_id": sess_id,
                "smells_before": 5,
                "smells_after": 7,
                "conventions_violated_must": 1,
                "conventions_violated_should": 2,
                "total_mcp_calls": tool_calls_per_session,
                "measured_at": t_start + timedelta(minutes=31),
            },
        )
        total_outcomes += 1

    return {
        "sessions": total_sessions,
        "tool_calls": total_tool_calls,
        "hook_events": total_hook_events,
        "outcomes": total_outcomes,
    }


async def _count_user_records(
    engine: AsyncEngine,
    user_id: str,
) -> dict[str, int]:
    """Count records across all 4 tables for a given user_id."""
    async with engine.connect() as conn:
        tool_calls = (
            await conn.execute(
                text("SELECT COUNT(*) FROM mcp_tool_call WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar_one()

        sessions = (
            await conn.execute(
                text("SELECT COUNT(*) FROM agent_session WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar_one()

        # session_outcome doesn't have user_id directly — count via session join
        outcomes = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM session_outcome so "
                    "JOIN agent_session s ON so.session_id = s.session_id "
                    "WHERE s.user_id = :uid"
                ),
                {"uid": user_id},
            )
        ).scalar_one()

        # No `event_type` exclusion any more: the audit record moved out of this
        # table entirely (AF-114), so nothing here has to be told to ignore it.
        hook_events = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event WHERE user_id = :uid"
                ),
                {"uid": user_id},
            )
        ).scalar_one()

    return {
        "tool_calls": tool_calls,
        "sessions": sessions,
        "outcomes": outcomes,
        "hook_events": hook_events,
    }


@pytest.mark.asyncio
async def test_gdpr_e2e_full_cascade_through_servicer(
    migrated_engine: AsyncEngine,
) -> None:
    """Full GDPR e2e: seed user → delete via servicer → verify clean."""
    from ai_council_proto.ai_council.telemetry.v1 import (
        DeleteUserTelemetryRequest,
    )
    from ai_council_telemetry.servicer import TelemetryServicer
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)
    servicer = TelemetryServicer(repository=repo)

    # --- Setup: two users ---
    target_user = str(uuid4())
    bystander_user = str(uuid4())

    target_counts = await _seed_user_data(
        repo,
        target_user,
        session_count=3,
        tool_calls_per_session=10,
        hook_events_per_session=5,
    )
    bystander_counts = await _seed_user_data(
        repo,
        bystander_user,
        session_count=2,
        tool_calls_per_session=5,
        hook_events_per_session=3,
    )

    # Verify data is seeded
    target_before = await _count_user_records(migrated_engine, target_user)
    bystander_before = await _count_user_records(migrated_engine, bystander_user)

    assert target_before["tool_calls"] == target_counts["tool_calls"]  # 30
    assert target_before["sessions"] == target_counts["sessions"]  # 3
    assert target_before["hook_events"] == target_counts["hook_events"]  # 15
    assert bystander_before["tool_calls"] == bystander_counts["tool_calls"]

    # --- Act: delete target user through gRPC servicer ---
    response = await servicer.delete_user_telemetry(
        DeleteUserTelemetryRequest(
            user_id=target_user,
            requested_by_user_id=target_user,
        ),
    )

    # --- Assert: response has correct counts ---
    assert response.deleted_tool_calls == target_counts["tool_calls"]
    assert response.deleted_sessions == target_counts["sessions"]
    assert response.deleted_outcomes == target_counts["outcomes"]
    # hook_events count includes the audit entry itself
    assert response.deleted_hook_events == target_counts["hook_events"]

    # --- Assert: target user has zero records ---
    target_after = await _count_user_records(migrated_engine, target_user)
    assert target_after["tool_calls"] == 0
    assert target_after["sessions"] == 0
    assert target_after["outcomes"] == 0
    assert target_after["hook_events"] == 0

    # --- Assert: bystander user is completely untouched ---
    bystander_after = await _count_user_records(migrated_engine, bystander_user)
    assert bystander_after == bystander_before

    # --- Assert: the audit record exists, in its own table (AF-114) ---
    async with migrated_engine.connect() as conn:
        audit = (
            await conn.execute(
                text(
                    "SELECT target_user_id, requested_by_user_id, "
                    "deleted_tool_calls, deleted_sessions "
                    "FROM data_deletion_audit WHERE target_user_id = :uid"
                ),
                {"uid": target_user},
            )
        ).fetchall()
        # The control: the cascade must not ALSO keep writing the old shape. A
        # fabricated `gdpr-delete-<uuid>` session joined every session-scoped read
        # and carried the deleted user's UUID in a text key — minted by the very
        # cascade that was purging it.
        phantom_sessions = (
            await conn.execute(
                text(
                    "SELECT COUNT(*) FROM client_hook_event "
                    "WHERE session_id LIKE 'gdpr-delete-%'"
                ),
            )
        ).scalar_one()

    assert len(audit) == 1, "one erasure must leave exactly one audit record"
    row = audit[0]
    # `str(...)`: read through the raw driver the column comes back as a UUID
    # object, and that is the point of the column — the identifier is typed data now,
    # not a substring of a fabricated session name.
    assert str(row.requested_by_user_id) == target_user
    assert row.deleted_tool_calls == target_counts["tool_calls"]
    assert row.deleted_sessions == target_counts["sessions"]
    assert phantom_sessions == 0


@pytest.mark.asyncio
async def test_gdpr_e2e_delete_nonexistent_user(
    migrated_engine: AsyncEngine,
) -> None:
    """Deleting a user with no data should succeed with zero counts."""
    from ai_council_proto.ai_council.telemetry.v1 import (
        DeleteUserTelemetryRequest,
    )
    from ai_council_telemetry.servicer import TelemetryServicer
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)
    servicer = TelemetryServicer(repository=repo)

    phantom_user = str(uuid4())
    response = await servicer.delete_user_telemetry(
        DeleteUserTelemetryRequest(
            user_id=phantom_user,
            requested_by_user_id=phantom_user,
        ),
    )

    assert response.deleted_tool_calls == 0
    assert response.deleted_sessions == 0
    assert response.deleted_outcomes == 0
    assert response.deleted_hook_events == 0


@pytest.mark.asyncio
async def test_gdpr_e2e_invalid_user_id_rejected(
    migrated_engine: AsyncEngine,
) -> None:
    """Empty user_id should be rejected with INVALID_ARGUMENT."""
    import grpclib
    from ai_council_proto.ai_council.telemetry.v1 import (
        DeleteUserTelemetryRequest,
    )
    from ai_council_telemetry.servicer import TelemetryServicer
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)
    servicer = TelemetryServicer(repository=repo)

    with pytest.raises(grpclib.GRPCError) as exc_info:
        await servicer.delete_user_telemetry(
            DeleteUserTelemetryRequest(
                user_id="",
                requested_by_user_id="some-admin",
            ),
        )
    assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_gdpr_e2e_double_delete_is_idempotent(
    migrated_engine: AsyncEngine,
) -> None:
    """Deleting the same user twice should work (second time = zero counts)."""
    from ai_council_proto.ai_council.telemetry.v1 import (
        DeleteUserTelemetryRequest,
    )
    from ai_council_telemetry.servicer import TelemetryServicer
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(migrated_engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)
    servicer = TelemetryServicer(repository=repo)

    user_id = str(uuid4())
    await _seed_user_data(repo, user_id, session_count=1)

    # First delete — should remove data
    resp1 = await servicer.delete_user_telemetry(
        DeleteUserTelemetryRequest(
            user_id=user_id,
            requested_by_user_id=user_id,
        ),
    )
    assert resp1.deleted_sessions == 1

    # Second delete — should be a no-op
    resp2 = await servicer.delete_user_telemetry(
        DeleteUserTelemetryRequest(
            user_id=user_id,
            requested_by_user_id=user_id,
        ),
    )
    assert resp2.deleted_sessions == 0
    assert resp2.deleted_tool_calls == 0
    assert resp2.deleted_outcomes == 0
    assert resp2.deleted_hook_events == 0
