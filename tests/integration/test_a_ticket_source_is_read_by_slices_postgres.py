"""On a real PostgreSQL, through the real servicer: a ticket source is read by the slice a sweep needs.

ADR-173 / ADR-174. keycloak/keycloak holds 20 544 issues (2026-09-28); a sweep that loads every
record of its source on every pass does work proportional to the whole history — at ten times
that, two hundred thousand rows per fifteen minutes. So the store answers the narrow questions
itself: the records of one listing page, the oldest pending, the recently distilled, the notes
two tickets share. And a binding carries its import horizon, counts its backlog, and refuses a
second id space in one project.

The controls sit beside each filter: a row that must NOT come back is planted every time.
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
    ListProjectTicketSourcesRequest,
    ListSharedDistillNotesRequest,
    ListTicketRecordsRequest,
    ListTicketSourcesForPollRequest,
    SetProjectTicketSourceImportSinceRequest,
    SetProjectTicketSourcePollStatusRequest,
    TicketRecord,
    UpdateTicketSourceCursorRequest,
    UpsertTicketRecordRequest,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_T0 = datetime(2026, 9, 1, tzinfo=UTC)


def _ts(moment: datetime) -> Timestamp:
    return Timestamp(seconds=int(moment.timestamp()))


@pytest_asyncio.fixture
async def world(
    postgres_container: PostgresContainer,
) -> AsyncGenerator[tuple[StateServiceImpl, str, str], None]:
    pg = postgres_container
    url = (
        f"postgresql+asyncpg://{pg.username}:{pg.password}@{pg.get_container_host_ip()}"
        f":{pg.get_exposed_port(5432)}/{pg.dbname}"
    )
    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
    owner: Any = await repo.create_user(
        email=f"owner-{uuid4()}@test.local", name="Owner", password_hash="x", role="admin",
    )
    servicer = StateServiceImpl(repo)
    project = await servicer.create_project(CreateProjectRequest(name="keycloak", owner_id=owner.id))
    try:
        yield servicer, owner.id, project.project.id
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


async def _bind(
    servicer: StateServiceImpl, owner: str, project: str, *,
    provider: str = "github", base_url: str = "https://api.github.com",
    identifier: str = "keycloak/keycloak", since: datetime | None = None,
) -> str:
    req = AddProjectTicketSourceRequest(
        project_id=project, provider=provider, base_url=base_url,
        project_identifier=identifier, owner_id=owner,
    )
    if since is not None:
        req.import_since = _ts(since)
    return (await servicer.add_project_ticket_source(req)).source.id


async def _record(
    servicer: StateServiceImpl, source: str, external_id: str, *,
    status: str = "pending", updated: datetime = _T0,
    knowledge: str = "", distilled_at: datetime | None = None, reading: int = 0,
) -> None:
    record = TicketRecord(
        source_id=source, external_id=external_id, fingerprint=f"fp-{external_id}",
        subject=f"issue {external_id}", distill_status=status, knowledge_fqn=knowledge,
        graph_fqn=f"p::ticket/github/{external_id}", reading_version=reading,
    )
    record.updated_on = _ts(updated)
    if distilled_at is not None:
        record.last_distilled_at = _ts(distilled_at)
    await servicer.upsert_ticket_record(UpsertTicketRecordRequest(record=record))


# --------------------------------------------------------------------------- #
# The import horizon                                                          #
# --------------------------------------------------------------------------- #


async def test_a_binding_keeps_its_horizon_and_the_poll_sees_it(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project, since=_T0)

    polled = await servicer.list_ticket_sources_for_poll(ListTicketSourcesForPollRequest())
    (row,) = [s for s in polled.sources if s.id == source]
    assert row.import_since.seconds == int(_T0.timestamp())
    # The poll never counts — unset, not zero.
    assert row.records_total is None


async def test_a_binding_made_without_a_horizon_imports_the_whole_history(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    listed = await servicer.list_project_ticket_sources(
        ListProjectTicketSourcesRequest(project_id=project),
    )
    (row,) = [s for s in listed.sources if s.id == source]
    assert row.import_since.seconds == 0


async def test_an_earlier_horizon_rewinds_the_cursor_and_a_later_one_does_not(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project, since=_T0)
    cursor = (_T0 + timedelta(days=10)).isoformat()
    await servicer.update_ticket_source_cursor(
        UpdateTicketSourceCursorRequest(source_id=source, cursor=cursor),
    )

    later = await servicer.set_project_ticket_source_import_since(
        SetProjectTicketSourceImportSinceRequest(id=source, import_since=_ts(_T0 + timedelta(days=5))),
    )
    assert later.updated
    assert later.source.sync_cursor == cursor  # nothing imported is thrown away

    earlier = await servicer.set_project_ticket_source_import_since(
        SetProjectTicketSourceImportSinceRequest(id=source, import_since=_ts(_T0 - timedelta(days=60))),
    )
    assert earlier.source.sync_cursor == ""  # the next sweep starts from the new horizon
    assert earlier.source.import_since.seconds == int((_T0 - timedelta(days=60)).timestamp())

    whole = await servicer.set_project_ticket_source_import_since(
        SetProjectTicketSourceImportSinceRequest(id=source),
    )
    assert whole.source.import_since.seconds == 0


async def test_changing_the_horizon_of_a_binding_that_is_gone_says_so(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, _owner, _project = world
    resp = await servicer.set_project_ticket_source_import_since(
        SetProjectTicketSourceImportSinceRequest(id=str(uuid4()), import_since=_ts(_T0)),
    )
    assert resp.updated is False


# --------------------------------------------------------------------------- #
# One id space per provider per project                                       #
# --------------------------------------------------------------------------- #


async def test_a_second_repository_in_one_project_is_refused_with_its_reason(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    await _bind(servicer, owner, project, identifier="keycloak/keycloak")
    with pytest.raises(grpclib.GRPCError) as exc:
        await _bind(servicer, owner, project, identifier="keycloak/keycloak-benchmark")
    assert exc.value.status == grpclib.Status.FAILED_PRECONDITION
    assert "keycloak/keycloak" in str(exc.value.message)
    listed = await servicer.list_project_ticket_sources(
        ListProjectTicketSourcesRequest(project_id=project),
    )
    assert [s.project_identifier for s in listed.sources] == ["keycloak/keycloak"]


async def test_the_same_tracker_project_bound_twice_is_refused_as_a_duplicate(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    """A second binding of one tracker project imports and distills every ticket twice."""
    servicer, owner, project = world
    await _bind(servicer, owner, project, identifier="keycloak/keycloak")
    with pytest.raises(grpclib.GRPCError) as exc:
        await _bind(servicer, owner, project, identifier="Keycloak/Keycloak")
    assert exc.value.status == grpclib.Status.FAILED_PRECONDITION
    assert "twice" in str(exc.value.message)

    redmine = (await servicer.create_project(
        CreateProjectRequest(name="northwind", owner_id=owner),
    )).project.id
    await _bind(servicer, owner, redmine, provider="redmine", base_url="https://redmine.example.net",
                identifier="northwind-dwh")
    with pytest.raises(grpclib.GRPCError) as exc:
        await _bind(servicer, owner, redmine, provider="redmine", base_url="https://redmine.example.net/",
                    identifier="northwind-dwh")
    assert exc.value.status == grpclib.Status.FAILED_PRECONDITION
    assert "twice" in str(exc.value.message)


async def test_redmine_projects_share_a_server_and_another_server_is_refused(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    """Controls: the guard refuses a second id space and a duplicate, and nothing else."""
    servicer, owner, project = world
    await _bind(servicer, owner, project, provider="redmine", base_url="https://redmine.example.net",
                identifier="northwind-dwh")
    await _bind(servicer, owner, project, provider="redmine", base_url="https://redmine.example.net/",
                identifier="example_erp")  # one server, ids unique on it
    with pytest.raises(grpclib.GRPCError) as exc:
        await _bind(servicer, owner, project, provider="redmine",
                    base_url="https://redmine.other.example", identifier="x")
    assert exc.value.status == grpclib.Status.FAILED_PRECONDITION
    assert "redmine.example.net" in str(exc.value.message)

    # The guard is per Council project: another project may read the same repository.
    other = await servicer.create_project(CreateProjectRequest(name="keycloak-2", owner_id=owner))
    await _bind(servicer, owner, other.project.id, identifier="keycloak/keycloak")


async def test_a_second_tracker_in_one_project_is_refused(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    """Readers find a ticket by number within a project, so Redmine #1 and GitHub #1 collide."""
    servicer, owner, project = world
    await _bind(servicer, owner, project, provider="redmine", base_url="https://redmine.example.net",
                identifier="northwind-dwh")
    with pytest.raises(grpclib.GRPCError) as exc:
        await _bind(servicer, owner, project, identifier="keycloak/keycloak")
    assert exc.value.status == grpclib.Status.FAILED_PRECONDITION
    assert "Redmine" in str(exc.value.message)
    assert "keycloak/keycloak" in str(exc.value.message)


