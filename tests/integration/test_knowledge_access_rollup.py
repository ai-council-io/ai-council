"""The access aggregate, exercised against a real PostgreSQL (AF-15 / AF-16).

Everything here runs the SQL. The unit suite next door pins the pure rules; these
tests exist because the two defects the audit found live in the seam between the
rules and the database, where no fake can reach them:

- **AF-15**: nothing executed `rollup_knowledge_access` at all. Its idempotency test
  re-filtered the batch inside the test body, so it proved a line of the test rather
  than a property of the repository.
- **AF-16**: the cursor advanced on `id` while eligibility was decided on
  `started_at`. Two axes, and a row can fall between them permanently.

Every case below carries a control that must come out DIFFERENT, because a probe
with no case obliged to disagree proves nothing.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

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


def _upgrade(url: str) -> None:
    from alembic import command

    command.upgrade(_alembic_config(url), "head")


def _downgrade(url: str) -> None:
    from alembic import command

    command.downgrade(_alembic_config(url), "base")


@pytest.fixture()
def telemetry_db_url(postgres_container: PostgresContainer) -> str:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    return (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )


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
    await asyncio.to_thread(_upgrade, telemetry_db_url)
    engine = create_async_engine(telemetry_db_url, echo=False)
    try:
        yield engine
    finally:
        await engine.dispose()
        await asyncio.to_thread(_downgrade, telemetry_db_url)


#: Project ids in the shape the product writes: `safe_identifier` keeps a 36-character id and refuses any
#: other, and since KR-50 the read lists only what the address grammar calls knowledge — an address with
#: a shorter id (the `p1::` these fixtures used to carry) is not one.
_P0 = "00000000-0000-4000-8000-000000000000"
_P1 = "11111111-1111-4111-8111-111111111111"
_P2 = "22222222-2222-4222-8222-222222222222"

FQN_A = f"{_P1}::knowledge/decision/habcdef0123456789"
FQN_B = f"{_P1}::knowledge/note/h9876543210fedcba"


def _repo(engine: AsyncEngine) -> Any:  # noqa: ANN401 — repository type is internal
    from ai_council_telemetry.storage.repository import TelemetryRepository

    return TelemetryRepository(async_sessionmaker(engine, expire_on_commit=False))


async def _insert_delivery(
    engine: AsyncEngine,
    *,
    event_id: int,
    started_at: datetime,
    fqns: list[str],
    company_id: str | None = None,
    tool_name: str = "get_knowledge",
) -> None:
    """One `mcp_tool_call` row that delivered `fqns`, with an id we choose.

    The id is explicit because both defects under test are about the RELATION
    between id order and time order; a serial the test cannot see would make the
    interesting orderings unexpressible.
    """
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO mcp_tool_call
                    (id, started_at, session_id, tool_name, success,
                     duration_ms, delivered_knowledge, company_id)
                VALUES
                    (:id, :started_at, :session_id, :tool_name, true,
                     1, CAST(:delivered AS jsonb), CAST(:company_id AS uuid))
                """,
            ),
            {
                "id": event_id,
                "started_at": started_at,
                "session_id": f"sess-{event_id}",
                "tool_name": tool_name,
                "delivered": _json_array(fqns),
                "company_id": company_id,
            },
        )


def _json_array(values: list[str]) -> str:
    import json

    return json.dumps(values)


async def _insert_hook_delivery(
    engine: AsyncEngine,
    *,
    event_id: int,
    occurred_at: datetime,
    fqns: list[str],
    company_id: str | None = None,
    session_id: str | None = None,
) -> None:
    """One `client_hook_event` delivery — the second source (AM-2.3.c).

    Its session defaults to one of its own, `hook-<id>`, that never reports: a client with no
    working reporter. Pass the session of a render report to model the client that answers.
    `""` is a delivery no session can be named for, which the fold never counts as silent.
    """
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO client_hook_event
                    (id, occurred_at, session_id, event_type, payload, company_id)
                VALUES
                    (:id, :occurred_at, :session_id, 'knowledge_delivered',
                     CAST(:payload AS jsonb), CAST(:company_id AS uuid))
                """,
            ),
            {
                "id": event_id,
                "occurred_at": occurred_at,
                "session_id": f"hook-{event_id}" if session_id is None else session_id,
                "payload": _json_object({"delivered": ",".join(fqns)}),
                "company_id": company_id,
            },
        )


def _json_object(value: dict[str, str]) -> str:
    import json

    return json.dumps(value)


async def _insert_render_report(
    engine: AsyncEngine,
    *,
    event_id: int,
    occurred_at: datetime,
    company_id: str | None = None,
    delivery_id: str = "",
    session_id: str | None = None,
    **tiers: list[str],
) -> None:
    """One `client_hook_event` render report — what the CLIENT says it showed.

    Written as a raw row rather than through the ingest path on purpose: what is
    under test is the READ, and building the payload by hand keeps the tier keys
    (`whole` / `quoted` / `named` / `not_shown`) visible in the test body, where a
    reader can check them against `RENDER_TIER_COLUMNS` without following a mapper.
    """
    payload = {tier: ",".join(fqns) for tier, fqns in tiers.items()}
    if delivery_id:
        payload["delivery_id"] = delivery_id
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO client_hook_event
                    (id, occurred_at, session_id, event_type, payload, company_id)
                VALUES
                    (:id, :occurred_at, :session_id, 'knowledge_rendered',
                     CAST(:payload AS jsonb), CAST(:company_id AS uuid))
                """,
            ),
            {
                "id": event_id,
                "occurred_at": occurred_at,
                "session_id": f"render-{event_id}" if session_id is None else session_id,
                "payload": _json_object(payload),
                "company_id": company_id,
            },
        )


async def _totals(
    engine: AsyncEngine, *, company_id: str | None = None,
) -> dict[str, int]:
    """The lifetime view, read the way the product reads it.

    Deliberately goes through `list_knowledge_access` rather than SELECTing the
    aggregate table: that is the surface the panel and curation use, and it is the
    thing that must stay true across the storage change.
    """
    repo = _repo(engine)
    report = await repo.list_knowledge_access(
        company_id=company_id, project_id="", limit=1000,
    )
    rows = report.rows
    return {row.fqn: row.access_count for row in rows}


async def _snapshot(engine: AsyncEngine) -> list[tuple]:
    """Every aggregate row, ordered — for "did this pass change anything at all"."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT day, company_id, fqn, tool_count, hook_count, last_at, "
                "carryover FROM knowledge_access_daily ORDER BY day, fqn, company_id",
            ),
        )
        return [tuple(r) for r in rows]


class TestTheCursorLosesARowBetweenTheTwoAxes:
    """AF-16, reproduced. This class must FAIL on the watermark implementation.

    `started_at` is stamped when a tool STARTS (`mcp_middleware.py`), the row is
    inserted when it ENDS plus up to two seconds of dispatcher batching. So id order
    and `started_at` order disagree by roughly `duration_ms`, and the eligibility
    filter (`started_at < now() - SETTLE_SECONDS`) can admit a HIGHER id while
    excluding a LOWER one. The cursor then advances past the excluded row, which is
    never read again.

    Measured on the live stand before this change: 175 such inversions among 31 218
    rows, 81 of them delivering knowledge, longest lag 39 s — and a tool call of
    62 851 ms, i.e. one already older than the 60 s window at the moment it lands.
    """

    @pytest.mark.asyncio
    async def test_a_row_inside_the_window_is_not_stepped_over(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        # The slow call: started long ago by its own clock, still inside the settle
        # window when the pass runs, and holding the LOWER id.
        await _insert_delivery(
            migrated_engine, event_id=900_001,
            started_at=now - timedelta(seconds=10), fqns=[FQN_A],
        )
        # The quick call behind it: higher id, already settled.
        await _insert_delivery(
            migrated_engine, event_id=900_002,
            started_at=now - timedelta(seconds=120), fqns=[FQN_B],
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        # Time passes: the first row is now well clear of any settle window. Under a
        # cursor it is also well below the watermark, which is the whole defect.
        async with migrated_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE mcp_tool_call SET started_at = :t WHERE id = 900001",
                ),
                {"t": now - timedelta(seconds=600)},
            )
        await repo.rollup_knowledge_access()

        assert await _totals(migrated_engine) == {FQN_A: 1, FQN_B: 1}, (
            "the row whose id was below the one the pass could see has been "
            "stepped over permanently — AF-16"
        )

    @pytest.mark.asyncio
    async def test_control_the_same_pair_in_agreeing_order_is_counted(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The control: no inversion, so both implementations must agree.

        Without it a failure above could just as well mean the fixture never
        delivered anything.
        """
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001,
            started_at=now - timedelta(seconds=600), fqns=[FQN_A],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_002,
            started_at=now - timedelta(seconds=120), fqns=[FQN_B],
        )

        await _repo(migrated_engine).rollup_knowledge_access()

        assert await _totals(migrated_engine) == {FQN_A: 1, FQN_B: 1}


class TestReRunningChangesNothing:
    """AF-15's first criterion, on the repository rather than on a test-local filter.

    The test this replaces re-filtered its own batch by the watermark inside the test
    body, so it demonstrated a line of the test and nothing about the code.
    """

    @pytest.mark.asyncio
    async def test_a_second_pass_leaves_the_aggregate_byte_identical(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A, FQN_B],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_A],
        )

        repo = _repo(migrated_engine)
        first = await repo.rollup_knowledge_access()
        before = await _snapshot(migrated_engine)

        second = await repo.rollup_knowledge_access()

        assert await _snapshot(migrated_engine) == before
        assert first["days_reconciled"] == 1
        assert second["days_reconciled"] == 0, (
            "an unchanged day was recomputed, so the pass never converges"
        )

    @pytest.mark.asyncio
    async def test_control_one_more_delivery_does_change_it(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Without this, the test above passes on a rollup that does nothing at all."""
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        before = await _snapshot(migrated_engine)

        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_A],
        )
        summary = await repo.rollup_knowledge_access()

        assert await _snapshot(migrated_engine) != before
        assert summary["days_reconciled"] == 1
        assert await _totals(migrated_engine) == {FQN_A: 2}


class TestALateCommitIsPickedUp:
    """AF-15's second criterion, and the race the settle window used to stand for.

    Three real connections, because no fake can produce it: a transaction takes its
    `nextval` early and commits late, so a row bearing a LOWER id appears after a
    higher one has already been read. Under the cursor that row was gone for good.
    """

    @pytest.mark.asyncio
    async def test_a_row_that_commits_after_the_pass_is_reconciled_next_time(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        slow = await migrated_engine.connect()
        try:
            await slow.begin()
            await slow.execute(
                text(
                    "INSERT INTO mcp_tool_call (id, started_at, session_id, tool_name,"
                    " success, duration_ms, delivered_knowledge) VALUES"
                    " (900001, :t, 'slow', 'get_knowledge', true, 1,"
                    " CAST(:d AS jsonb))",
                ),
                {"t": now, "d": _json_array([FQN_A])},
            )
            # Committed while the one above is still open, so it takes the HIGHER id
            # and lands first.
            await _insert_delivery(
                migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_B],
            )

            repo = _repo(migrated_engine)
            await repo.rollup_knowledge_access()
            assert await _totals(migrated_engine) == {FQN_B: 1}

            await slow.commit()
        finally:
            await slow.close()

        summary = await _repo(migrated_engine).rollup_knowledge_access()

        assert summary["days_reconciled"] == 1, (
            "the late commit did not move the day's fingerprint, so nothing looked at "
            "it again — this is exactly AF-16"
        )
        assert await _totals(migrated_engine) == {FQN_A: 1, FQN_B: 1}

    @pytest.mark.asyncio
    async def test_control_a_rolled_back_insert_changes_nothing(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The case that must come out DIFFERENT: nothing committed, nothing due."""
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_B],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        doomed = await migrated_engine.connect()
        try:
            await doomed.begin()
            await doomed.execute(
                text(
                    "INSERT INTO mcp_tool_call (id, started_at, session_id, tool_name,"
                    " success, duration_ms, delivered_knowledge) VALUES"
                    " (900001, :t, 'doomed', 'get_knowledge', true, 1,"
                    " CAST(:d AS jsonb))",
                ),
                {"t": now, "d": _json_array([FQN_A])},
            )
            await doomed.rollback()
        finally:
            await doomed.close()

        summary = await repo.rollup_knowledge_access()

        assert summary["days_reconciled"] == 0
        assert await _totals(migrated_engine) == {FQN_B: 1}


