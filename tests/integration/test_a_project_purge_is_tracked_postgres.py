"""On a real PostgreSQL, through the real servicer: a project's deletion is a tracked state (ADR-180).

What this pins, each against the store rather than a double:

* a project whose DELETION is asked for leaves every listing at once — sweeps, tools and hooks
  stop working on it — and stays readable by id and in the UI's listing, which asks for it;
* a project being CLEARED stays listed: it remains a project;
* two askers cannot both win, a failed purge can be asked for again, and a failed clear can be
  turned into a delete — but a running one cannot be swapped for the other kind;
* the listing's `total` counts the projects, not the page — a reader paging by it stopped early;
* a finished clear leaves what it measured on the project — deleted, kept, kept because someone
  wrote it — where a person reads it; "never cleared" is not "cleared nothing";
* an archive keeps the export bundle and lists without it; the sweep report is one row that
  says "never looked" until the sweep has looked.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import (
    ClearProjectPurgeRequest,
    CreateProjectRequest,
    GetOrphanSweepRequest,
    GetProjectArchiveRequest,
    GetProjectRequest,
    ListProjectArchivesRequest,
    ListProjectsRequest,
    OrphanScope,
    ProjectClearOutcome,
    RecordOrphanSweepRequest,
    SaveProjectArchiveRequest,
    SetProjectPurgeErrorRequest,
    SetProjectPurgeRequest,
)
from ai_council_shared.tenant_scope import scope_every_company, scope_for_company
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

COMPANY = str(uuid4())
OTHER_COMPANY = str(uuid4())


@pytest_asyncio.fixture
async def world(
    postgres_container: PostgresContainer,
) -> AsyncGenerator[tuple[StateServiceImpl, str], None]:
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
    owner: Any = await repo.create_user(
        email=f"owner-{uuid4()}@test.local", name="Owner", password_hash="x", role="admin",
    )
    try:
        yield StateServiceImpl(repo), owner.id
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


async def _project(servicer: StateServiceImpl, owner: str, name: str) -> str:
    created = await servicer.create_project(
        CreateProjectRequest(name=name, owner_id=owner, company_id=COMPANY),
    )
    return created.project.id


async def _listed(servicer: StateServiceImpl, *, include_deleting: bool = False) -> set[str]:
    resp = await servicer.list_projects(ListProjectsRequest(
        pagination=Pagination(page=1, page_size=100),
        scope=scope_every_company(),
        include_deleting=include_deleting,
    ))
    return {p.name for p in resp.projects}


async def _purge(servicer: StateServiceImpl, pid: str, kind: str) -> Any:  # noqa: ANN401
    return await servicer.set_project_purge(
        SetProjectPurgeRequest(project_id=pid, kind=kind, requested_by="admin-1"),
    )


class TestAProjectBeingDeleted:
    async def test_it_leaves_every_listing_but_the_one_that_asks(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        doomed = await _project(servicer, owner, "doomed")
        await _project(servicer, owner, "kept")

        marked = await _purge(servicer, doomed, "delete")

        assert marked.purge.kind == "delete" and marked.purge.requested_by == "admin-1"
        assert marked.purge.requested_at > 0 and marked.purge.error == ""
        assert await _listed(servicer) == {"kept"}
        assert await _listed(servicer, include_deleting=True) == {"doomed", "kept"}
        fetched = await servicer.get_project(GetProjectRequest(id=doomed))
        assert fetched.project.purge.kind == "delete"

    async def test_a_project_being_cleared_stays_listed(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        cleared = await _project(servicer, owner, "cleared")
        await _purge(servicer, cleared, "clear")
        assert await _listed(servicer) == {"cleared"}

    async def test_a_project_with_no_purge_says_so(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "plain")
        fetched = await servicer.get_project(GetProjectRequest(id=pid))
        assert fetched.project.purge.kind == ""


class TestAskingTwice:
    async def test_a_running_purge_is_not_swapped_for_the_other_kind(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "clear")
        with pytest.raises(GRPCError) as exc:
            await _purge(servicer, pid, "delete")
        assert exc.value.status == GRPCStatus.FAILED_PRECONDITION
        assert "being cleared" in str(exc.value.message)
        fetched = await servicer.get_project(GetProjectRequest(id=pid))
        assert fetched.project.purge.kind == "clear"

    async def test_a_failed_purge_is_asked_for_again_and_its_error_goes(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "delete")
        failed = await servicer.set_project_purge_error(
            SetProjectPurgeErrorRequest(project_id=pid, error="the graph purge ran out of time"),
        )
        assert failed.purge.error == "the graph purge ran out of time"

        again = await _purge(servicer, pid, "delete")

        assert (again.purge.kind, again.purge.error) == ("delete", "")

    async def test_a_failed_clear_may_become_a_delete(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "clear")
        await servicer.set_project_purge_error(
            SetProjectPurgeErrorRequest(project_id=pid, error="vector store unreachable"),
        )
        turned = await _purge(servicer, pid, "delete")
        assert (turned.purge.kind, turned.purge.error) == ("delete", "")

    async def test_a_failure_needs_a_purge_and_words(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        with pytest.raises(GRPCError) as no_purge:
            await servicer.set_project_purge_error(
                SetProjectPurgeErrorRequest(project_id=pid, error="x"),
            )
        assert no_purge.value.status == GRPCStatus.NOT_FOUND
        await _purge(servicer, pid, "delete")
        with pytest.raises(GRPCError) as no_words:
            await servicer.set_project_purge_error(SetProjectPurgeErrorRequest(project_id=pid))
        assert no_words.value.status == GRPCStatus.INVALID_ARGUMENT

    @pytest.mark.parametrize("kind", ["", "erase", "DELETE"])
    async def test_an_unknown_kind_is_refused(
        self, world: tuple[StateServiceImpl, str], kind: str,
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        with pytest.raises(GRPCError) as exc:
            await _purge(servicer, pid, kind)
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT

    async def test_an_id_that_is_not_an_id_is_refused_not_a_500(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        """A malformed id used to reach asyncpg, whose DataError relays as UNKNOWN: a 500 for a
        typo, with a traceback in the log."""
        servicer, _ = world
        for call in (
            servicer.set_project_purge(SetProjectPurgeRequest(project_id="undefined", kind="delete")),
            servicer.get_project_archive(GetProjectArchiveRequest(archive_id="undefined")),
        ):
            with pytest.raises(GRPCError) as exc:
                await call
            assert exc.value.status == GRPCStatus.INVALID_ARGUMENT

    async def test_a_missing_project_is_named(self, world: tuple[StateServiceImpl, str]) -> None:
        servicer, _ = world
        with pytest.raises(GRPCError) as exc:
            await _purge(servicer, str(uuid4()), "delete")
        assert exc.value.status == GRPCStatus.NOT_FOUND


def _finished(pid: str, **measured: Any) -> ClearProjectPurgeRequest:  # noqa: ANN401
    return ClearProjectPurgeRequest(
        project_id=pid, outcome=ProjectClearOutcome(requested_by="admin-1", **measured),
    )


class TestTheEndOfAClear:
    async def test_it_drops_the_marker_and_is_idempotent(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "clear")
        done = await servicer.clear_project_purge(_finished(pid, nodes_deleted=12))
        assert done.purge.kind == ""
        again = await servicer.clear_project_purge(_finished(pid, nodes_deleted=12))
        assert again.purge.kind == ""

    async def test_it_keeps_what_the_clear_measured(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        never = await servicer.get_project(GetProjectRequest(id=pid))
        # Never cleared: no moment. Not a clear that removed nothing.
        assert never.project.last_clear.finished_at == 0

        await _purge(servicer, pid, "clear")
        done = await servicer.clear_project_purge(_finished(
            pid, nodes_deleted=289_731, nodes_kept=2_917, nodes_kept_authored=2_693,
            points_deleted=41_022,
        ))

        last = done.last_clear
        assert last.finished_at > 0
        assert (
            last.nodes_deleted, last.nodes_kept, last.nodes_kept_authored, last.points_deleted,
            last.requested_by,
        ) == (289_731, 2_917, 2_693, 41_022, "admin-1")
        listed = await servicer.list_projects(ListProjectsRequest(
            pagination=Pagination(page=1, page_size=10), scope=scope_every_company(),
        ))
        assert [p.last_clear.nodes_deleted for p in listed.projects] == [289_731]

        # A finish retried after its write landed finds no clear running and leaves the record.
        again = await servicer.clear_project_purge(_finished(pid, nodes_deleted=0))
        assert again.last_clear.nodes_deleted == 289_731

    async def test_a_clear_that_found_nothing_says_zero(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "clear")
        done = await servicer.clear_project_purge(_finished(pid))
        assert done.last_clear.finished_at > 0 and done.last_clear.nodes_deleted == 0

    async def test_a_finish_without_its_measurement_is_refused(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        """Zeros written for a clear nobody measured would read "it removed nothing"."""
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "clear")
        with pytest.raises(GRPCError) as exc:
            await servicer.clear_project_purge(ClearProjectPurgeRequest(project_id=pid))
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT
        fetched = await servicer.get_project(GetProjectRequest(id=pid))
        assert fetched.project.purge.kind == "clear"
        assert fetched.project.last_clear.finished_at == 0

    async def test_a_delete_is_not_cancelled_by_it(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, owner = world
        pid = await _project(servicer, owner, "p")
        await _purge(servicer, pid, "delete")
        with pytest.raises(GRPCError) as exc:
            await servicer.clear_project_purge(_finished(pid, nodes_deleted=5))
        assert exc.value.status == GRPCStatus.FAILED_PRECONDITION
        fetched = await servicer.get_project(GetProjectRequest(id=pid))
        assert fetched.project.purge.kind == "delete"
        assert fetched.project.last_clear.finished_at == 0


async def test_the_total_counts_the_projects_not_the_page(
    world: tuple[StateServiceImpl, str],
) -> None:
    servicer, owner = world
    for name in ("a", "b", "c"):
        await _project(servicer, owner, name)
    doomed = await _project(servicer, owner, "doomed")
    await _purge(servicer, doomed, "delete")

    pages = [
        await servicer.list_projects(ListProjectsRequest(
            pagination=Pagination(page=page, page_size=2), scope=scope_every_company(),
        ))
        for page in (1, 2)
    ]

    assert [len(p.projects) for p in pages] == [2, 1]
    assert [p.pagination.total for p in pages] == [3, 3]


class TestArchives:
    async def test_an_archive_keeps_the_bundle_and_lists_without_it(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, _ = world
        bundle = b'{"format": "1.2"}\n' * 100
        saved = await servicer.save_project_archive(SaveProjectArchiveRequest(
            project_id=str(uuid4()), project_name="keycloak", company_id=COMPANY,
            archived_by="admin-1", reason="delete", bundle=bundle,
            knowledge_entries=14, conventions=29,
        ))
        await servicer.save_project_archive(SaveProjectArchiveRequest(
            project_id=str(uuid4()), project_name="elsewhere", company_id=OTHER_COMPANY,
            archived_by="admin-1", reason="orphan", bundle=b"{}",
        ))

        mine = await servicer.list_project_archives(
            ListProjectArchivesRequest(scope=scope_for_company(COMPANY)),
        )
        every = await servicer.list_project_archives(
            ListProjectArchivesRequest(scope=scope_every_company()),
        )
        fetched = await servicer.get_project_archive(GetProjectArchiveRequest(archive_id=saved.id))

        assert [a.project_name for a in mine.archives] == ["keycloak"]
        assert {a.project_name for a in every.archives} == {"keycloak", "elsewhere"}
        info = mine.archives[0]
        assert (info.knowledge_entries, info.conventions, info.bundle_bytes) == (14, 29, len(bundle))
        assert fetched.bundle == bundle and fetched.info.id == saved.id

    @pytest.mark.parametrize(
        ("reason", "bundle"), [("whim", b"{}"), ("delete", b"")],
    )
    async def test_an_archive_without_a_reason_or_a_bundle_is_refused(
        self, world: tuple[StateServiceImpl, str], reason: str, bundle: bytes,
    ) -> None:
        servicer, _ = world
        with pytest.raises(GRPCError) as exc:
            await servicer.save_project_archive(SaveProjectArchiveRequest(
                project_id=str(uuid4()), reason=reason, bundle=bundle,
            ))
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT

    async def test_an_unscoped_listing_is_refused(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, _ = world
        with pytest.raises(GRPCError) as exc:
            await servicer.list_project_archives(ListProjectArchivesRequest())
        assert exc.value.status == GRPCStatus.INVALID_ARGUMENT


class TestTheSweepReport:
    async def test_never_looked_is_not_an_empty_look(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, _ = world
        assert not (await servicer.get_orphan_sweep(GetOrphanSweepRequest())).swept

        await servicer.record_orphan_sweep(RecordOrphanSweepRequest(
            interval_seconds=21_600, scopes_seen=21, live_projects=3,
        ))

        report = await servicer.get_orphan_sweep(GetOrphanSweepRequest())
        assert report.swept and report.orphans == []
        assert (report.scopes_seen, report.live_projects) == (21, 3)

    async def test_the_last_look_replaces_the_one_before(
        self, world: tuple[StateServiceImpl, str],
    ) -> None:
        servicer, _ = world
        first = OrphanScope(
            project_id="a056cbdf", nodes=78_204, analysis_nodes=0, authored_nodes=0,
            last_write="2026-09-20T10:00:00", nodes_by_kind={"Class": 50_000, "File": 28_204},
            verdict="purgeable", reason="gone for 8 days, nothing authored",
        )
        await servicer.record_orphan_sweep(RecordOrphanSweepRequest(orphans=[first]))
        second = OrphanScope(
            project_id="058d2152", nodes=43, authored_nodes=43,
            last_write="2026-09-28T15:44:00", nodes_by_kind={"KnowledgeEntry": 14, "Convention": 29},
            verdict="has_authored", reason="holds 43 authored nodes",
        )
        await servicer.record_orphan_sweep(RecordOrphanSweepRequest(
            interval_seconds=21_600, orphans=[second],
        ))

        report = await servicer.get_orphan_sweep(GetOrphanSweepRequest())

        assert [o.project_id for o in report.orphans] == ["058d2152"]
        assert report.orphans[0].nodes_by_kind == {"KnowledgeEntry": 14, "Convention": 29}
        assert report.orphans[0].verdict == "has_authored"