# --------------------------------------------------------------------------- #
# The slices a sweep reads                                                    #
# --------------------------------------------------------------------------- #


async def test_records_are_read_by_the_ids_of_one_listing_page(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    for external_id in ("1", "2", "3"):
        await _record(servicer, source, external_id)
    got = await servicer.list_ticket_records(
        ListTicketRecordsRequest(source_id=source, external_ids=["1", "3", "404"]),
    )
    assert sorted(r.external_id for r in got.records) == ["1", "3"]


async def test_the_oldest_pending_come_first_and_the_slice_is_bounded(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    await _record(servicer, source, "new", updated=_T0 + timedelta(days=3))
    await _record(servicer, source, "old", updated=_T0)
    await _record(servicer, source, "mid", updated=_T0 + timedelta(days=1))
    await _record(servicer, source, "done", status="distilled", updated=_T0 - timedelta(days=9))
    got = await servicer.list_ticket_records(
        ListTicketRecordsRequest(source_id=source, distill_status="pending", limit=2),
    )
    assert [r.external_id for r in got.records] == ["old", "mid"]


async def test_the_recently_distilled_are_a_window_not_the_history(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    await _record(servicer, source, "recent", status="distilled", distilled_at=_T0)
    await _record(servicer, source, "ancient", status="distilled",
                  distilled_at=_T0 - timedelta(days=30))
    await _record(servicer, source, "waiting")
    got = await servicer.list_ticket_records(ListTicketRecordsRequest(
        source_id=source, distill_status="distilled",
        distilled_since=_ts(_T0 - timedelta(hours=1)),
    ))
    assert [r.external_id for r in got.records] == ["recent"]


async def test_no_filter_still_reads_every_record(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    for external_id in ("a", "b"):
        await _record(servicer, source, external_id)
    got = await servicer.list_ticket_records(ListTicketRecordsRequest(source_id=source))
    assert sorted(r.external_id for r in got.records) == ["a", "b"]


async def test_the_store_names_the_notes_two_tickets_share(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    await _record(servicer, source, "10599", status="distilled", knowledge="k/shared")
    await _record(servicer, source, "10622", status="distilled", knowledge="k/shared")
    await _record(servicer, source, "20000", status="distilled", knowledge="k/own")
    await _record(servicer, source, "30000", status="pending", knowledge="k/shared")  # not distilled
    got = await servicer.list_shared_distill_notes(ListSharedDistillNotesRequest(source_id=source))
    assert [(r.knowledge_fqn, r.external_id) for r in got.records] == [
        ("k/shared", "10599"), ("k/shared", "10622"),
    ]


async def test_the_project_listing_counts_the_backlog(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project, provider="redmine",
                         base_url="https://redmine.example.net", identifier="northwind-dwh")
    await _record(servicer, source, "1", status="distilled")
    await _record(servicer, source, "2")
    await _record(servicer, source, "3")
    await _record(servicer, source, "4", status="stale")
    empty = await _bind(servicer, owner, project, provider="redmine",
                        base_url="https://redmine.example.net", identifier="example_erp")
    listed = await servicer.list_project_ticket_sources(
        ListProjectTicketSourcesRequest(project_id=project),
    )
    by_id = {s.id: s for s in listed.sources}
    assert (by_id[source].records_total, by_id[source].records_distilled,
            by_id[source].records_pending) == (4, 1, 2)
    # A binding with no records yet COUNTED zero — here zero is a measurement.
    assert (by_id[empty].records_total, by_id[empty].records_distilled,
            by_id[empty].records_pending) == (0, 0, 0)


# --------------------------------------------------------------------------- #
# What an older reading of the tracker wrote (ADR-173)                        #
# --------------------------------------------------------------------------- #


async def test_a_record_keeps_the_reading_that_wrote_it(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    await _record(servicer, source, "1", reading=1)
    await _record(servicer, source, "2")
    got = await servicer.list_ticket_records(ListTicketRecordsRequest(source_id=source))
    assert {r.external_id: r.reading_version for r in got.records} == {"1": 1, "2": 0}
    # The row is replaced whole, the reading with it: the writer says which reading it holds.
    await _record(servicer, source, "1", reading=0)
    again = await servicer.list_ticket_records(
        ListTicketRecordsRequest(source_id=source, external_ids=["1"]),
    )
    assert again.records[0].reading_version == 0


async def test_the_reread_slice_is_what_an_older_reading_wrote_oldest_first(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    await _record(servicer, source, "old-distilled", status="distilled", updated=_T0)
    await _record(servicer, source, "old-pending", updated=_T0 + timedelta(days=1))
    await _record(servicer, source, "old-later", updated=_T0 + timedelta(days=2))
    # Controls: read by the current reading, and gone from the tracker.
    await _record(servicer, source, "current", updated=_T0 - timedelta(days=5), reading=1)
    await _record(servicer, source, "gone", status="stale", updated=_T0 - timedelta(days=5))
    got = await servicer.list_ticket_records(
        ListTicketRecordsRequest(source_id=source, read_before_version=1, limit=2),
    )
    assert [r.external_id for r in got.records] == ["old-distilled", "old-pending"]


async def test_the_listing_counts_what_waits_to_be_read_again(
    world: tuple[StateServiceImpl, str, str],
) -> None:
    servicer, owner, project = world
    source = await _bind(servicer, owner, project)
    for external_id, status in (("1", "distilled"), ("2", "pending"), ("3", "stale")):
        await _record(servicer, source, external_id, status=status)
    await _record(servicer, source, "4", reading=1)

    async def to_reread() -> int | None:
        listed = await servicer.list_project_ticket_sources(
            ListProjectTicketSourcesRequest(project_id=project),
        )
        (row,) = [s for s in listed.sources if s.id == source]
        return row.records_to_reread

    # No poll has said which reading it used: not known, which is not zero.
    assert await to_reread() is None
    await servicer.set_project_ticket_source_poll_status(SetProjectTicketSourcePollStatusRequest(
        id=source, status="OK", error="", reading_version=1,
    ))
    assert await to_reread() == 2  # "1" and "2": not the stale one, not the current one
    # A poll that could not read names no reading, and the binding keeps the one it had.
    await servicer.set_project_ticket_source_poll_status(SetProjectTicketSourcePollStatusRequest(
        id=source, status="UNREACHABLE", error="GitHub answered HTTP 502",
    ))
    assert await to_reread() == 2
    polled = await servicer.list_ticket_sources_for_poll(ListTicketSourcesForPollRequest())
    (row,) = [s for s in polled.sources if s.id == source]
    assert row.records_to_reread is None  # the poll never counts
