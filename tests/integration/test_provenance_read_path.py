"""The two AM-10.1 read paths, against a REAL PostgreSQL.

## Why these need a database

`select_cited_files` and `decide_link` are pure and unit-tested, so nothing in those tests can
reach the SQL — and the SQL is where this broke. Shipped once with
`func.distinct(col)` as a second select column, which Postgres answers with `syntax error at or
near "distinct"`. Every unit test stayed green, the gateway returned 500, the hook's `curl -sf`
failed silently, and the entry got `provenance_files: []` — indistinguishable from a session that
touched nothing. Caught only by looking at the container log during live verification.

So the seam under test here is the query itself: does it run at all, and does it return the rows
the policy is supposed to choose from.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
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

SESSION = "0e592346-dd6b-4739-8ab0-fe4d7cf3b6b4"
MCP_SESSION = "0a804ef52c1f4f3bbee818e9c327858f"
OTHER_MCP_SESSION = "ffffffffffffffffffffffffffffffff"
START = datetime(2026, 8, 14, 19, 25, 0, tzinfo=UTC)


def _alembic_config(url: str):  # noqa: ANN202
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_PATH))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.fixture()
def telemetry_db_url(postgres_container: PostgresContainer) -> str:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    return (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )


def _provision_month_of(url: str, moment: datetime) -> None:
    """Create the month partitions that hold ``moment`` in both partitioned tables.

    The migrations provision only the months around TODAY, and every timestamp here is
    fixed, so without this the seed stops fitting a partition once the calendar moves
    on. The name is the one ``ensure_monthly_partitions`` gives, so a month the
    migration already made is left as it is.
    """
    year, month = moment.year, moment.month
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    lower, upper = f"{year:04d}-{month:02d}-01", f"{next_year:04d}-{next_month:02d}-01"

    async def provision() -> None:
        from sqlalchemy import text

        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                for parent in ("client_hook_event", "mcp_tool_call"):
                    partition = f"{parent}_y{year:04d}m{month:02d}"
                    await conn.execute(
                        text(
                            f"CREATE TABLE IF NOT EXISTS {partition} PARTITION OF {parent} "  # noqa: S608
                            f"FOR VALUES FROM ('{lower}') TO ('{upper}')",
                        ),
                    )
        finally:
            await engine.dispose()

    asyncio.run(provision())


@pytest.fixture()
def migrated_engine(telemetry_db_url: str) -> Generator[AsyncEngine, None, None]:
    from alembic import command

    command.upgrade(_alembic_config(telemetry_db_url), "head")
    _provision_month_of(telemetry_db_url, START)
    engine = create_async_engine(telemetry_db_url, echo=False)
    yield engine
    command.downgrade(_alembic_config(telemetry_db_url), "base")


def _repo(engine: AsyncEngine):  # noqa: ANN202
    from ai_council_telemetry.storage.repository import TelemetryRepository

    return TelemetryRepository(async_sessionmaker(engine, expire_on_commit=False))


async def _seed(engine: AsyncEngine) -> None:
    """A session that read two files and edited two, plus one path outside the project."""
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO agent_session (session_id, client_name, started_at,"
                " last_activity_at) VALUES (:sid, 'claude-code', :start, :start)",
            ),
            {"sid": SESSION, "start": START},
        )
        rows = [
            ("file_read", "services/a.py", 1),
            ("file_read", "services/b.py", 2),
            # Same path twice: DISTINCT has to collapse it, and this is the row that made the
            # original `func.distinct` formulation look necessary.
            ("file_edit", "services/edited.py", 3),
            ("file_edit", "services/edited.py", 4),
            ("file_edit", "ui/src/thing.tsx", 5),
            # Outside the project root — the hook leaves these absolute, and git cannot use them.
            ("file_edit", "/home/someone/.claude/plans/x.md", 6),
        ]
        for event_type, path, minute in rows:
            await conn.execute(
                text(
                    "INSERT INTO client_hook_event (session_id, event_type, occurred_at,"
                    " payload) VALUES (:sid, :et, :at, CAST(:payload AS jsonb))",
                ),
                {
                    "sid": SESSION,
                    "et": event_type,
                    "at": START + timedelta(minutes=minute),
                    "payload": f'{{"file_path": "{path}"}}',
                },
            )


class TestSessionFileActivity:
    async def test_the_query_runs_and_returns_both_channels(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The regression guard: this exact call raised a Postgres syntax error in production."""
        await _seed(migrated_engine)
        edited, read = await _repo(migrated_engine).session_file_activity(
            session_id=SESSION, since=None, before=None,
        )
        assert sorted(read) == ["services/a.py", "services/b.py"]
        # Duplicates collapsed; the absolute path is still present here because dropping it is
        # the POLICY's job, and keeping the two responsibilities apart is what makes the policy
        # testable without a database.
        assert sorted(edited) == [
            "/home/someone/.claude/plans/x.md",
            "services/edited.py",
            "ui/src/thing.tsx",
        ]
        await migrated_engine.dispose()

    async def test_an_absent_since_falls_back_to_the_session_start(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """Not to *now*, which is what the generic timestamp converter would have given — and
        would have made every first-entry window empty."""
        await _seed(migrated_engine)
        edited, read = await _repo(migrated_engine).session_file_activity(
            session_id=SESSION, since=None, before=None,
        )
        assert edited and read
        await migrated_engine.dispose()

    async def test_the_window_excludes_earlier_work(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The whole point of "since the previous store_knowledge": entry two must not cite
        entry one's files."""
        await _seed(migrated_engine)
        edited, read = await _repo(migrated_engine).session_file_activity(
            session_id=SESSION,
            since=START + timedelta(minutes=4, seconds=30),
            before=None,
        )
        assert sorted(edited) == ["/home/someone/.claude/plans/x.md", "ui/src/thing.tsx"]
        assert read == []
        await migrated_engine.dispose()

    async def test_before_is_respected_so_the_window_cannot_drift(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        await _seed(migrated_engine)
        edited, _ = await _repo(migrated_engine).session_file_activity(
            session_id=SESSION, since=None, before=START + timedelta(minutes=3),
        )
        assert edited == ["services/edited.py"]
        await migrated_engine.dispose()

    async def test_an_unknown_session_is_empty_not_an_error(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The caller is a fire-and-forget hook: a missing session means "nothing to cite"."""
        edited, read = await _repo(migrated_engine).session_file_activity(
            session_id="never-existed", since=None, before=None,
        )
        assert edited == [] and read == []
        await migrated_engine.dispose()


class TestLinkClientSession:
    async def _tool_call(
        self, engine: AsyncEngine, session_id: str, at: datetime,
        tool: str = "store_knowledge",
    ) -> None:
        from sqlalchemy import text

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO mcp_tool_call (session_id, tool_name, started_at,"
                    " duration_ms, success) VALUES (:sid, :tool, :at, 5, true)",
                ),
                {"sid": session_id, "tool": tool, "at": at},
            )

    async def _known_before(self, engine: AsyncEngine, session_id: str, observed: datetime) -> None:
        """One call well before the link window: the candidate is a durable transport.

        Rule R1' (`knowledge/decision/f3662942…`) refuses a candidate seen only inside the
        window — a session seen exactly once is indistinguishable from a coincidence. Any tool
        counts, so this is deliberately not the tool being linked.
        """
        await self._tool_call(
            engine, session_id, observed - timedelta(minutes=10), tool="get_knowledge",
        )

    async def test_a_single_candidate_links_and_persists(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        from sqlalchemy import text

        observed = datetime(2026, 8, 14, 21, 8, 38, tzinfo=UTC)
        await self._known_before(migrated_engine, MCP_SESSION, observed)
        await self._tool_call(migrated_engine, MCP_SESSION, observed - timedelta(seconds=2))
        linked, mcp_id, reason = await _repo(migrated_engine).link_client_session(
            client_session_id=SESSION, tool_name="store_knowledge", observed_at=observed,
        )
        assert (linked, mcp_id, reason) == (True, MCP_SESSION, "")
        async with migrated_engine.begin() as conn:
            rows = (await conn.execute(text("SELECT * FROM session_link"))).all()
        assert len(rows) == 1
        await migrated_engine.dispose()

    async def test_a_candidate_seen_only_inside_the_window_is_not_linked(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """R1', against the query that answers it: `seen_before` is SQL, and only a real
        database says whether it finds the earlier call or misses it.

        Unique is not identical. Of the first 26 stored links, 9 named an MCP session that
        made exactly ONE call in its life against clients that worked for hours — every one a
        stranger that happened to be alone in the window. The refusal is not a denial: the
        client's next store retries with more evidence.
        """
        from sqlalchemy import text

        observed = datetime(2026, 8, 14, 21, 8, 38, tzinfo=UTC)
        await self._tool_call(migrated_engine, MCP_SESSION, observed - timedelta(seconds=2))
        linked, mcp_id, reason = await _repo(migrated_engine).link_client_session(
            client_session_id=SESSION, tool_name="store_knowledge", observed_at=observed,
        )
        assert (linked, mcp_id) == (False, "")
        assert "outside this window" in reason
        async with migrated_engine.begin() as conn:
            count = (await conn.execute(text("SELECT count(*) FROM session_link"))).scalar()
        assert count == 0
        await migrated_engine.dispose()

    async def test_re_observation_updates_rather_than_duplicates(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """A session that stores knowledge repeatedly must keep exactly one row."""
        from sqlalchemy import text

        observed = datetime(2026, 8, 14, 21, 8, 38, tzinfo=UTC)
        await self._known_before(migrated_engine, MCP_SESSION, observed)
        await self._tool_call(migrated_engine, MCP_SESSION, observed - timedelta(seconds=2))
        repo = _repo(migrated_engine)
        for _ in range(3):
            await repo.link_client_session(
                client_session_id=SESSION, tool_name="store_knowledge", observed_at=observed,
            )
        async with migrated_engine.begin() as conn:
            count = (await conn.execute(text("SELECT count(*) FROM session_link"))).scalar()
        assert count == 1
        await migrated_engine.dispose()

    async def test_two_concurrent_sessions_leave_no_link(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The refusal that matters. Several agents run side by side, and a wrong link would
        attribute one agent's edits to another agent's entries."""
        from sqlalchemy import text

        observed = datetime(2026, 8, 14, 21, 8, 38, tzinfo=UTC)
        await self._tool_call(migrated_engine, MCP_SESSION, observed - timedelta(seconds=2))
        await self._tool_call(
            migrated_engine, OTHER_MCP_SESSION, observed - timedelta(seconds=3),
        )
        linked, mcp_id, reason = await _repo(migrated_engine).link_client_session(
            client_session_id=SESSION, tool_name="store_knowledge", observed_at=observed,
        )
        assert linked is False
        assert mcp_id == ""
        assert "ambiguous" in reason.lower()
        async with migrated_engine.begin() as conn:
            count = (await conn.execute(text("SELECT count(*) FROM session_link"))).scalar()
        assert count == 0
        await migrated_engine.dispose()

    async def test_a_different_tool_is_not_evidence(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        observed = datetime(2026, 8, 14, 21, 8, 38, tzinfo=UTC)
        await self._tool_call(
            migrated_engine, MCP_SESSION, observed - timedelta(seconds=2),
            tool="list_knowledge",
        )
        linked, _, reason = await _repo(migrated_engine).link_client_session(
            client_session_id=SESSION, tool_name="store_knowledge", observed_at=observed,
        )
        assert linked is False
        assert reason
        await migrated_engine.dispose()


class TestTheTimelineIsWholeOnceLinked:
    async def test_either_id_returns_both_halves(
        self, migrated_engine: AsyncEngine,
    ) -> None:
        """The user-visible payoff. Before the link, asking for the MCP session showed tool
        calls with no file activity and asking for the client session showed the reverse.
        """
        from sqlalchemy import text

        observed = datetime(2026, 8, 14, 21, 8, 38, tzinfo=UTC)
        await _seed(migrated_engine)
        async with migrated_engine.begin() as conn:
            # The earlier call is what R1' asks of a candidate before it links; the second is
            # the co-observed one. Without the first there is no link and no timeline to join.
            for tool, at in (
                ("get_knowledge", observed - timedelta(minutes=10)),
                ("store_knowledge", observed - timedelta(seconds=2)),
            ):
                await conn.execute(
                    text(
                        "INSERT INTO mcp_tool_call (session_id, tool_name, started_at,"
                        " duration_ms, success) VALUES (:sid, :tool, :at, 5, true)",
                    ),
                    {"sid": MCP_SESSION, "tool": tool, "at": at},
                )
        repo = _repo(migrated_engine)
        linked, _, reason = await repo.link_client_session(
            client_session_id=SESSION, tool_name="store_knowledge", observed_at=observed,
        )
        assert linked, reason

        for asked_for in (SESSION, MCP_SESSION):
            # A page, not a list, since the feed is read a page at a time (ADR-205, amendment
            # 2026-10-15). This session is a handful of rows, so one page holds it whole.
            page = await repo.get_session_timeline(asked_for)
            kinds = {e.kind for e in page.entries}
            assert "tool_call" in kinds, f"no tool calls when asking for {asked_for}"
            assert "hook_event" in kinds, f"no hook events when asking for {asked_for}"
        await migrated_engine.dispose()
