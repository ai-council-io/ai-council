"""The report repair against a real PostgreSQL (ADR-144): rows written by the REAL writer.

The unit tests pin the plan; this pins what only a database can show — the rows are found by the
`LIKE` the repository asks for, the update and its audit row commit together, the audit row
carries the report as it was, and a second pass finds nothing (idempotent). The two production
controls are stored beside the glued rows and must come back byte for byte.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.impediment_markup_repair import REPAIR_REASON
from state_service.models import AgentImpedimentReport, AuditLog, Base
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

PRINCIPAL = "someone@example.test"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[StateRepository, async_sessionmaker[Any]], None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:{postgres_container.password}"
        f"@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    factory = event_loop.run_until_complete(_setup())
    yield StateRepository(factory), factory

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _write(repo: StateRepository, loop: asyncio.AbstractEventLoop, **fields: str) -> str:
    row = {"reported_by": PRINCIPAL, "project_id": "", "subject": "", "could_not": "",
           "worked_around": "", "would_unblock": ""}
    row.update(fields)
    return loop.run_until_complete(repo.report_agent_impediment(**row))


def _rows(factory: async_sessionmaker[Any], loop: asyncio.AbstractEventLoop, model: type) -> list[Any]:
    async def _read() -> list[Any]:
        async with factory() as session:
            return list((await session.execute(select(model))).scalars().all())
    return loop.run_until_complete(_read())


def test_glued_reports_are_repaired_audited_and_left_repaired(
    repo: tuple[StateRepository, async_sessionmaker[Any]], event_loop: asyncio.AbstractEventLoop,
) -> None:
    state, factory = repo
    glued_by = 'the distill job, 2026-09-22'
    glued = _write(state, event_loop, could_not=(
        'I could not X</could_not>\n<parameter name="worked_around">did Y</worked_around>\n'
        '<parameter name="would_unblock">a grant</would_unblock>\n'
        f'<parameter name="reported_by">{glued_by}'
    ))
    quoted = _write(state, event_loop, could_not=(
        'it answered «<knowledge count="0">No matching entries.</knowledge>» and stopped'
    ))
    placeholders = _write(state, event_loop, could_not="wrote into path/<session-dir>/<project>")
    conflict = _write(state, event_loop, could_not='X</could_not>\n<parameter name="worked_around">W',
                      worked_around="something else")

    outcome = event_loop.run_until_complete(state.repair_impediment_markup())

    assert {r.report_id for r in outcome.repaired} == {glued, conflict}

    by_id = {row.id: row for row in _rows(factory, event_loop, AgentImpedimentReport)}
    repaired = by_id[glued]
    assert (repaired.could_not, repaired.worked_around, repaired.would_unblock, repaired.reported_by) == (
        "I could not X", "did Y", "a grant", glued_by,
    )
    # The report's own column won: the field is cut, the column keeps what it held.
    assert (by_id[conflict].could_not, by_id[conflict].worked_around) == ("X", "something else")
    # The controls, byte for byte.
    assert by_id[quoted].could_not.endswith("» and stopped")
    assert by_id[placeholders].could_not == "wrote into path/<session-dir>/<project>"

    audits = {row.entity_id: row for row in _rows(factory, event_loop, AuditLog)}
    assert set(audits) == {glued, conflict}
    audit = audits[glued]
    assert (audit.entity_type, audit.action) == ("agent_impediment_report", "update")
    assert audit.payload_before["reported_by"] == PRINCIPAL
    assert audit.payload_before["could_not"].endswith(glued_by)
    assert audit.payload_after["reason"] == REPAIR_REASON
    assert "discarded" not in audit.payload_after
    # What the column won over travels with the report as it was, so the decision can be undone.
    assert audits[conflict].payload_before["could_not"] == 'X</could_not>\n<parameter name="worked_around">W'
    assert audits[conflict].payload_after["discarded"] == [{"parameter": "worked_around", "value": "W"}]

    again = event_loop.run_until_complete(state.repair_impediment_markup())
    assert not again.repaired
    assert len(_rows(factory, event_loop, AuditLog)) == 2