class TestFrozenVersusErased:
    """One fixture, two outcomes, because the aggregate must tell them apart.

    A day whose partition is gone can never be recomputed, so its rows are all that is
    left of it. A day whose rows merely shrank must shrink with them.
    """

    @pytest.mark.asyncio
    async def test_a_partial_erasure_shrinks_the_day(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        assert await _totals(migrated_engine) == {FQN_A: 2}

        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM mcp_tool_call WHERE id = 900002"))
        await repo.rollup_knowledge_access()

        assert await _totals(migrated_engine) == {FQN_A: 1}

    @pytest.mark.asyncio
    async def test_a_day_that_leaves_raw_entirely_keeps_its_rows(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The decision, asserted rather than discovered later.

        Erasing every row of a day is indistinguishable from losing its partition, and
        the two want opposite answers. Freezing keeps a possibly-stale number; the
        alternative destroys the only record there is, so the ambiguity resolves this
        way on purpose — and a DPO reading this test learns it here, not from a ticket.
        """
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM mcp_tool_call WHERE id = 900001"))
        summary = await repo.rollup_knowledge_access()

        assert summary["days_reconciled"] == 0
        assert await _totals(migrated_engine) == {FQN_A: 1}

    @pytest.mark.asyncio
    async def test_a_dropped_partition_leaves_the_aggregate_untouched(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The reason this table is not partitioned, exercised for real.

        Uses the DETACH+DROP the (still unwritten) archival sweep will use — the same
        mechanics `tests/integration/test_retention_verification.py` pins.
        """
        old = datetime.now(UTC).replace(day=15, hour=12) - timedelta(days=120)
        partition = f"mcp_tool_call_y{old.year}m{old.month:02d}"
        async with migrated_engine.begin() as conn:
            await conn.execute(
                text(
                    f"CREATE TABLE IF NOT EXISTS {partition} PARTITION OF mcp_tool_call "  # noqa: S608
                    f"FOR VALUES FROM ('{old.year}-{old.month:02d}-01') "
                    f"TO ('{old.year + (old.month == 12)}-"
                    f"{1 if old.month == 12 else old.month + 1:02d}-01')",
                ),
            )
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=old, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        before = await _snapshot(migrated_engine)
        assert before, "the fixture never reached the aggregate"

        async with migrated_engine.begin() as conn:
            await conn.execute(
                text(f"ALTER TABLE mcp_tool_call DETACH PARTITION {partition}"),
            )
            await conn.execute(text(f"DROP TABLE {partition}"))

        await repo.rollup_knowledge_access()

        assert await _snapshot(migrated_engine) == before


class TestTheHorizonDoesNotChurn:
    @pytest.mark.asyncio
    async def test_the_boundary_day_converges(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Fails immediately if `floor` is a moment rather than a date.

        A mid-day cutoff fingerprints only part of the boundary day while the
        reconcile writes all of it, so the two can never agree and the day is
        recomputed on every pass for as long as it stays inside the horizon.
        """
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001,
            started_at=now - timedelta(days=1), fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access(horizon_days=1)

        assert (await repo.rollup_knowledge_access(horizon_days=1))[
            "days_reconciled"
        ] == 0

    @pytest.mark.asyncio
    async def test_control_a_new_delivery_in_the_boundary_day_is_due(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001,
            started_at=now - timedelta(days=1), fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access(horizon_days=1)

        await _insert_delivery(
            migrated_engine, event_id=900_002,
            started_at=now - timedelta(days=1), fqns=[FQN_B],
        )
        assert (await repo.rollup_knowledge_access(horizon_days=1))[
            "days_reconciled"
        ] == 1


class TestTheFingerprintIsSufficient:
    """`(rows, sum of ids)` — and why the obvious `(rows, max id)` is not enough."""

    @pytest.mark.asyncio
    async def test_a_swap_for_a_lower_id_is_detected(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Delete one row, insert another below the day's maximum.

        Count unchanged, maximum unchanged. Only the sum moves — which is the whole
        reason it is the sum.
        """
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_010, started_at=now, fqns=[FQN_A],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_020, started_at=now, fqns=[FQN_B],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        assert await _totals(migrated_engine) == {FQN_A: 1, FQN_B: 1}

        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM mcp_tool_call WHERE id = 900010"))
        await _insert_delivery(
            migrated_engine, event_id=900_011, started_at=now, fqns=[FQN_B],
        )

        summary = await repo.rollup_knowledge_access()

        assert summary["days_reconciled"] == 1, (
            "count and max(id) both stood still, so a fingerprint built on them "
            "would have declared this day unchanged"
        )
        assert await _totals(migrated_engine) == {FQN_B: 2}

    @pytest.mark.asyncio
    async def test_control_a_swap_for_a_higher_id_is_detected_too(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The easy direction — caught by any fingerprint, so it proves the fixture."""
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_010, started_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM mcp_tool_call WHERE id = 900010"))
        await _insert_delivery(
            migrated_engine, event_id=900_099, started_at=now, fqns=[FQN_B],
        )

        assert (await repo.rollup_knowledge_access())["days_reconciled"] == 1
        assert await _totals(migrated_engine) == {FQN_B: 1}


class TestTheTwoSourcesAreIndependent:
    @pytest.mark.asyncio
    async def test_each_source_alone_is_counted(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=700_001, occurred_at=now, fqns=[FQN_B],
        )

        await _repo(migrated_engine).rollup_knowledge_access()

        assert await _totals(migrated_engine) == {FQN_A: 1, FQN_B: 1}

    @pytest.mark.asyncio
    async def test_a_change_in_one_source_preserves_the_other(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The two columns exist so one source cannot erase the other's contribution."""
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=700_001, occurred_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        assert await _totals(migrated_engine) == {FQN_A: 2}

        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_A],
        )
        await repo.rollup_knowledge_access()

        assert await _totals(migrated_engine) == {FQN_A: 3}, (
            "the hook contribution was dropped when the tool source moved"
        )

    @pytest.mark.asyncio
    async def test_control_changing_the_hook_source_moves_the_day_too(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        await _insert_hook_delivery(
            migrated_engine, event_id=700_001, occurred_at=now, fqns=[FQN_A],
        )

        assert (await repo.rollup_knowledge_access())["days_reconciled"] == 1
        assert await _totals(migrated_engine) == {FQN_A: 2}


class TestTenantGrain:
    """One entry read by two companies. A behaviour change, decided in a test.

    The cursor keyed on `fqn` alone and pinned whichever company was seen first, so a
    tenant-filtered read showed another tenant's reads under its own name and the
    aggregate had no way back. Splitting the grain is the fix; it must be visible.
    """

    @pytest.mark.asyncio
    async def test_each_company_sees_only_its_own_reads(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        first, second = str(uuid4()), str(uuid4())
        await _insert_delivery(
            migrated_engine, event_id=900_001, started_at=now,
            fqns=[FQN_A], company_id=first,
        )
        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now,
            fqns=[FQN_A], company_id=second,
        )
        await _insert_delivery(
            migrated_engine, event_id=900_003, started_at=now,
            fqns=[FQN_A], company_id=second,
        )

        await _repo(migrated_engine).rollup_knowledge_access()

        assert await _totals(migrated_engine, company_id=first) == {FQN_A: 1}
        assert await _totals(migrated_engine, company_id=second) == {FQN_A: 2}
        assert await _totals(migrated_engine) == {FQN_A: 3}, (
            "the cross-tenant pass must still see the whole picture"
        )


class TestTheReadPath:
    @pytest.mark.asyncio
    async def test_limit_zero_means_every_row(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """AF-24: it used to mean fifty, silently, on the side that had to guess."""
        now = datetime.now(UTC)
        for n in range(60):
            await _insert_delivery(
                migrated_engine, event_id=900_000 + n, started_at=now,
                fqns=[f"{_P1}::knowledge/note/h{n:016x}"],
            )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        rows = (await repo.list_knowledge_access(limit=0)).rows

        assert len(rows) == 60

    @pytest.mark.asyncio
    async def test_control_an_explicit_limit_still_bounds_the_read(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        for n in range(60):
            await _insert_delivery(
                migrated_engine, event_id=900_000 + n, started_at=now,
                fqns=[f"{_P1}::knowledge/note/h{n:016x}"],
            )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        rows = (await repo.list_knowledge_access(limit=10)).rows

        assert len(rows) == 10

    @pytest.mark.asyncio
    async def test_the_per_day_window_is_returned_only_when_asked(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = datetime.now(UTC)
        await _insert_delivery(
            migrated_engine, event_id=900_001,
            started_at=now - timedelta(days=2), fqns=[FQN_A],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_002, started_at=now, fqns=[FQN_A],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_003, started_at=now, fqns=[FQN_A],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        quiet = (await repo.list_knowledge_access(limit=10)).rows
        assert quiet[0].days == [], "the panel does not ask, so it must not pay"

        report = await repo.list_knowledge_access(
            limit=10, include_days=True,
        )
        loud = report.rows
        collecting_since = report.collecting_since
        assert [(d.day, d.count) for d in loud[0].days] == [
            ((now - timedelta(days=2)).date(), 1),
            (now.date(), 2),
        ]
        assert collecting_since == (now - timedelta(days=2)).date(), (
            "the reader cannot tell 'never read' from 'older than the aggregate' "
            "without this"
        )

    @pytest.mark.asyncio
    async def test_collecting_since_is_absent_before_anything_is_reconciled(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The control: no ledger, no claim about coverage."""
        report = await _repo(migrated_engine).list_knowledge_access(
            limit=10,
        )
        collecting_since = report.collecting_since
        assert collecting_since is None


class TestTimezoneIndependence:
    """`date(timestamptz)` resolves through the session's TimeZone; the reconcile
    reads a day between explicit UTC bounds. If the two ever disagree, a delivery near
    midnight lands in a bucket that is never read — AF-15's loss, reincarnated."""

    @pytest.mark.asyncio
    async def test_a_late_evening_delivery_lands_in_its_utc_day(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        near_midnight = datetime.now(UTC).replace(
            hour=23, minute=30, second=0, microsecond=0,
        ) - timedelta(days=1)
        await _insert_delivery(
            migrated_engine, event_id=900_001,
            started_at=near_midnight, fqns=[FQN_A],
        )

        async with migrated_engine.begin() as conn:
            await conn.execute(text("SET TIME ZONE 'Etc/GMT-14'"))
        await _repo(migrated_engine).rollup_knowledge_access()

        report = await _repo(migrated_engine).list_knowledge_access(
            limit=10, include_days=True,
        )
        rows = report.rows
        assert [d.day for d in rows[0].days] == [near_midnight.date()]

    @pytest.mark.asyncio
    async def test_control_the_naive_form_would_have_bucketed_it_elsewhere(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Proves the explicit cast is doing work, not that both runs were UTC."""
        near_midnight = datetime.now(UTC).replace(
            hour=23, minute=30, second=0, microsecond=0,
        ) - timedelta(days=1)
        async with migrated_engine.begin() as conn:
            await conn.execute(text("SET TIME ZONE 'Etc/GMT-14'"))
            naive = (
                await conn.execute(
                    text("SELECT date(CAST(:t AS timestamptz)) AS d"), {"t": near_midnight},
                )
            ).scalar_one()
            pinned = (
                await conn.execute(
                    text(
                        "SELECT (CAST(:t AS timestamptz) AT TIME ZONE 'UTC')::date AS d",
                    ),
                    {"t": near_midnight},
                )
            ).scalar_one()

        assert pinned == near_midnight.date()
        assert naive != pinned, (
            "this session's timezone does not move the bucket, so the test above "
            "would pass with or without the cast"
        )


class TestTheMigrationCarriesWhatRawCannotExplain:
    """Migration 014 captures the residue before it drops the table holding it.

    "Verify, then drop" has to be a property of the migration, not a step somebody
    remembers to run first — so the residue is computed and written in the same
    transaction as the drop. On an install whose raw events still cover the aggregate's
    whole history it writes nothing, which is the case the reference stand is in
    (measured: 15 238 accesses reconciled against raw, 0 discrepancy).
    """

    @staticmethod
    async def _upgrade_to(url: str, revision: str) -> None:
        """Alembic's env.py calls `asyncio.run` itself, which cannot nest inside a
        running loop — so it gets a worker thread with no loop of its own."""
        from alembic import command

        await asyncio.to_thread(command.upgrade, _alembic_config(url), revision)

    @pytest.mark.asyncio
    async def test_reads_raw_can_no_longer_explain_become_a_carryover_row(
        self, telemetry_db_url: str,
    ) -> None:
        await self._upgrade_to(telemetry_db_url, "013")
        engine = create_async_engine(telemetry_db_url, echo=False)
        try:
            now = datetime.now(UTC)
            # One surviving delivery, against a legacy counter that remembers five.
            await _insert_delivery(
                engine, event_id=900_001, started_at=now, fqns=[FQN_A],
            )
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO knowledge_access (fqn, access_count, last_at) "
                        "VALUES (:fqn, 5, :t)",
                    ),
                    {"fqn": FQN_A, "t": now},
                )
                # The control, in the same fixture: fully explained by raw, so it must
                # produce no carryover at all.
                await conn.execute(
                    text(
                        "INSERT INTO knowledge_access (fqn, access_count, last_at) "
                        "VALUES (:fqn, 1, :t)",
                    ),
                    {"fqn": FQN_B, "t": now},
                )
                await conn.execute(
                    text(
                        "INSERT INTO mcp_tool_call (id, started_at, session_id, "
                        "tool_name, success, duration_ms, delivered_knowledge) VALUES "
                        "(900002, :t, 's', 'get_knowledge', true, 1, CAST(:d AS jsonb))",
                    ),
                    {"t": now, "d": _json_array([FQN_B])},
                )
        finally:
            await engine.dispose()

        await self._upgrade_to(telemetry_db_url, "014")

        engine = create_async_engine(telemetry_db_url, echo=False)
        try:
            async with engine.connect() as conn:
                carried = {
                    row.fqn: row.tool_count
                    for row in await conn.execute(
                        text(
                            "SELECT fqn, tool_count FROM knowledge_access_daily "
                            "WHERE carryover",
                        ),
                    )
                }
            assert carried == {FQN_A: 4}, (
                "the residue must be legacy MINUS what the rebuild reproduces; "
                "carrying the legacy total would double-count every surviving read"
            )

            # And after the rebuild the lifetime view is whole again: 4 carried + 1
            # reconciled for A, 1 reconciled for B.
            #
            # Brought to head first: the assertion above is about MIGRATION 014, but
            # the reconcile below is about the repository, and the repository only
            # ever runs against the current schema. Exercising it at a pinned old
            # revision tests a combination that exists nowhere.
            await self._upgrade_to(telemetry_db_url, "head")
            await _repo(engine).rollup_knowledge_access()
            assert await _totals(engine) == {FQN_A: 5, FQN_B: 1}
        finally:
            await engine.dispose()
            await asyncio.to_thread(_downgrade, telemetry_db_url)

    @pytest.mark.asyncio
    async def test_a_carryover_row_survives_every_reconcile(
        self, telemetry_db_url: str,
    ) -> None:
        """Protected by an explicit predicate, not by sitting below the horizon.

        A guard that is only an accident of the `due` arithmetic disappears the first
        time somebody rewrites that expression — and the thing it was guarding is the
        one part of the aggregate raw events can never rebuild.
        """
        await self._upgrade_to(telemetry_db_url, "013")
        engine = create_async_engine(telemetry_db_url, echo=False)
        try:
            now = datetime.now(UTC)
            await _insert_delivery(
                engine, event_id=900_001, started_at=now, fqns=[FQN_A],
            )
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO knowledge_access (fqn, access_count, last_at) "
                        "VALUES (:fqn, 9, :t)",
                    ),
                    {"fqn": FQN_A, "t": now},
                )
        finally:
            await engine.dispose()

        # Straight to head: what is under test here is the repository's carryover
        # predicate, and the repository only ever runs against the current schema.
        await self._upgrade_to(telemetry_db_url, "head")

        engine = create_async_engine(telemetry_db_url, echo=False)
        try:
            repo = _repo(engine)
            # The carryover sits on TODAY, the very day a reconcile rewrites.
            await repo.rollup_knowledge_access()
            await repo.rollup_knowledge_access(horizon_days=3650)

            assert await _totals(engine) == {FQN_A: 9}
        finally:
            await engine.dispose()
            await asyncio.to_thread(_downgrade, telemetry_db_url)


class TestTheAggregateHealsItself:
    """AF-116: the fingerprint cannot see the aggregate drift away from raw.

    It is computed from raw rows, so "nothing changed" is an answer about the INPUT.
    Measured on the live stand during AF-25/AF-26: `UPDATE knowledge_access_daily SET
    hook_count = hook_count + 7` on one cell, then a triggered sweep that completed —
    `disagree` still 1, and no pass would ever have repaired it.

    The answer is not an operator button. A signal that waits for a human is a signal
    that does not fire, so a rotating slice of days is recomputed regardless of the
    fingerprint and a divergence heals within one sweep of the horizon.
    """

    @pytest.mark.asyncio
    async def test_a_corrupted_cell_is_repaired_without_anyone_asking(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        repo = _repo(migrated_engine)
        day = datetime.now(UTC) - timedelta(hours=2)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=day, fqns=[f"{_P0}::knowledge/note/a"],
        )
        await repo.rollup_knowledge_access()
        before = await _totals(migrated_engine)

        async with migrated_engine.begin() as conn:
            await conn.execute(
                text("UPDATE knowledge_access_daily SET tool_count = tool_count + 7"),
            )
        corrupted = await _totals(migrated_engine)
        assert corrupted != before, "the probe did not actually corrupt anything"

        # The fingerprint still agrees — raw was never touched — so this pass only
        # heals if the audit slice exists at all.
        await repo.rollup_knowledge_access()

        assert await _totals(migrated_engine) == before

    @pytest.mark.asyncio
    async def test_control_the_audit_never_zeroes_a_day_whose_raw_is_gone(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The load-bearing rule must survive the new behaviour.

        A day with no raw rows has nothing to recompute FROM, so "verifying" it could
        only wipe the one record that outlived its events — which is the entire reason
        this table exists (AF-89). It is also the case an operator override could not
        improve: the only thing such an override could do is zero the day.
        """
        repo = _repo(migrated_engine)
        day = datetime.now(UTC) - timedelta(hours=2)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=day, fqns=[f"{_P0}::knowledge/note/a"],
        )
        await repo.rollup_knowledge_access()
        before = await _totals(migrated_engine)
        assert before, "nothing was aggregated, so the control proves nothing"

        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM mcp_tool_call"))

        await repo.rollup_knowledge_access()

        assert await _totals(migrated_engine) == before, (
            "a frozen day was recomputed to zero — the aggregate destroyed the only "
            "record of reads its raw events no longer cover"
        )
        # And the freeze is now VISIBLE, not merely logged: the read path reports it.
        frozen = (await repo.list_knowledge_access(limit=10)).frozen_days
        assert frozen == 1, "a reader of the aggregate cannot see the frozen part"

    @pytest.mark.asyncio
    async def test_a_day_stops_being_frozen_when_its_raw_comes_back(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Stamped in both directions, so nothing has to remember to clear it."""
        repo = _repo(migrated_engine)
        day = datetime.now(UTC) - timedelta(hours=2)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=day, fqns=[f"{_P0}::knowledge/note/a"],
        )
        await repo.rollup_knowledge_access()
        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM mcp_tool_call"))
        await repo.rollup_knowledge_access()
        frozen = (await repo.list_knowledge_access(limit=10)).frozen_days
        assert frozen == 1

        await _insert_delivery(
            migrated_engine, event_id=2, started_at=day, fqns=[f"{_P0}::knowledge/note/a"],
        )
        await repo.rollup_knowledge_access()

        frozen = (await repo.list_knowledge_access(limit=10)).frozen_days
        assert frozen == 0



class TestTheSecondCoverageFigure:
    """`days_with_lost_events` — a DIFFERENT loss from `frozen_days`, same data (AF-371).

    `frozen_days` says the raw behind a day was erased. This says a recorded ingest
    gap overlaps the day, so the reconciler counted less than happened — the events
    never arrived, and no re-run will ever recover them. A surface carrying one
    coverage figure and blind to the other is how a marker turns into reassurance.

    DAYS rather than events, and that is the only computable answer: `ingest_gap`
    records how many events were lost and never what KIND they were, so the number of
    missing knowledge READS cannot be derived from it at all.
    """

    @staticmethod
    async def _gap(
        engine: AsyncEngine,
        *,
        first_at: datetime,
        last_at: datetime,
        company_id: str | None = None,
        count: int = 7,
    ) -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO ingest_gap
                        (reported_at, source, reason, event_count,
                         first_at, last_at, company_id)
                    VALUES (:r, 'mcp_dispatcher', 'flush_failed', :c,
                            :f, :l, CAST(:co AS uuid))
                    """,
                ),
                {
                    "r": first_at, "c": count, "f": first_at, "l": last_at,
                    "co": company_id,
                },
            )

    @pytest.mark.asyncio
    async def test_a_gap_that_straddles_midnight_marks_both_days(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The discriminating case, and the reason the predicate is an OVERLAP.

        Anchoring on the gap's own start date — the natural way to write this — marks
        one day and leaves the other reading clean, in the direction that under-reports.
        A gap wholly inside one day cannot tell the two implementations apart, so a
        test built only from those is green against the wrong question.
        """
        repo = _repo(migrated_engine)
        today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        yesterday = today - timedelta(days=1)
        for i, when in enumerate((yesterday, today), start=1):
            await _insert_delivery(
                migrated_engine, event_id=i, started_at=when,
                fqns=[f"{_P0}::knowledge/note/{i}"],
            )
        await repo.rollup_knowledge_access()

        # 23:59:30 yesterday -> 00:00:30 today. Thirty seconds either side of the
        # boundary, one gap, two days.
        midnight = today.replace(hour=0, minute=0, second=0, microsecond=0)
        await self._gap(
            migrated_engine,
            first_at=midnight - timedelta(seconds=30),
            last_at=midnight + timedelta(seconds=30),
        )

        lost = (await repo.list_knowledge_access(limit=10)).days_with_lost_events
        assert lost == 2, (
            "a gap crossing midnight under-reports BOTH days; anchoring on its start "
            "date would mark only one and leave the other looking clean"
        )

    @pytest.mark.asyncio
    async def test_control_a_gap_on_a_day_the_aggregate_does_not_have(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Without this, returning the ledger's row count would satisfy the test above."""
        repo = _repo(migrated_engine)
        today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=today,
            fqns=[f"{_P0}::knowledge/note/a"],
        )
        await repo.rollup_knowledge_access()

        await self._gap(
            migrated_engine,
            first_at=today - timedelta(days=40),
            last_at=today - timedelta(days=40) + timedelta(minutes=1),
        )

        lost = (await repo.list_knowledge_access(limit=10)).days_with_lost_events
        assert lost == 0

    @pytest.mark.asyncio
    async def test_another_tenant_s_gap_does_not_mark_this_caller_s_days(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Events lost for someone else did not lower THIS reader's counts."""
        repo = _repo(migrated_engine)
        mine, theirs = str(uuid4()), str(uuid4())
        today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=today,
            fqns=[f"{_P0}::knowledge/note/a"], company_id=mine,
        )
        await repo.rollup_knowledge_access()

        await self._gap(
            migrated_engine,
            first_at=today - timedelta(hours=1),
            last_at=today,
            company_id=theirs,
        )

        lost = (await repo.list_knowledge_access(limit=10, company_id=mine)).days_with_lost_events
        assert lost == 0
        # Control: the wide lens still sees it, so the zero above is the FILTER
        # working rather than the gap failing to land.
        wide = (await repo.list_knowledge_access(limit=10)).days_with_lost_events
        assert wide == 1

    @pytest.mark.asyncio
    async def test_a_gap_with_no_tenant_counts_for_everyone(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """"We do not know whose events these were" cannot be answered "not yours".

        The direction is deliberate: over-reporting an unrepairable loss costs a
        caveat, under-reporting it hands the reader a clean-looking number.
        """
        repo = _repo(migrated_engine)
        mine = str(uuid4())
        today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=today,
            fqns=[f"{_P0}::knowledge/note/a"], company_id=mine,
        )
        await repo.rollup_knowledge_access()

        await self._gap(
            migrated_engine,
            first_at=today - timedelta(hours=1),
            last_at=today,
            company_id=None,
        )

        lost = (await repo.list_knowledge_access(limit=10, company_id=mine)).days_with_lost_events
        assert lost == 1

    @pytest.mark.asyncio
    async def test_the_two_figures_answer_different_losses(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Both are reported, and neither stands in for the other.

        A day can be frozen without a gap and gapped without being frozen; a reader
        told only one of them would read the other as absent.
        """
        repo = _repo(migrated_engine)
        today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        await _insert_delivery(
            migrated_engine, event_id=1, started_at=today,
            fqns=[f"{_P0}::knowledge/note/a"],
        )
        await repo.rollup_knowledge_access()

        await self._gap(
            migrated_engine,
            first_at=today - timedelta(hours=1),
            last_at=today,
        )

        report = await repo.list_knowledge_access(limit=10)
        frozen = report.frozen_days
        lost = report.days_with_lost_events
        assert (frozen, lost) == (0, 1), (
            "the day's raw is intact — nothing is frozen — and yet its counts are "
            "under-reported by a gap; one figure cannot carry both facts"
        )


@pytest.mark.asyncio()
class TestTheReconcileDoesNotScanTheHorizon:
    """The fingerprint reaches its rows through a partial index, not a heap scan (AF-92).

    What this gate exists to catch is DRIFT, and drift here is silent. The index's
    predicate is built from `TOOL_DELIVERS_KNOWLEDGE` / `HOOK_DELIVERS_OR_RENDERS` on
    the models; migration 021 restates that predicate in frozen SQL, because a
    migration must not import a live model. If the two ever disagree, PostgreSQL
    simply stops considering the index — no error, no warning, and the reconcile goes
    back to reading every partition in the horizon four times an hour.

    So the assertion is on the PLAN, not on the text of either predicate: a grep would
    pass on two predicates that read alike and compile differently.

    The queries below are built from the same shared objects the repository imports,
    which is what makes this cover the repository's own queries — `_raw_fingerprints`
    and `_reconcile_access_day` both `where(...)` on these exact objects.

    Sequential scans are DISCOURAGED rather than the tables being filled: on a
    thirty-row table a seq scan is genuinely cheaper and the planner would be right to
    take it, so a cost comparison here would measure the fixture, not the index. What
    is being tested is whether the index is USABLE for this predicate at all. The live
    cost measurement is on `ix_mcp_tool_call_delivers_started`'s own docstring.
    """

    @staticmethod
    async def _index_family(engine: AsyncEngine, parent: str) -> set[str]:
        """The parent index and the per-partition children PostgreSQL names itself.

        A plan over a partitioned table is an Append of per-partition scans, and each
        one names its OWN index — `client_hook_event_y2026m08_occurred_at_id_idx`,
        never the parent. Asserting on the parent name looks right and can never
        match; asserting merely on "Index Only Scan" would pass on a different index
        entirely. So the family is read from the catalogue.
        """
        async with engine.begin() as conn:
            rows = (
                await conn.execute(
                    text(
                        """
                        SELECT c.relname FROM pg_class p
                        JOIN pg_inherits i ON i.inhparent = p.oid
                        JOIN pg_class c ON c.oid = i.inhrelid
                        WHERE p.relname = :parent
                        """,
                    ),
                    {"parent": parent},
                )
            ).all()
        family = {parent} | {str(r[0]) for r in rows}
        assert len(family) > 1, (
            f"{parent} has no partition children, so the plan below could not name "
            "one and this check would be vacuous"
        )
        return family

    @staticmethod
    def _index_only_scans(plan: str, family: set[str]) -> list[str]:
        """Lines where the plan reaches the rows through one of `family`, ALONE.

        "The plan names the index" is too weak, and the measurement that says so is a
        mutation: an index on `(tool_name)` carrying the right predicate passed every
        earlier assertion here. The planner used it, scanned it whole and then went to
        the heap for `started_at` and `id` — the index was used and bought nothing.

        What the reconcile needs is the covering property: both columns in the index,
        so the scan never touches the heap. `Index Only Scan` is PostgreSQL saying
        exactly that, so it is what gets asserted.
        """
        return [
            line for line in plan.splitlines()
            if "Index Only Scan using" in line
            and any(name in line for name in family)
        ]

    @staticmethod
    async def _plan(engine: AsyncEngine, sql: Any, *, no_seqscan: bool = True) -> str:
        from sqlalchemy.dialects import postgresql

        compiled = str(
            sql.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            ),
        )
        async with engine.begin() as conn:
            if no_seqscan:
                await conn.execute(text("SET LOCAL enable_seqscan = off"))
            rows = (await conn.execute(text(f"EXPLAIN {compiled}"))).all()
        return "\n".join(str(r[0]) for r in rows)

    @staticmethod
    async def _fill(engine: AsyncEngine) -> None:
        """Deliveries and non-deliveries, so the predicate has something to exclude."""
        base = datetime.now(UTC).replace(hour=9, minute=0, second=0, microsecond=0)
        for i in range(1, 16):
            await _insert_delivery(
                engine,
                event_id=i,
                started_at=base - timedelta(days=i % 5, minutes=i),
                fqns=[FQN_A] if i % 2 else [FQN_B],
            )
            await _insert_delivery(
                engine, event_id=100 + i,
                started_at=base - timedelta(days=i % 5, minutes=i), fqns=[],
            )
            await _insert_hook_delivery(
                engine,
                event_id=i,
                occurred_at=base - timedelta(days=i % 5, minutes=i),
                fqns=[FQN_A],
            )

    async def test_the_tool_fingerprint_reaches_its_rows_through_the_index(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        from ai_council_telemetry.storage.models import (
            TOOL_DELIVERS_KNOWLEDGE,
            McpToolCall,
        )
        from sqlalchemy import func, select

        await self._fill(migrated_engine)
        floor = datetime.now(UTC) - timedelta(days=400)

        wanted = select(
            McpToolCall.started_at, func.count(), func.sum(McpToolCall.id),
        ).where(McpToolCall.started_at >= floor, TOOL_DELIVERS_KNOWLEDGE).group_by(
            McpToolCall.started_at,
        )
        family = await self._index_family(
            migrated_engine, "ix_mcp_tool_call_delivers_started",
        )
        plan = await self._plan(migrated_engine, wanted)
        assert self._index_only_scans(plan, family), (
            "the reconcile no longer reaches its rows through the partial index "
            "migration 021 built for it without touching the heap, so every pass is "
            f"back to reading the whole horizon. Looked for an index-only scan on one "
            f"of {sorted(family)} in:\n{plan}"
        )

        # The control, and it must come out DIFFERENT: the same query WITHOUT the
        # delivery predicate must not be able to use the index. An over-broad index
        # predicate — the drift that would go unnoticed above, because the assertion
        # would still pass — is refused here.
        everything = select(
            McpToolCall.started_at, func.count(),
        ).where(McpToolCall.started_at >= floor).group_by(McpToolCall.started_at)
        control = await self._plan(migrated_engine, everything)
        assert not any(name in control for name in family), (
            "a partial index was used for a query that asks for rows it does not "
            f"cover, so its predicate is wider than the rule it stands for:\n{control}"
        )

    async def test_the_hook_fingerprint_reaches_its_rows_through_the_index(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        from ai_council_telemetry.storage.models import (
            HOOK_DELIVERS_OR_RENDERS,
            ClientHookEvent,
        )
        from sqlalchemy import func, select

        await self._fill(migrated_engine)
        floor = datetime.now(UTC) - timedelta(days=400)

        wanted = select(
            ClientHookEvent.occurred_at, func.count(), func.sum(ClientHookEvent.id),
        ).where(
            ClientHookEvent.occurred_at >= floor, HOOK_DELIVERS_OR_RENDERS,
        ).group_by(ClientHookEvent.occurred_at)
        family = await self._index_family(
            migrated_engine, "ix_client_hook_event_delivers_occurred",
        )
        plan = await self._plan(migrated_engine, wanted)
        assert self._index_only_scans(plan, family), (
            "the hook half of the reconcile is back to reading the horizon; it no "
            f"longer reaches its rows through the index alone. Looked for an "
            f"index-only scan on one of {sorted(family)} in:\n{plan}"
        )

    async def test_the_index_covers_the_rows_the_predicate_names_and_no_others(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The two predicates must select the SAME rows, in both directions.

        The plan assertions above catch only one direction of drift. Measured while
        writing them: replacing the migration's predicate with the wider
        `delivered_knowledge IS NOT NULL` left all three of them GREEN — a wider index
        is still usable and still gives the right answer, so nothing complained while
        it silently grew from covering 11 436 rows to covering all 21 836. That is the
        whole benefit gone, with the gate satisfied.

        So this asks PostgreSQL for the predicate it actually stored
        (`pg_get_expr(indpred, …)`) and evaluates it against the same rows as the
        predicate the repository queries with. A row that satisfies one and not the
        other is drift, whichever way it points.
        """
        from ai_council_telemetry.storage.models import (
            TOOL_DELIVERS_KNOWLEDGE,
            McpToolCall,
        )
        from sqlalchemy import func, select
        from sqlalchemy.dialects import postgresql

        await self._fill(migrated_engine)

        queried = str(
            TOOL_DELIVERS_KNOWLEDGE.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            ),
        )
        async with migrated_engine.begin() as conn:
            stored = (
                await conn.execute(
                    text(
                        """
                        SELECT pg_get_expr(i.indpred, i.indrelid)
                        FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                        WHERE c.relname = 'ix_mcp_tool_call_delivers_started'
                        """,
                    ),
                )
            ).scalar()
            assert stored, (
                "the index has no predicate at all, so it is not partial and covers "
                "every row in the horizon — the cost AF-92 measured, unchanged"
            )
            disagreeing = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM mcp_tool_call "
                        f"WHERE ({queried}) IS DISTINCT FROM ({stored})",
                    ),
                )
            ).scalar()

        # Anti-vacuity: a population where every row delivers (or none does) makes any
        # two predicates agree, and the count above would be 0 for the wrong reason.
        async with migrated_engine.begin() as conn:
            delivering = (
                await conn.execute(
                    select(func.count()).select_from(McpToolCall).where(
                        TOOL_DELIVERS_KNOWLEDGE,
                    ),
                )
            ).scalar()
            total = (
                await conn.execute(select(func.count()).select_from(McpToolCall))
            ).scalar()
        assert delivering and total and 0 < delivering < total, (
            f"{delivering} of {total} rows deliver — with no rows on one side of the "
            "predicate, agreement between two predicates means nothing"
        )

        assert disagreeing == 0, (
            f"{disagreeing} rows fall on different sides of the two predicates. The "
            f"index stored WHERE {stored}; the repository queries WHERE {queried}. "
            "Narrower and the planner stops using it; wider and it stops being small."
        )

    async def test_the_index_changes_the_plan_and_not_the_answer(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The rollup's own numbers, with the index and without it.

        A plan assertion alone would pass on an index the planner uses WRONGLY. This
        runs the real reconcile twice — once with the indexes dropped — and requires
        the aggregate to come out identical, which is the property the whole change
        promises: cheaper, and in no way different.
        """
        repo = _repo(migrated_engine)
        await self._fill(migrated_engine)

        await repo.rollup_knowledge_access()
        report = await repo.list_knowledge_access(limit=50)
        rows = report.rows
        with_index = (
            sorted((r.fqn, r.access_count, r.last_at) for r in rows),
            report.collecting_since,
        )
        assert with_index[0], "empty aggregate — the fixture delivered nothing, so " \
            "neither run could have disagreed with the other"

        async with migrated_engine.begin() as conn:
            await conn.execute(
                text("DROP INDEX ix_mcp_tool_call_delivers_started"),
            )
            await conn.execute(
                text("DROP INDEX ix_client_hook_event_delivers_occurred"),
            )
            await conn.execute(text("DELETE FROM knowledge_access_daily"))
            await conn.execute(text("DELETE FROM knowledge_access_day"))

        await repo.rollup_knowledge_access()
        report = await repo.list_knowledge_access(limit=50)
        rows = report.rows
        without = (
            sorted((r.fqn, r.access_count, r.last_at) for r in rows),
            report.collecting_since,
        )

        assert without == with_index, (
            "the aggregate depends on whether an index exists, which means the "
            "partial index covers rows the predicate does not, or misses rows it does"
        )


class TestTheUnreportableBucket:
    """A delivery no client could have reported on is not a lost report.

    The residual `hook_count - Σ(the four render tiers)` was documented and rendered
    as "deliveries no report ever arrived for". It is not: it is the union of two
    populations, and on this installation it was 100 % the wrong one. Measured live
    2026-09-09 — residual 46 365 over 6 140 rows, every unit of it on a day older
    than the tenant's first render report, i.e. from before any client could answer.

        reported        Σ the four tiers                      a client answered
        unreportable    nobody could have answered            two axes, below
        unreported      the remainder                         an answer was owed

    Only the third is evidence of loss, and only it may be divided by. The reader's
    denominator is `hook_count - unreportable_hook_count`, which is what these cases
    pin from the SQL end: a fixture cannot invent the watermark, because the
    watermark is a `MIN(day)` over the same table the fixture is writing into.

    **Two axes since 2026-09-09 (migration 023).** Before the TENANT's first report every
    delivery is unreportable; on or after it, only the deliveries whose SESSION said nothing
    all day (`silent_client_hook_count`, `knowledge/note/6fe15262…`). So a client in these
    cases is a session: the one that answers reports under the session it was delivered to,
    as a real client does. The watermark's own scope is only observable where the silent
    axis abstains — a delivery no session can be named for, which the fold never counts as
    silent — so the two scope cases below use exactly those.

    Revert control, run 2026-09-09: replacing the conditional sum in
    `list_knowledge_access` with `literal(0)` — the shipped behaviour, where every
    delivery is deemed reportable — turns the four positive cases red and leaves the
    control green. Recorded here because a check nobody has seen fail is a claim.
    """

    @pytest.mark.asyncio
    async def test_a_delivery_older_than_the_first_report_is_not_called_unreported(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The founding case: two deliveries, one report, and no loss at all.

        The older delivery predates the first report the tenant ever produced, so
        the only honest reading is "no client could have accounted for it". Under
        the shipped arithmetic it was the whole of a 1-in-2 "unreported" rate.
        """
        now = datetime.now(UTC)
        old, fresh = now - timedelta(days=3), now
        await _insert_hook_delivery(
            migrated_engine, event_id=900_001, occurred_at=old, fqns=[FQN_A],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_002, occurred_at=fresh, fqns=[FQN_A],
            session_id="client-1",
        )
        await _insert_render_report(
            migrated_engine, event_id=900_003, occurred_at=fresh, whole=[FQN_A],
            session_id="client-1",
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        rows = (await repo.list_knowledge_access(limit=10)).rows

        row = next(r for r in rows if r.fqn == FQN_A)
        assert row.hook_count == 2
        assert sum(row.render.values()) == 1
        assert row.unreportable_hook_count == 1, (
            "the day-3 delivery predates every report this tenant has ever made"
        )
        assert row.hook_count - row.unreportable_hook_count - sum(
            row.render.values(),
        ) == 0, "nothing here was owed an answer and did not get one"

    @pytest.mark.asyncio
    async def test_control_a_gap_after_the_first_report_is_still_unreported(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The positive control: a REAL loss must survive the fix.

        Same shape as above plus one delivery on the reporting day that no report
        covers. If the watermark swallowed genuine gaps the instrument would have
        stopped being able to say "a report was owed", which is the failure this
        change would otherwise trade the old one for.
        """
        now = datetime.now(UTC)
        old, fresh = now - timedelta(days=3), now
        await _insert_hook_delivery(
            migrated_engine, event_id=900_001, occurred_at=old, fqns=[FQN_A],
        )
        # Both fresh deliveries went to a client that DID report that day, so the one it did
        # not account for was owed an answer. A silent client would be the other axis.
        await _insert_hook_delivery(
            migrated_engine, event_id=900_002, occurred_at=fresh, fqns=[FQN_A],
            session_id="client-1",
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_003, occurred_at=fresh, fqns=[FQN_A],
            session_id="client-1",
        )
        await _insert_render_report(
            migrated_engine, event_id=900_004, occurred_at=fresh, quoted=[FQN_A],
            session_id="client-1",
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        rows = (await repo.list_knowledge_access(limit=10)).rows

        row = next(r for r in rows if r.fqn == FQN_A)
        assert row.hook_count == 3
        assert row.unreportable_hook_count == 1
        assert row.render["quoted"] == 1
        assert row.hook_count - row.unreportable_hook_count - sum(
            row.render.values(),
        ) == 1, "one delivery on the reporting day was owed an answer and got none"

    @pytest.mark.asyncio
    async def test_after_the_watermark_only_a_silent_client_is_unreportable(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The second axis, through the SQL that combines it with the first.

        Both deliveries land after this tenant's first report and neither is answered. One
        went to the client that reported that day — a working reporter that skipped it, which
        is a loss. The other went to a client that said nothing all day, which could not have
        answered, and the CASE in `list_knowledge_access` has to file it there. The unit fold
        test counts the column; only a real database runs the CASE.
        """
        now = datetime.now(UTC)
        await _insert_render_report(
            migrated_engine, event_id=900_001, occurred_at=now,
            whole=[FQN_B], session_id="speaker",
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_002, occurred_at=now, fqns=[FQN_A],
            session_id="speaker",
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_003, occurred_at=now, fqns=[FQN_A],
            session_id="mute",
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        rows = (await repo.list_knowledge_access(limit=10)).rows

        row = next(r for r in rows if r.fqn == FQN_A)
        assert row.hook_count == 2
        assert row.silent_client_hook_count == 1
        assert row.unreportable_hook_count == 1, "the mute client could not have answered"
        assert row.hook_count - row.unreportable_hook_count - sum(
            row.render.values(),
        ) == 1, "the speaker's skipped delivery is the one loss"

    @pytest.mark.asyncio
    async def test_with_no_report_ever_every_hook_delivery_is_unreportable(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The state every install is in until its first reporting client renders.

        There is no watermark to compare against, and the honest reading of that is
        not "the reports are all missing" — it is that nothing could have reported.
        The tool half is the control inside the fixture: it is a different channel
        and never enters this bucket, so a sum over the wrong column would show.
        """
        now = datetime.now(UTC)
        await _insert_hook_delivery(
            migrated_engine, event_id=900_001, occurred_at=now, fqns=[FQN_A],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_002,
            occurred_at=now - timedelta(days=1), fqns=[FQN_A],
        )
        await _insert_delivery(
            migrated_engine, event_id=900_003, started_at=now, fqns=[FQN_A],
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        rows = (await repo.list_knowledge_access(limit=10)).rows

        row = next(r for r in rows if r.fqn == FQN_A)
        assert row.hook_count == 2
        assert row.tool_count == 1
        assert sum(row.render.values()) == 0
        assert row.unreportable_hook_count == 2, (
            "no client has ever reported here, so nothing sent could be accounted for"
        )

    @pytest.mark.asyncio
    async def test_a_neighbouring_tenant_s_report_does_not_move_this_watermark(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The watermark is a fact about ONE tenant's fleet.

        Read globally it would inherit the earliest reporting client on the install,
        and every quieter tenant's pre-rollout deliveries would read as lost reports
        — the direction this must not err in. The neighbour reports five days before
        this tenant's oldest delivery, so a global `MIN(day)` scores that delivery
        reportable and the residual as loss; a company-scoped one does not.

        The day-3 delivery names no session. A named one that never reported would be
        unreportable through the SILENT axis under either watermark, and this case would
        pass over a global `MIN(day)` without noticing it.
        """
        now = datetime.now(UTC)
        mine, neighbour = str(uuid4()), str(uuid4())
        await _insert_render_report(
            migrated_engine, event_id=900_001,
            occurred_at=now - timedelta(days=5), company_id=neighbour,
            whole=[FQN_B],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_002,
            occurred_at=now - timedelta(days=3), company_id=mine, fqns=[FQN_A],
            session_id="",
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_003, occurred_at=now,
            company_id=mine, fqns=[FQN_A], session_id="client-1",
        )
        await _insert_render_report(
            migrated_engine, event_id=900_004, occurred_at=now,
            company_id=mine, named=[FQN_A], session_id="client-1",
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        rows = (await repo.list_knowledge_access(company_id=mine, limit=10)).rows

        row = next(r for r in rows if r.fqn == FQN_A)
        assert row.hook_count == 2
        assert row.unreportable_hook_count == 1, (
            "the neighbour's earlier report says nothing about when THIS tenant's "
            "clients started answering"
        )

    @pytest.mark.asyncio
    async def test_a_project_filter_narrows_the_rows_and_not_the_watermark(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The declared direction of error, asserted rather than assumed.

        A project-scoped watermark would land at the first report of THAT project
        and file every older delivery under "nobody could have answered" — hiding
        loss. Company scope errs the other way: a project whose deliveries predate
        its own first report, on a tenant already reporting elsewhere, counts them
        as reportable and over-states the loss. That is the safe direction, and it
        is only a decision if something can tell the two apart.

        Since the silent axis, it can only be told apart where that axis abstains: a
        delivery from a session that never reported is unreportable under either scope.
        The delivery here names no session, so the watermark alone decides.
        """
        now = datetime.now(UTC)
        company = str(uuid4())
        other_project = f"{_P2}::knowledge/decision/h0011223344556677"
        await _insert_render_report(
            migrated_engine, event_id=900_001,
            occurred_at=now - timedelta(days=5), company_id=company,
            whole=[other_project],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=900_002,
            occurred_at=now - timedelta(days=3), company_id=company, fqns=[FQN_A],
            session_id="",
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        report = await repo.list_knowledge_access(
            company_id=company, project_id=_P1, limit=10,
        )
        rows = report.rows

        assert [r.fqn for r in rows] == [FQN_A], "the project filter still filters"
        row = rows[0]
        assert row.unreportable_hook_count == 0, (
            "this tenant was already reporting when the delivery went out, so it "
            "counts as an answer that was owed — over-stating loss, never hiding it"
        )
        assert row.hook_count - sum(row.render.values()) == 1


class TestTheWatermarkSaysWhetherItExistsAtAll:
    """A tenant nobody ever reported for must not read as a tenant with no loss.

    `unreportable_hook_count` is derived from a watermark — `MIN(day)` over the days
    carrying any render tier — and a watermark derived from the very signal whose
    absence it measures cannot, on its own, separate two opposite states:

        a client existed and every report was lost   the sickest tenant
        no reporting client has ever existed         a tenant with nothing to say

    Both put every delivery in the unreportable bucket and leave a residual of zero,
    so the sickest install renders as the healthiest — the exact shape
    `unreportable_hook_count` was added to remove, reappearing one layer up.

    It cannot be fixed by guessing from the rows. `tool_count > 0` on a pre-watermark
    day is the tempting discriminator and it is wrong here: measured on this install
    2026-09-09, all 24 recorded days carry tool calls while the render-report producer
    only began existing days ago, so it would relabel all 46 365 deliveries as loss —
    the original defect with its sign flipped.

    The honest answer is to carry whether the watermark EXISTS, the way
    `collecting_since` already carries whether the aggregate has ever reconciled, and
    let the reader say the true thing instead of inferring a false one.
    """

    @pytest.mark.asyncio
    async def test_a_tenant_that_never_reported_says_so_rather_than_naming_a_day(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """No render report has ever arrived, so there is no first reporting day.

        This is the live state of this installation, not a hypothetical: measured
        2026-09-09, `MIN(day)` over the tier columns is NULL across the whole
        aggregate while 46 365 hook deliveries sit in it.
        """
        now = datetime.now(UTC)
        await _insert_hook_delivery(
            migrated_engine, event_id=901_001, occurred_at=now, fqns=[FQN_A],
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        report = await repo.list_knowledge_access(limit=10)

        assert report.reports_since is None, (
            "no client has ever reported here, so naming a first reporting day "
            "would invent the very evidence this field exists to report missing"
        )
        row = next(r for r in report.rows if r.fqn == FQN_A)
        assert row.unreportable_hook_count == 1

    @pytest.mark.asyncio
    async def test_a_tenant_that_has_reported_carries_the_day_it_started(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The positive control: the field must be able to hold a day, not only None.

        Without this the previous case passes against a field hard-wired to None,
        which is the same defect it is meant to catch.
        """
        now = datetime.now(UTC)
        first = (now - timedelta(days=2)).date()
        await _insert_hook_delivery(
            migrated_engine, event_id=901_002,
            occurred_at=now - timedelta(days=2), fqns=[FQN_A],
        )
        await _insert_render_report(
            migrated_engine, event_id=901_003,
            occurred_at=now - timedelta(days=2), whole=[FQN_A],
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        report = await repo.list_knowledge_access(limit=10)

        assert report.reports_since == first, (
            "the watermark is the day the tenant's first render report landed"
        )

    @pytest.mark.asyncio
    async def test_the_watermark_belongs_to_the_company_and_not_the_project(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Scoped like the bucket it explains, or the two would disagree on screen.

        A project filter narrows the rows; it must not narrow the watermark, because
        a project-scoped one lands late and hides loss. Reported alongside the rows
        so a reader can check the arithmetic instead of trusting it.
        """
        now = datetime.now(UTC)
        company = str(uuid4())
        elsewhere = f"{_P2}::knowledge/decision/h0011223344556677"
        reported_on = (now - timedelta(days=5)).date()
        await _insert_render_report(
            migrated_engine, event_id=901_004,
            occurred_at=now - timedelta(days=5), company_id=company,
            whole=[elsewhere],
        )
        await _insert_hook_delivery(
            migrated_engine, event_id=901_005,
            occurred_at=now - timedelta(days=3), company_id=company, fqns=[FQN_A],
        )

        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()
        report = await repo.list_knowledge_access(

            company_id=company, project_id=_P1, limit=10,
        )

        assert [r.fqn for r in report.rows] == [FQN_A], "the project filter filters"
        assert report.reports_since == reported_on, (
            "the tenant was already reporting, on a project this listing excludes"
        )


class TestTheWindowNarrowsTheChannelsAndNotTheLifetime:
    """KR-9: ``window_days`` reads the per-channel sums of the last N UTC days only.

    The knowledge-review queue orders its requests by how often the hook showed an entry whole in the
    last fourteen days (`orchestrator_service.activities.claim_review_sweep._deliveries`). Before the
    window existed every channel sum was LIFETIME, so an entry read a hundred times a year ago outranked
    one read every day this week. `access_count` and `last_at` stay lifetime: a reader compares
    `access_count` with the sum of `days` to see that a window is partial.

    The world: FQN_A shown whole today, yesterday and the day before, and named once by a tool five
    days ago; FQN_B handed out four times five days ago and once today. A window of two days is today
    and yesterday — the day before is its first day outside, which is what catches a window one day
    too wide. In it A was shown twice and B once, so A comes first — and B leads on its lifetime
    count, so a read that ranked by lifetime and only then cut to the window would answer B first
    under ``limit=1``.
    """

    async def _world(self, engine: AsyncEngine) -> datetime:
        now = datetime.now(UTC)
        event = 920_000
        for offset in (0, 1, 2):
            at = now - timedelta(days=offset)
            event += 10
            session = f"client-a-{offset}"
            await _insert_hook_delivery(
                engine, event_id=event + 1, occurred_at=at, fqns=[FQN_A], session_id=session,
            )
            await _insert_render_report(
                engine, event_id=event + 2, occurred_at=at, whole=[FQN_A], session_id=session,
            )
        await _insert_delivery(
            engine, event_id=event + 3, started_at=now - timedelta(days=5), fqns=[FQN_A],
            tool_name="list_knowledge",
        )
        for n in range(4):
            await _insert_hook_delivery(
                engine, event_id=event + 10 + n, occurred_at=now - timedelta(days=5), fqns=[FQN_B],
            )
        await _insert_hook_delivery(
            engine, event_id=event + 20, occurred_at=now, fqns=[FQN_B],
        )
        await _repo(engine).rollup_knowledge_access()
        return now

    @pytest.mark.asyncio
    async def test_the_channels_are_summed_over_the_window(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        await self._world(migrated_engine)

        rows = (await _repo(migrated_engine).list_knowledge_access(limit=10, window_days=2)).rows

        a = next(r for r in rows if r.fqn == FQN_A)
        assert a.render["whole"] == 2, "shown whole today and yesterday; the day before is outside"
        assert a.hook_count == 2
        assert a.tool_count == 0, "the tool named it five days ago, outside the window"
        assert a.unreportable_hook_count + sum(a.render.values()) <= a.hook_count, (
            "the parts of hook_count are read over the same window, or the residual goes negative"
        )
        assert a.access_count == 4, "access_count stays the lifetime total: 3 hook + 1 tool"

    @pytest.mark.asyncio
    async def test_control_without_a_window_the_channels_are_lifetime(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        await self._world(migrated_engine)

        rows = (await _repo(migrated_engine).list_knowledge_access(limit=10)).rows

        a = next(r for r in rows if r.fqn == FQN_A)
        assert (a.render["whole"], a.hook_count, a.tool_count, a.access_count) == (3, 3, 1, 4)

    @pytest.mark.asyncio
    async def test_the_rows_are_the_window_s_most_delivered(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """`limit` cuts the window's ranking, not the lifetime one: past `MAX_ACCESS_ROWS` an entry
        reads 0, and that cut must fall on what was delivered in the window."""
        await self._world(migrated_engine)
        repo = _repo(migrated_engine)

        windowed = (await repo.list_knowledge_access(limit=1, window_days=2)).rows
        lifetime = (await repo.list_knowledge_access(limit=1)).rows

        assert [r.fqn for r in windowed] == [FQN_A], "A was delivered twice in the window, B once"
        assert [r.fqn for r in lifetime] == [FQN_B], "the control: B leads on its lifetime count"

    @pytest.mark.asyncio
    async def test_an_entry_with_nothing_in_the_window_is_not_a_row(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = await self._world(migrated_engine)
        old = f"{_P1}::knowledge/note/h00000000000000aa"
        await _insert_hook_delivery(
            migrated_engine, event_id=929_001, occurred_at=now - timedelta(days=9), fqns=[old],
        )
        repo = _repo(migrated_engine)
        await repo.rollup_knowledge_access()

        windowed = {r.fqn for r in (await repo.list_knowledge_access(limit=10, window_days=2)).rows}
        lifetime = {r.fqn for r in (await repo.list_knowledge_access(limit=10)).rows}

        assert old not in windowed
        assert old in lifetime, "the control: the row exists, the window leaves it out"

    @pytest.mark.asyncio
    async def test_the_days_narrow_to_the_window_too(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        now = await self._world(migrated_engine)

        rows = (
            await _repo(migrated_engine).list_knowledge_access(limit=10, include_days=True, window_days=2)
        ).rows

        a = next(r for r in rows if r.fqn == FQN_A)
        assert [d.day for d in a.days] == [(now - timedelta(days=1)).date(), now.date()]


# ---------------------------------------------------------------------------
# KR-50: the limit is spent on knowledge addresses, and the rest is counted whole
# ---------------------------------------------------------------------------

#: A project id in the shape the product writes — `safe_identifier` keeps a 36-character id and
#: refuses anything else, so an address with a shorter one is not a knowledge address by the
#: address grammar and must not stand in for one here.
KR50_PROJECT = "a1000000-0000-4000-8000-000000000001"
KR50_OTHER_PROJECT = "12e860e7-5b33-4bdf-969b-978719d3c8af"


async def _plant(
    engine: AsyncEngine, rows: list[tuple[str, int]], *, day: datetime | None = None,
) -> None:
    """Aggregate rows written straight into `knowledge_access_daily`: `(address, reads)`, one day each.

    Straight in rather than through the reconcile: what is under test is the READ — which addresses
    the limit is spent on and what the rest is counted as — and the reconcile copies an address as it
    was delivered, so planting it is the same row with less to read."""
    at = day or datetime.now(UTC)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                INSERT INTO knowledge_access_daily (day, company_id, fqn, tool_count, hook_count, last_at)
                VALUES (CAST(:day AS date), NULL, :fqn, :reads, 0, :at)
                """,
            ),
            [{"day": at.date(), "fqn": fqn, "reads": reads, "at": at} for fqn, reads in rows],
        )


def _addresses(kind_path: str, count: int, reads: int, *, project: str = KR50_PROJECT) -> list[tuple[str, int]]:
    """`count` stored addresses of one kind, the n-th read `reads + n` times — distinct counts, so an
    order the read gets wrong shows."""
    return [(f"{project}::{kind_path}/h{n:016x}", reads + n) for n in range(count)]


class TestTheLimitIsSpentOnKnowledge:
    """KR-50: the panel asks for 8 and got 0 knowledge rows on ai_council.

    Measured on the stand 2026-11-17: the limit went to the aggregate BEFORE anything told knowledge
    from the rest, and a project's conventions — delivered on every turn — took all eight places
    (49 705 reads); with 100 places 79 were knowledge. So the world here is the same shape: more
    conventions than the limit, each read more than any entry, and a few entity addresses beside them.
    """

    LIMIT = 8

    async def _world(self, engine: AsyncEngine) -> dict[str, list[tuple[str, int]]]:
        world = {
            "conventions": _addresses("convention", self.LIMIT + 4, 1_000),
            "entries": _addresses("knowledge/note", self.LIMIT + 5, 10),
            "entities": _addresses("python_class", 2, 1),
        }
        await _plant(engine, [row for rows in world.values() for row in rows])
        # The control for the project filter: another project's rules and entries, read the most of all.
        await _plant(engine, _addresses("convention", 3, 9_000, project=KR50_OTHER_PROJECT))
        await _plant(engine, _addresses("knowledge/note", 3, 8_000, project=KR50_OTHER_PROJECT))
        return world

    @pytest.mark.asyncio
    async def test_a_limit_of_n_answers_the_n_most_read_entries(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        world = await self._world(migrated_engine)

        rows = (
            await _repo(migrated_engine).list_knowledge_access(project_id=KR50_PROJECT, limit=self.LIMIT)
        ).rows

        most_read = sorted(world["entries"], key=lambda row: -row[1])[: self.LIMIT]
        assert [row.fqn for row in rows] == [fqn for fqn, _ in most_read], (
            "the limit was spent before knowledge was told from the rest: "
            f"{[row.fqn.split('::')[1].split('/')[0] for row in rows]}"
        )

    @pytest.mark.asyncio
    async def test_the_rest_is_counted_over_the_whole_read_and_not_over_the_first_n(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        world = await self._world(migrated_engine)
        rest = world["conventions"] + world["entities"]
        repo = _repo(migrated_engine)

        counted = {}
        for limit in (self.LIMIT, 1, 0):
            report = await repo.list_knowledge_access(project_id=KR50_PROJECT, limit=limit)
            counted[limit] = (report.not_knowledge_count, report.not_knowledge_access_count)

        assert set(counted.values()) == {(len(rest), sum(reads for _, reads in rest))}, counted

    @pytest.mark.asyncio
    async def test_a_window_counts_the_rest_delivered_inside_it(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The same rows as the listing — a window keeps only addresses delivered in it, so the count
        of the rest obeys it too. Its reads stay LIFETIME, like `access_count` on a listed row."""
        now = datetime.now(UTC)
        recent = (f"{KR50_PROJECT}::convention/h00000000000000r1", 5)
        old = (f"{KR50_PROJECT}::convention/h00000000000000o1", 7)
        await _plant(migrated_engine, [recent, old], day=now - timedelta(days=9))
        await _plant(migrated_engine, [recent], day=now)
        repo = _repo(migrated_engine)

        windowed = await repo.list_knowledge_access(project_id=KR50_PROJECT, limit=8, window_days=2)
        lifetime = await repo.list_knowledge_access(project_id=KR50_PROJECT, limit=8)

        assert (windowed.not_knowledge_count, windowed.not_knowledge_access_count) == (1, 10)
        assert (lifetime.not_knowledge_count, lifetime.not_knowledge_access_count) == (2, 17), (
            "the control: the old convention exists, the window leaves it out"
        )


class TestTheKindIsReadByOneRule:
    """KR-50, decided 3: the SQL condition and `identifier_kind` are built from one address grammar.

    Two copies of the rule drift silently, and the drift here has a direction: an address the SQL
    calls knowledge and the rejoin does not lands in the rejoin's own `not_knowledge` bucket and is
    counted on top of the telemetry's; one the SQL leaves out and the rejoin would have resolved
    vanishes from the panel. So the condition the READ applies is judged, through the read itself,
    against `identifier_kind` over a corpus that has every kind and every trap a looser condition
    — a LIKE on the kind segment, a prefix, a split on `::` — answers differently on.
    """

    @staticmethod
    def _corpus() -> list[str]:
        from ai_council_shared.telemetry.identifiers import safe_identifier

        pid = KR50_PROJECT
        stored = [
            safe_identifier(f"{pid}::knowledge/decision/9e1b2c"),
            safe_identifier(f"{pid}::knowledge/note/adding-a-new-mcp-tool"),
            safe_identifier(f"{pid}::knowledge/changelog/x"),
            safe_identifier(f"{pid}::convention/never-truncate-a-convention"),
            safe_identifier(f"{pid}::convention/must/a-typed-convention"),
            # Code entities as the identifier rule stored them before KR-53 refused them: the kind kept,
            # the tail hashed. Such rows are still what an install holds until migration 025 runs.
            f"{pid}::python_class/h4f2a9c1d0b7e6358",
            f"{pid}::file/h0c1d2e3f4a5b6978",
        ]
        traps = [
            f"{pid}::knowledge/hflat0000000001",          # knowledge with no type segment: knowledge
            f"{pid.upper()}::knowledge/note/h00000000000001",  # upper-case hex id: knowledge
            f"{pid}::knowledge/",                          # nothing after the kind
            f"{pid[:-1]}::knowledge/note/h00000000000002",  # 35-character id
            f"x{pid}::knowledge/note/h00000000000003",      # 37-character id
            "p1::knowledge/note/h00000000000004",           # the shape old fixtures used
            f"{pid}::knowledgebase/note/h00000000000005",   # a kind that only starts with it
            f"{pid}::knowledge_x/note/h00000000000006",
            f"{pid}::Knowledge/note/h00000000000007",       # upper-case kind
            f"{pid}:knowledge/note/h00000000000008",        # one colon
            f"{pid}::knowledge/note/h0000000000\nh0009",    # a newline inside
            f"{pid}::knowledge/note/h00000000000010\n",     # a newline at the end
            f" {pid}::knowledge/note/h00000000000011",      # a space in front
        ]
        return stored + traps

    @pytest.mark.asyncio
    async def test_the_read_lists_exactly_what_identifier_kind_calls_knowledge(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        from ai_council_shared.telemetry.identifiers import identifier_kind

        corpus = self._corpus()
        await _plant(migrated_engine, [(address, 1) for address in corpus])

        report = await _repo(migrated_engine).list_knowledge_access(limit=0)

        expected = {address for address in corpus if identifier_kind(address) == "knowledge"}
        listed = {row.fqn for row in report.rows}
        assert listed == expected, (
            f"the read and identifier_kind disagree — listed only: {sorted(listed - expected)!r}, "
            f"knowledge to identifier_kind only: {sorted(expected - listed)!r}"
        )
        assert report.not_knowledge_count == len(corpus) - len(expected)

    def test_the_corpus_has_both_sides_and_its_traps(self) -> None:
        """The control: a corpus of one kind would make the comparison pass by agreeing on everything."""
        from ai_council_shared.telemetry.identifiers import identifier_kind

        kinds = [identifier_kind(address) for address in self._corpus()]
        assert kinds.count("knowledge") == 5, kinds
        assert {"convention", "python_class", "file", ""} <= set(kinds), kinds
        assert kinds.count("") == 9, kinds


class TestAtTenTimesTheLargestProject:
    """The read groups every address of the project, so its work grows with them (convention: a path
    whose volume grows with the project is tested at ten times the largest measured volume).

    `ACCESS_ADDRESSES_OF_ONE_PROJECT` × `HEADROOM` addresses in the measured shape — one in forty not
    knowledge and read the most, 17 rows each. Two things are held: the limit still answers knowledge
    at that size, and the number of statements one answer sends to the aggregate does not grow with
    the addresses — the rest is counted in the same pass, not per address.

    The ceiling is absolute and wide (the read took 1.2 s at this size before KR-50), but not decorative:
    the first cut judged the kind with a bounded repeat on every ROW and in a second statement, and took
    19 s here — PostgreSQL spends ~30 µs a row on `{36}`.
    """

    ROWS_PER_ADDRESS = 17

    async def _world(self, engine: AsyncEngine, addresses: int) -> int:
        rest = max(1, addresses // 40)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO knowledge_access_daily (day, company_id, fqn, tool_count, hook_count, last_at)
                    SELECT current_date - d.n, NULL,
                           CASE WHEN a.n <= :rest
                                THEN :pid || '::convention/h' || lpad(to_hex(a.n), 16, '0')
                                ELSE :pid || '::knowledge/note/h' || lpad(to_hex(a.n), 16, '0') END,
                           CASE WHEN a.n <= :rest THEN 50 ELSE 1 + a.n % 7 END, 0, now()
                    FROM generate_series(1, :addresses) AS a(n), generate_series(0, :days - 1) AS d(n)
                    """,
                ),
                {"pid": KR50_PROJECT, "rest": rest, "addresses": addresses, "days": self.ROWS_PER_ADDRESS},
            )
            await conn.execute(text("ANALYZE knowledge_access_daily"))
        return rest

    @staticmethod
    def _statements_to_the_aggregate(engine: AsyncEngine) -> list[str]:
        from sqlalchemy import event

        sent: list[str] = []

        def _record(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            if "knowledge_access_daily" in statement:
                sent.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _record)
        return sent

    @pytest.mark.asyncio
    async def test_the_limit_answers_entries_in_a_constant_number_of_statements(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        from tests.scale_profile import ACCESS_ADDRESSES_OF_ONE_PROJECT, HEADROOM

        addresses = ACCESS_ADDRESSES_OF_ONE_PROJECT * HEADROOM
        repo = _repo(migrated_engine)
        sent = self._statements_to_the_aggregate(migrated_engine)

        small_rest = await self._world(migrated_engine, 40)
        await repo.list_knowledge_access(project_id=KR50_PROJECT, limit=8)
        small = len(sent)
        async with migrated_engine.begin() as conn:
            await conn.execute(text("DELETE FROM knowledge_access_daily"))
        sent.clear()

        rest = await self._world(migrated_engine, addresses)
        started = datetime.now(UTC)
        report = await repo.list_knowledge_access(project_id=KR50_PROJECT, limit=8)
        took = (datetime.now(UTC) - started).total_seconds()
        rows = addresses * self.ROWS_PER_ADDRESS
        print(f"\n{addresses} addresses, {rows} rows: {took:.2f} s, {len(sent)} statements")

        assert small_rest == 1
        assert [row.fqn.split("::")[1].split("/")[0] for row in report.rows] == ["knowledge"] * 8
        assert (report.not_knowledge_count, report.not_knowledge_access_count) == (
            rest, rest * 50 * self.ROWS_PER_ADDRESS,
        )
        assert len(sent) == small, (
            f"one answer sent {small} statements to the aggregate over 40 addresses and {len(sent)} "
            f"over {addresses} — the read issues work per address"
        )
        assert took < 8, f"{took:.1f} s at ten times the largest project"


class TestAddressesTelemetryMayNotHoldAreDropped:
    """KR-53, decided 4: migration 025 drops every stored address the identifier rule now refuses.

    Before KR-53 the rule kept any `<pid>::<kind>/…` address, so a code entity whose project prefix reached
    a tool answer was stored with a hashed tail — on the stand 17 of them, in the aggregate AND in the raw
    `mcp_tool_call.delivered_knowledge` it is rebuilt from. Deleting the aggregate rows alone would be undone
    by the next reconcile of their day, so the purge cleans raw events too and clears those days'
    fingerprints, and its condition is the address grammar itself: a row goes only when the grammar names
    its address neither knowledge nor a convention.

    The corpus carries the traps a looser condition answers differently on: a 35-character project id and a
    code entity whose TAIL contains `::knowledge/` both survive `LIKE '%::knowledge/%'`, and the conventions
    (flat and typed) are what a condition narrowed to knowledge would delete.
    """

    KEEP = [
        f"{_P1}::knowledge/decision/habcdef0123456789",
        f"{_P1}::convention/h0011223344556677",
        f"{_P1}::convention/must/h8899aabbccddeeff",
    ]
    DROP = [
        f"{_P1}::python_class/h4f2a9c1d0b7e6358",
        f"{_P1}::java_function/h0c1d2e3f4a5b6978",
        f"{_P1}::file/h1234567890abcdef",
        f"{_P1[:-1]}::knowledge/note/h0000000000000002",
        f"{_P1}::python_class/a.b::knowledge/note/x",
    ]

    @staticmethod
    async def _hook_event(
        engine: AsyncEngine, *, event_id: int, at: datetime, kind: str, payload: dict[str, str],
    ) -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO client_hook_event (id, occurred_at, session_id, event_type, payload) "
                    "VALUES (:id, :at, :session, :kind, CAST(:payload AS jsonb))",
                ),
                {
                    "id": event_id, "at": at, "session": f"purge-{event_id}", "kind": kind,
                    "payload": _json_object(payload),
                },
            )

    async def _plant(self, url: str) -> datetime:
        """The pre-KR-53 state: raw events carrying both kinds of address, the aggregate folded from them."""
        await TestTheMigrationCarriesWhatRawCannotExplain._upgrade_to(url, "024")  # noqa: SLF001
        engine = create_async_engine(url, echo=False)
        mixed_day = datetime.now(UTC) - timedelta(days=2)
        try:
            await _insert_delivery(engine, event_id=953_001, started_at=mixed_day, fqns=self.KEEP + self.DROP)
            await _insert_delivery(engine, event_id=953_002, started_at=mixed_day, fqns=self.DROP[:2])
            await _insert_delivery(
                engine, event_id=953_003, started_at=mixed_day - timedelta(days=1), fqns=self.KEEP[:1],
            )
            await self._hook_event(
                engine, event_id=953_101, at=mixed_day, kind="knowledge_delivered",
                payload={
                    "delivered": ",".join([self.KEEP[0], self.DROP[0], self.KEEP[1]]),
                    "kinds": "knowledge,knowledge,convention",
                    "addressed": self.DROP[0],
                },
            )
            await self._hook_event(
                engine, event_id=953_102, at=mixed_day, kind="knowledge_rendered",
                payload={"whole": f"{self.KEEP[0]},{self.DROP[1]}", "named": self.DROP[2], "delivery_id": "d1"},
            )
            # The schema at 024 is the schema at head (025 changes data only), so this is the reconcile the
            # old code ran: it folds the refused addresses into the aggregate like any other.
            await _repo(engine).rollup_knowledge_access()
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO knowledge_access_daily (day, fqn, tool_count, hook_count, last_at, carryover) "
                        "VALUES (:day, :fqn, 3, 0, :at, true)",
                    ),
                    {"day": (mixed_day - timedelta(days=500)).date(), "fqn": self.DROP[0], "at": mixed_day},
                )
        finally:
            await engine.dispose()
        return mixed_day

    @staticmethod
    async def _rows(engine: AsyncEngine) -> dict[str, list[tuple]]:
        by_fqn: dict[str, list[tuple]] = {}
        for row in await _snapshot(engine):
            by_fqn.setdefault(row[2], []).append(row)
        return by_fqn

    @pytest.mark.asyncio
    async def test_the_migration_drops_them_everywhere_and_touches_no_knowledge_or_rule(
        self, telemetry_db_url: str,
    ) -> None:
        mixed_day = await self._plant(telemetry_db_url)
        engine = create_async_engine(telemetry_db_url, echo=False)
        try:
            before = await self._rows(engine)
            assert set(self.DROP) <= set(before), "the fixture never put the refused addresses in the aggregate"
            assert set(self.KEEP) <= set(before)

            await TestTheMigrationCarriesWhatRawCannotExplain._upgrade_to(telemetry_db_url, "025")  # noqa: SLF001

            after = await self._rows(engine)
            assert not set(self.DROP) & set(after), f"left in the aggregate: {sorted(set(self.DROP) & set(after))}"
            assert {fqn: after[fqn] for fqn in self.KEEP} == {fqn: before[fqn] for fqn in self.KEEP}, (
                "a knowledge or rule row changed"
            )
            async with engine.connect() as conn:
                raw = {
                    row.id: row.delivered_knowledge
                    for row in await conn.execute(
                        text("SELECT id, delivered_knowledge FROM mcp_tool_call WHERE id BETWEEN 953001 AND 953003"),
                    )
                }
                hooks = {
                    row.id: row.payload
                    for row in await conn.execute(
                        text("SELECT id, payload FROM client_hook_event WHERE id BETWEEN 953101 AND 953102"),
                    )
                }
                fingerprint = (await conn.execute(
                    text("SELECT count(*) FROM knowledge_access_day WHERE day = :day"), {"day": mixed_day.date()},
                )).scalar_one()
            assert raw == {953_001: self.KEEP, 953_002: [], 953_003: self.KEEP[:1]}
            assert hooks[953_101] == {
                "delivered": f"{self.KEEP[0]},{self.KEEP[1]}", "kinds": "knowledge,convention", "addressed": "",
            }, "the kinds list must lose the same positions as the delivered list"
            assert hooks[953_102] == {"whole": self.KEEP[0], "named": "", "delivery_id": "d1"}
            assert fingerprint == 0, "a day whose raw rows were rewritten must be reconciled again"

            # The reconcile rebuilds the rewritten day from raw, and finds nothing to bring back.
            await _repo(engine).rollup_knowledge_access()
            await _repo(engine).rollup_knowledge_access(horizon_days=3650)
            again = await self._rows(engine)
            assert not set(self.DROP) & set(again), f"the reconcile brought back {sorted(set(self.DROP) & set(again))}"
            assert {fqn: [r[3:5] for r in again[fqn]] for fqn in self.KEEP} == {
                fqn: [r[3:5] for r in before[fqn]] for fqn in self.KEEP
            }
        finally:
            await engine.dispose()
            await asyncio.to_thread(_downgrade, telemetry_db_url)

    @pytest.mark.asyncio
    async def test_a_second_pass_drops_nothing(self, telemetry_db_url: str) -> None:
        from ai_council_telemetry.storage.address_purge import PurgedAddresses, purge_unrecordable_addresses

        await self._plant(telemetry_db_url)
        engine = create_async_engine(telemetry_db_url, echo=False)
        try:
            async with engine.begin() as conn:
                first = await conn.run_sync(purge_unrecordable_addresses)
            async with engine.begin() as conn:
                second = await conn.run_sync(purge_unrecordable_addresses)
            assert first.aggregate_rows >= len(self.DROP) + 1, first  # + the carryover row
            assert (first.tool_calls, first.hook_values) == (2, 4), first
            assert second == PurgedAddresses(aggregate_rows=0, tool_calls=0, hook_values=0, day_fingerprints_cleared=0)
        finally:
            await engine.dispose()
            await asyncio.to_thread(_downgrade, telemetry_db_url)
