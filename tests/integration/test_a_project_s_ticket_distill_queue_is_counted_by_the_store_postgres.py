"""On a real PostgreSQL, through the real servicer: one project's ticket distillation queue (KC-2.18).

The ticket sweep holds a project's daily budget by what the store counts here, and the settings
page shows the same two numbers: how many tickets wait, and how many were handed to the agent since
the day began. What the count must not get wrong, each with a row planted that must NOT be counted:

* waiting — another project's pending tickets, a distilled ticket, and a pending ticket of a binding
  switched off (nobody sweeps it, so it waits for nobody);
* handed — another project's attempts, an attempt before the day began, and a "skipped" row that
  handed nothing. A FAILED attempt counts: it spent the agent's time as a distilled one did.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import grpclib
import pytest
import pytest_asyncio
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AddProjectTicketSourceRequest,
    CreateProjectRequest,
    GetTicketDistillQueueRequest,
    RecordTicketIngestRunRequest,
    SetProjectTicketSourceEnabledRequest,
    TicketIngestRun,
    TicketRecord,
    UpsertTicketRecordRequest,
)
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base
from state_service.models import TicketIngestRun as TicketIngestRunRow
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-53")]

_DAY = datetime(2026, 10, 7, tzinfo=UTC)


def _ts(moment: datetime) -> Timestamp:
    return Timestamp(seconds=int(moment.timestamp()))


class _World:
    def __init__(self, servicer: StateServiceImpl, factory: async_sessionmaker[Any], owner: str) -> None:
        self.servicer, self.factory, self.owner = servicer, factory, owner

    async def project(self, name: str) -> str:
        made = await self.servicer.create_project(CreateProjectRequest(name=name, owner_id=self.owner))
        return made.project.id

    async def bind(self, project: str, identifier: str) -> str:
        made = await self.servicer.add_project_ticket_source(AddProjectTicketSourceRequest(
            project_id=project, provider="github", base_url="https://api.github.com",
            project_identifier=identifier, owner_id=self.owner,
        ))
        return made.source.id

    async def record(self, source: str, external_id: str, status: str) -> None:
        record = TicketRecord(
            source_id=source, external_id=external_id, fingerprint=f"fp-{external_id}",
            subject=f"issue {external_id}", distill_status=status,
            graph_fqn=f"p::ticket/github/{external_id}",
        )
        await self.servicer.upsert_ticket_record(UpsertTicketRecordRequest(record=record))

    async def attempt(self, source: str, external_id: str, status: str, *, at: datetime) -> None:
        run = (await self.servicer.record_ticket_ingest_run(RecordTicketIngestRunRequest(
            run=TicketIngestRun(source_id=source, external_id=external_id, status=status),
        ))).run
        async with self.factory() as session:
            await session.execute(
                update(TicketIngestRunRow).where(TicketIngestRunRow.id == run.id).values(started_at=at),
            )
            await session.commit()

    async def queue(self, project: str, since: datetime = _DAY) -> tuple[int, int]:
        answer = await self.servicer.get_ticket_distill_queue(
            GetTicketDistillQueueRequest(project_id=project, since=_ts(since)),
        )
        return answer.pending, answer.handed_since


@pytest_asyncio.fixture
async def world(postgres_container: PostgresContainer) -> AsyncGenerator[_World, None]:
    pg = postgres_container
    url = (
        f"postgresql+asyncpg://{pg.username}:{pg.password}@{pg.get_container_host_ip()}"
        f":{pg.get_exposed_port(5432)}/{pg.dbname}"
    )
    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    repo = StateRepository(factory)
    owner: Any = await repo.create_user(
        email=f"owner-{uuid4()}@test.local", name="Owner", password_hash="x", role="admin",
    )
    try:
        yield _World(StateServiceImpl(repo), factory, owner.id)
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


async def test_waiting_counts_the_pending_tickets_someone_will_sweep(world: _World) -> None:
    mine, theirs = await world.project("keycloak"), await world.project("big-crm")
    source, other = await world.bind(mine, "keycloak/keycloak"), await world.bind(theirs, "big-crm/big-crm")
    for external_id in ("1", "2", "3"):
        await world.record(source, external_id, "pending")
    await world.record(source, "4", "distilled")
    await world.record(other, "5", "pending")

    swept, _ = await world.queue(mine)
    await world.servicer.set_project_ticket_source_enabled(
        SetProjectTicketSourceEnabledRequest(id=source, enabled=False),
    )
    switched_off, _ = await world.queue(mine)

    assert (swept, switched_off) == (3, 0), "a binding nobody sweeps holds nothing that waits"


async def test_handed_counts_every_attempt_of_the_day_and_nothing_else(world: _World) -> None:
    mine, theirs = await world.project("keycloak"), await world.project("big-crm")
    source, other = await world.bind(mine, "keycloak/keycloak"), await world.bind(theirs, "big-crm/big-crm")
    await world.attempt(source, "1", "distilled", at=_DAY + timedelta(hours=1))
    await world.attempt(source, "2", "failed", at=_DAY + timedelta(hours=2))
    await world.attempt(source, "3", "distilled", at=_DAY)
    await world.attempt(source, "4", "skipped", at=_DAY + timedelta(hours=3))
    await world.attempt(source, "5", "distilled", at=_DAY - timedelta(seconds=1))
    await world.attempt(other, "6", "distilled", at=_DAY + timedelta(hours=1))

    _, handed = await world.queue(mine)

    assert handed == 3, "two distilled and one failed since 00:00 UTC — the day's start included"


async def test_the_day_is_the_caller_s(world: _World) -> None:
    project = await world.project("keycloak")
    source = await world.bind(project, "keycloak/keycloak")
    await world.attempt(source, "1", "distilled", at=_DAY - timedelta(hours=1))

    assert (await world.queue(project))[1] == 0
    assert (await world.queue(project, since=_DAY - timedelta(days=1)))[1] == 1


async def test_a_count_with_no_start_is_refused(world: _World) -> None:
    project = await world.project("keycloak")

    with pytest.raises(grpclib.GRPCError, match="since is required"):
        await world.servicer.get_ticket_distill_queue(GetTicketDistillQueueRequest(project_id=project))
