"""On a real Postgres: what the vector index reconcile did is kept, per pass, where System Health reads it.

Three facts a person reading the report must be able to tell apart (ADR-191):

* the reconcile has never run — `reconciled` is false, never a zeroed pass that reads as "clean";
* the latest pass — which after the index converges removes nothing, hour after hour;
* the latest pass that REMOVED something — without it, an hour after 38 orphans went the page
  would say "0 removed" and nobody could learn that anything had ever been cleaned.

One row a pass, and only the two a reader needs survive the next one: the latest, and the latest
that removed something. Nothing reads an older pass, so nothing keeps it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.state.v1 import (
    GetVectorReconcileRequest,
    VectorReconcileCollection,
    VectorReconcilePass,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, VectorReconcile
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def world(
    postgres_container: PostgresContainer,
) -> AsyncGenerator[tuple[StateServiceImpl, StateRepository], None]:
    pg = postgres_container
    url = (
        f"postgresql+asyncpg://{pg.username}:{pg.password}@{pg.get_container_host_ip()}"
        f":{pg.get_exposed_port(5432)}/{pg.dbname}"
    )
    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
    try:
        yield StateServiceImpl(repo), repo
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


def _pass(at: int, *, removed: int = 0, failure: str = "") -> VectorReconcilePass:
    return VectorReconcilePass(
        started_at=at, finished_at=at + 40, interval_seconds=3600, failure=failure,
        collections=[
            VectorReconcileCollection(
                name="code_elements", scanned=341_085, removed_absent=removed, kept=341_085 - removed,
                removed_examples=[f"p::endpoint/e{i}" for i in range(min(removed, 3))],
            ),
            VectorReconcileCollection(name="architecture_insights", scanned=2_707, kept=2_707),
        ],
    )


async def test_a_reconcile_that_never_ran_is_not_a_clean_pass(
    world: tuple[StateServiceImpl, StateRepository],
) -> None:
    servicer, _ = world

    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())

    assert report.reconciled is False


async def test_the_latest_pass_and_the_latest_removal_are_both_kept(
    world: tuple[StateServiceImpl, StateRepository],
) -> None:
    servicer, _ = world
    await servicer.record_vector_reconcile(_pass(1_000, removed=38))
    await servicer.record_vector_reconcile(_pass(4_600))
    await servicer.record_vector_reconcile(_pass(8_200))

    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())

    assert report.reconciled
    assert report.latest.started_at == 8_200
    assert sum(c.removed_absent for c in report.latest.collections) == 0
    assert report.last_removal.started_at == 1_000
    [code, knowledge] = report.last_removal.collections
    assert (code.name, code.removed_absent, code.removed_examples) == (
        "code_elements", 38, ["p::endpoint/e0", "p::endpoint/e1", "p::endpoint/e2"],
    )
    assert (knowledge.name, knowledge.scanned) == ("architecture_insights", 2_707)


async def test_a_pass_that_never_removed_anything_has_no_last_removal(
    world: tuple[StateServiceImpl, StateRepository],
) -> None:
    servicer, _ = world
    await servicer.record_vector_reconcile(_pass(1_000, failure="code_elements: a page failed"))

    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())

    assert report.latest.failure == "code_elements: a page failed"
    assert report.last_removal.started_at == 0, "no pass removed anything: the field stays empty"


async def _rows(repo: StateRepository) -> int:
    async with repo._session_factory() as session:  # noqa: SLF001 — the row count is the claim
        return (await session.execute(select(func.count()).select_from(VectorReconcile))).scalar_one()


async def test_only_the_two_passes_a_reader_needs_are_kept(
    world: tuple[StateServiceImpl, StateRepository],
) -> None:
    servicer, repo = world
    await servicer.record_vector_reconcile(_pass(1_000, removed=38))
    for hour in range(1, 6):
        await servicer.record_vector_reconcile(_pass(1_000 + hour * 3_600))

    assert await _rows(repo) == 2, "the latest pass, and the latest that removed something"
    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())
    assert (report.latest.started_at, report.last_removal.started_at) == (1_000 + 5 * 3_600, 1_000)

    await servicer.record_vector_reconcile(_pass(1_000 + 6 * 3_600, removed=2))

    assert await _rows(repo) == 1, "the latest pass is itself the latest removal"
    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())
    assert report.latest.started_at == report.last_removal.started_at == 1_000 + 6 * 3_600


def test_migration_074_holds_what_the_repository_writes(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The table the migration makes is the one the repository writes: the passes above run on
    `Base.metadata.create_all`, which cannot tell a migration that drifted from its model."""
    import asyncio
    from pathlib import Path

    import state_service
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from state_service import config as state_config

    pg = postgres_container
    url = (
        f"postgresql+asyncpg://{pg.username}:{pg.password}@{pg.get_container_host_ip()}"
        f":{pg.get_exposed_port(5432)}/{pg.dbname}"
    )
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    # The migrations of the package imported, so a copy put first on the path is what runs.
    cfg.set_main_option("script_location", str(Path(state_service.__file__).parent / "migrations"))

    async def on_the_database(body: Any) -> Any:  # noqa: ANN401
        # A fresh engine per asyncio.run: alembic runs its own loop in between.
        engine = create_async_engine(url, echo=False)
        try:
            return await body(engine)
        finally:
            await engine.dispose()

    async def reset(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    async def record_and_read(engine: Any) -> tuple[int, int, int]:  # noqa: ANN401
        servicer = StateServiceImpl(StateRepository(async_sessionmaker(engine, expire_on_commit=False)))
        await servicer.record_vector_reconcile(_pass(1_000, removed=38))
        await servicer.record_vector_reconcile(_pass(4_600))
        report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())
        [code, _] = report.last_removal.collections
        return report.latest.started_at, report.last_removal.started_at, code.removed_absent

    async def tables(engine: Any) -> set[str]:  # noqa: ANN401
        async with engine.begin() as conn:
            rows = await conn.execute(text(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'",
            ))
            return {row[0] for row in rows}

    asyncio.run(on_the_database(reset))
    try:
        command.upgrade(cfg, "074")
        assert asyncio.run(on_the_database(record_and_read)) == (4_600, 1_000, 38)
        command.downgrade(cfg, "073")
        assert "vector_reconcile" not in asyncio.run(on_the_database(tables))
    finally:
        asyncio.run(on_the_database(reset))
