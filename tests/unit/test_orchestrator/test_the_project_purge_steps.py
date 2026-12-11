"""The purge activities, each against doubles of the services it calls (ADR-180).

* the graph purge runs to TEN TIMES the largest project graph measured (`tests/scale_profile.py`)
  through bounded batches, heartbeats on a clock rather than per batch, resumes its count on a
  retried attempt, and refuses answers that could never end the loop;
* the files of a deleted project go — its clone root and its directory in every staging area —
  while the developer's own working tree behind a local project's link, another project's
  directories and anything outside the volume stay;
* the archive exports everyone's drafts and stores the bundle with the project's name and
  company; the vector purge of a clear keeps the knowledge collection;
* the end of a clear hands state-service what the stores counted, and a clear that found nothing
  crosses the wire as a measured zero, not as a missing measurement;
* the orphan report judges only scopes state-service answered NOT_FOUND for, pages past 500
  projects, never calls authored content purgeable, and says when its look failed;
* a purge whose run is gone without a word — never started, failed outside a step, terminated —
  is named on its project, so the person sees why it stopped and can ask again; a running one,
  a fresh one and one already named are left alone.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import betterproto
import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.graph.v1 import (
    DescribeProjectScopeResponse,
    ListProjectScopesResponse,
    ProjectScopeSize,
    PurgeProjectDataBatchResponse,
    PurgeScope,
)
from ai_council_proto.ai_council.rag.v1 import ExportProjectKnowledgeResponse
from ai_council_proto.ai_council.state.v1 import (
    ClearProjectPurgeRequest,
    GetProjectResponse,
    ListProjectsResponse,
    Project,
    ProjectArchiveInfo,
)
from ai_council_proto.ai_council.vector.v1 import DeleteProjectDataResponse
from ai_council_shared.staging import ALL_AREAS, StagingArea
from ai_council_shared.vector_collections import (
    ANALYSIS_COLLECTIONS,
    KNOWLEDGE_COLLECTION,
    SEARCHABLE_COLLECTIONS,
)
from orchestrator_service.activities import project_purge
from orchestrator_service.activities.project_purge import (
    VERDICT_HAS_AUTHORED,
    VERDICT_PURGEABLE,
    VERDICT_TOO_RECENT,
    VERDICT_UNCONFIRMED,
    ArchiveRequest,
    ClearFinish,
    GraphPurgeRequest,
    VectorPurgeRequest,
    judge_orphan,
    project_purge_workflow_id,
)
from temporalio.testing import ActivityEnvironment

from tests.scale_profile import HEADROOM, LARGEST_PROJECT_GRAPH_NODES

PID = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
_BATCH = 5_000


@contextmanager
def _stubs(monkeypatch: pytest.MonkeyPatch, **by_class: Any) -> Iterator[None]:  # noqa: ANN401
    """Replace `create_stub` in the module: the double registered for the stub's class name."""
    channels: list[MagicMock] = []

    def fake_create_stub(stub_cls: type, _host: str, **_kwargs: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
        channel = MagicMock()
        channels.append(channel)
        return by_class[stub_cls.__name__], channel

    monkeypatch.setattr(project_purge, "create_stub", fake_create_stub)
    monkeypatch.setattr(project_purge, "close_channel_safely", AsyncMock())
    yield


class _Batches:
    """A graph-service double that holds `nodes` and deletes them `_BATCH` at a time."""

    def __init__(self, nodes: int, *, stragglers: int = 0) -> None:
        self.left = nodes
        self.stragglers = stragglers
        self.calls = 0

    async def purge_project_data_batch(self, request: Any) -> PurgeProjectDataBatchResponse:  # noqa: ANN401
        self.calls += 1
        if self.left:
            taken = min(self.left, _BATCH)
            self.left -= taken
            return PurgeProjectDataBatchResponse(deleted_count=taken, phase="base")
        if self.stragglers:
            # Labelled this call, deleted by the next one's indexed phase.
            self.left, self.stragglers = self.stragglers, 0
            return PurgeProjectDataBatchResponse(deleted_count=0, phase="unlabelled")
        return PurgeProjectDataBatchResponse(
            done=True, kept_count=7 if request.scope == PurgeScope.ANALYSIS else 0,
        )


class TestTheGraphPurge:
    async def test_it_empties_ten_times_the_largest_project_in_bounded_batches(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        nodes = HEADROOM * LARGEST_PROJECT_GRAPH_NODES
        graph = _Batches(nodes, stragglers=3)
        beats: list[Any] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *a: beats.append(a)

        with _stubs(monkeypatch, GraphServiceStub=graph):
            result = await env.run(
                project_purge.purge_project_graph, GraphPurgeRequest(project_id=PID, scope="all"),
            )

        assert result.deleted == nodes + 3
        assert result.batches == graph.calls == -(-nodes // _BATCH) + 2 + 1
        # Paced by a clock: over a thousand batches, not a heartbeat each (the SDK's queue of
        # heartbeat details holds 1 000 — ADR-169).
        assert 1 <= len(beats) < 10, len(beats)

    async def test_a_retried_attempt_continues_the_count(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        env = ActivityEnvironment()
        env.info = dataclasses.replace(env.info, heartbeat_details=[120_000])
        with _stubs(monkeypatch, GraphServiceStub=_Batches(10_000)):
            result = await env.run(
                project_purge.purge_project_graph, GraphPurgeRequest(project_id=PID, scope="all"),
            )
        assert result.deleted == 130_000

    async def test_a_batch_that_deleted_only_edges_is_progress(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # graph-service takes a hub's relationships before its nodes (ADR-180 amendment
        # 2026-11-27): "no node, 20 000 edges" moves the purge forward, it is not a stall.
        graph = MagicMock()
        graph.purge_project_data_batch = AsyncMock(side_effect=[
            PurgeProjectDataBatchResponse(edges_deleted_count=20_000, phase="base-edges"),
            PurgeProjectDataBatchResponse(edges_deleted_count=34_319, phase="base-edges"),
            PurgeProjectDataBatchResponse(deleted_count=2, phase="base"),
            PurgeProjectDataBatchResponse(done=True),
        ])
        beats: list[Any] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *a: beats.append(a)

        with _stubs(monkeypatch, GraphServiceStub=graph):
            result = await env.run(
                project_purge.purge_project_graph, GraphPurgeRequest(project_id=PID, scope="all"),
            )

        assert (result.deleted, result.edges_deleted, result.batches) == (2, 54_319, 4)
        # Every beat carries both counts, so a retried attempt can continue both.
        assert beats and all(len(beat) == 2 for beat in beats), beats

    async def test_a_retried_attempt_continues_the_edge_count_too(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        graph = MagicMock()
        graph.purge_project_data_batch = AsyncMock(side_effect=[
            PurgeProjectDataBatchResponse(edges_deleted_count=500, phase="base-edges"),
            PurgeProjectDataBatchResponse(done=True),
        ])
        env = ActivityEnvironment()
        env.info = dataclasses.replace(env.info, heartbeat_details=[120_000, 40_000])
        with _stubs(monkeypatch, GraphServiceStub=graph):
            result = await env.run(
                project_purge.purge_project_graph, GraphPurgeRequest(project_id=PID, scope="all"),
            )
        assert (result.deleted, result.edges_deleted) == (120_000, 40_500)

    async def test_a_clear_reports_what_it_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with _stubs(monkeypatch, GraphServiceStub=_Batches(12)):
            result = await ActivityEnvironment().run(
                project_purge.purge_project_graph,
                GraphPurgeRequest(project_id=PID, scope="analysis"),
            )
        assert (result.deleted, result.kept) == (12, 7)

    @pytest.mark.parametrize(
        "answers",
        [
            [PurgeProjectDataBatchResponse(deleted_count=0, phase="base")],
            [PurgeProjectDataBatchResponse(deleted_count=0, phase="unlabelled")] * 25,
        ],
        ids=["nothing-deleted-outside-labelling", "labelling-without-end"],
    )
    async def test_an_answer_that_cannot_end_the_purge_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, answers: list[PurgeProjectDataBatchResponse],
    ) -> None:
        graph = MagicMock()
        graph.purge_project_data_batch = AsyncMock(side_effect=answers)
        with _stubs(monkeypatch, GraphServiceStub=graph), pytest.raises(RuntimeError):
            await ActivityEnvironment().run(
                project_purge.purge_project_graph, GraphPurgeRequest(project_id=PID, scope="all"),
            )


class TestTheFiles:
    def _world(self, tmp_path: Path) -> tuple[Path, Path, list[Path]]:
        volume = tmp_path / "clones"
        developer_tree = tmp_path / "projects" / "their-repo"
        (developer_tree / "src").mkdir(parents=True)
        (developer_tree / "src" / "main.py").write_text("print('mine')\n")
        root = volume / PID
        (root / "forge-repo" / ".git").mkdir(parents=True)
        (root / "forge-repo" / "README.md").write_text("x")
        # A local project's repository IS a link to the developer's own working tree.
        (root / "local-repo").symlink_to(developer_tree)
        staged = [StagingArea(volume, area).path(PID) for area in ALL_AREAS]
        for directory in staged:
            directory.mkdir(parents=True)
            (directory / "blob").write_text("x")
        (volume / OTHER / "repo").mkdir(parents=True)
        return volume, developer_tree, staged

    async def test_the_project_goes_and_nothing_else_does(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        volume, developer_tree, staged = self._world(tmp_path)
        monkeypatch.setattr(project_purge.settings, "clones_dir", volume)

        removal = await ActivityEnvironment().run(project_purge.remove_project_disk, PID)

        assert not (volume / PID).exists()
        assert not any(d.exists() for d in staged)
        assert (developer_tree / "src" / "main.py").read_text() == "print('mine')\n"
        assert (volume / OTHER / "repo").is_dir()
        assert str(volume / PID) in removal.removed and removal.refused == []

    async def test_a_root_that_is_itself_a_link_is_unlinked_not_followed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        volume = tmp_path / "clones"
        volume.mkdir()
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "keep").write_text("x")
        (volume / PID).symlink_to(outside)
        monkeypatch.setattr(project_purge.settings, "clones_dir", volume)

        await ActivityEnvironment().run(project_purge.remove_project_disk, PID)

        assert not os.path.lexists(volume / PID)
        assert (outside / "keep").exists()

    async def test_an_id_that_is_not_a_project_id_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(project_purge.settings, "clones_dir", tmp_path)
        with pytest.raises(ValueError):
            await ActivityEnvironment().run(project_purge.remove_project_disk, "../etc")


class TestTheArchiveAndTheVectors:
    async def test_everyone_s_drafts_are_archived_under_the_project_s_name(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = MagicMock()
        state.get_project = AsyncMock(return_value=GetProjectResponse(
            project=Project(id=PID, name="keycloak", company_id="co-1"),
        ))
        state.save_project_archive = AsyncMock(return_value=ProjectArchiveInfo(
            id="arch-1", knowledge_entries=14, conventions=29, bundle_bytes=3,
        ))
        rag = MagicMock()
        rag.export_project_knowledge = AsyncMock(return_value=ExportProjectKnowledgeResponse(
            bundle=b"{}\n", convention_count=29, knowledge_entry_count=14,
        ))
        with _stubs(monkeypatch, StateServiceStub=state, RagServiceStub=rag):
            result = await ActivityEnvironment().run(
                project_purge.archive_project_knowledge,
                ArchiveRequest(project_id=PID, requested_by="admin-1"),
            )

        export = rag.export_project_knowledge.await_args.args[0]
        assert export.include_all_drafts and export.caller_user_id == "admin-1"
        saved = state.save_project_archive.await_args.args[0]
        assert (saved.project_name, saved.company_id, saved.reason) == ("keycloak", "co-1", "delete")
        assert saved.bundle == b"{}\n" and (saved.knowledge_entries, saved.conventions) == (14, 29)
        assert result.archive_id == "arch-1"

    @pytest.mark.parametrize(
        ("analysis_only", "expected"),
        [(True, ANALYSIS_COLLECTIONS), (False, SEARCHABLE_COLLECTIONS)],
    )
    async def test_a_clear_keeps_the_knowledge_collection(
        self, monkeypatch: pytest.MonkeyPatch, analysis_only: bool, expected: tuple[str, ...],
    ) -> None:
        vector = MagicMock()
        vector.delete_project_data = AsyncMock(return_value=DeleteProjectDataResponse(deleted_count=9))
        with _stubs(monkeypatch, VectorServiceStub=vector):
            deleted = await ActivityEnvironment().run(
                project_purge.purge_project_vectors,
                VectorPurgeRequest(project_id=PID, analysis_only=analysis_only),
            )
        asked = vector.delete_project_data.await_args.args[0]
        assert list(asked.collection_names) == list(expected) and deleted == 9
        assert (KNOWLEDGE_COLLECTION in asked.collection_names) is not analysis_only


#: The clock every time-judging activity here runs under (`_FrozenDatetime`). A mark's age
#: read against the real clock drifts with how long the suite has run since import: in the
#: full unit run of 2026-09-29 the "fresh" mark was past the 15-minute grace by the time its
#: test ran, and the activity named it stalled.
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


class TestAStalledPurgeIsNamed:
    """A marker whose run is gone and that says nothing would read "deleting" forever (ADR-180)."""

    OLD = int((NOW - timedelta(hours=2)).timestamp())
    FRESH = int(NOW.timestamp())

    def _world(
        self, monkeypatch: pytest.MonkeyPatch, projects: list[Project], runs: dict[str, str],
    ) -> MagicMock:
        from temporalio.client import WorkflowExecutionStatus
        from temporalio.service import RPCError, RPCStatusCode

        state = MagicMock()
        state.list_projects = AsyncMock(return_value=ListProjectsResponse(
            projects=projects,
            pagination=PaginatedResponse(total=len(projects), page=1, page_size=500),
        ))
        state.set_project_purge_error = AsyncMock()

        def handle(workflow_id: str) -> MagicMock:
            h = MagicMock()
            status = runs.get(workflow_id)
            if status is None:
                h.describe = AsyncMock(side_effect=RPCError("not found", RPCStatusCode.NOT_FOUND, b""))
            else:
                described = MagicMock()
                described.status = WorkflowExecutionStatus[status]
                h.describe = AsyncMock(return_value=described)
            return h

        client = MagicMock()
        client.get_workflow_handle = MagicMock(side_effect=handle)
        monkeypatch.setattr(project_purge, "_resolve_temporal_client", lambda: client)
        monkeypatch.setattr(project_purge, "datetime", _FrozenDatetime)
        return state

    def _project(self, pid: str, kind: str = "", *, at: int = 0, error: str = "") -> Project:
        from ai_council_proto.ai_council.state.v1 import ProjectPurge

        purge = ProjectPurge(kind=kind, requested_at=at or self.OLD, error=error) if kind else ProjectPurge()
        return Project(id=pid, name=pid, purge=purge)

    async def test_only_a_run_that_is_gone_is_named(self, monkeypatch: pytest.MonkeyPatch) -> None:
        running = "33333333-3333-3333-3333-333333333333"
        fresh = "44444444-4444-4444-4444-444444444444"
        named = "55555555-5555-5555-5555-555555555555"
        finished = "66666666-6666-6666-6666-666666666666"
        state = self._world(
            monkeypatch,
            [
                self._project(PID, "delete"),                      # no run at all
                self._project(running, "delete"),                  # its run is going
                self._project(fresh, "delete", at=self.FRESH),     # inside the grace window
                self._project(named, "delete", error="already said why"),
                self._project(finished, "clear"),                  # its run ended, marker stayed
                self._project(OTHER),                              # no purge
            ],
            {
                project_purge_workflow_id(running, "delete"): "RUNNING",
                project_purge_workflow_id(finished, "clear"): "COMPLETED",
            },
        )
        with _stubs(monkeypatch, StateServiceStub=state):
            result = await ActivityEnvironment().run(project_purge.name_stalled_purges)

        named_ids = [c.args[0].project_id for c in state.set_project_purge_error.await_args_list]
        assert sorted(named_ids) == sorted([PID, finished])
        errors = {c.args[0].project_id: c.args[0].error for c in state.set_project_purge_error.await_args_list}
        assert "asking again" in errors[PID].lower()
        assert "completed" in errors[finished].lower()
        # Judged: the three old enough — the fresh one and the named one are not looked at.
        assert sorted(result.named) == sorted([PID, finished]) and result.checked == 3

    async def test_a_temporal_that_cannot_be_asked_names_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Not knowing whether a run is alive is not evidence that it is dead."""
        from temporalio.service import RPCError, RPCStatusCode

        state = self._world(monkeypatch, [self._project(PID, "delete")], {})
        client = MagicMock()
        client.get_workflow_handle = MagicMock(return_value=MagicMock(
            describe=AsyncMock(side_effect=RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")),
        ))
        monkeypatch.setattr(project_purge, "_resolve_temporal_client", lambda: client)
        with _stubs(monkeypatch, StateServiceStub=state):
            result = await ActivityEnvironment().run(project_purge.name_stalled_purges)
        state.set_project_purge_error.assert_not_awaited()
        assert result.named == [] and result.unknown == [PID]


class TestTheEndOfAClear:
    async def _finish(
        self, monkeypatch: pytest.MonkeyPatch, finish: ClearFinish,
    ) -> ClearProjectPurgeRequest:
        state = MagicMock()
        state.clear_project_purge = AsyncMock(return_value=Project(id=PID))
        with _stubs(monkeypatch, StateServiceStub=state):
            await ActivityEnvironment().run(project_purge.finish_project_clear, finish)
        sent = state.clear_project_purge.await_args.args[0]
        # Through the wire, as state-service will read it.
        return ClearProjectPurgeRequest().parse(bytes(sent))

    async def test_it_hands_state_what_was_counted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        got = await self._finish(monkeypatch, ClearFinish(
            project_id=PID, requested_by="admin-1", nodes_deleted=289_731, nodes_kept=2_917,
            nodes_kept_authored=2_693, points_deleted=41_022,
        ))
        assert got.project_id == PID
        assert (
            got.outcome.requested_by, got.outcome.nodes_deleted, got.outcome.nodes_kept,
            got.outcome.nodes_kept_authored, got.outcome.points_deleted,
        ) == ("admin-1", 289_731, 2_917, 2_693, 41_022)

    async def test_a_clear_that_found_nothing_is_a_measured_zero(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        got = await self._finish(monkeypatch, ClearFinish(project_id=PID))
        assert betterproto.serialized_on_wire(got.outcome)
        assert got.outcome.nodes_deleted == 0


QUIET = 7 * 86_400


def _described(**fields: Any) -> DescribeProjectScopeResponse:  # noqa: ANN401
    return DescribeProjectScopeResponse(**{"project_id": PID, "nodes": 10, **fields})


class TestTheVerdict:
    def test_quiet_and_unauthored_is_purgeable(self) -> None:
        verdict, reason = judge_orphan(
            _described(last_write="2026-09-01T00:00:00"), now=NOW, quiet_seconds=QUIET,
        )
        assert verdict == VERDICT_PURGEABLE and "27 days" in reason

    def test_written_inside_the_window_is_too_recent(self) -> None:
        verdict, _ = judge_orphan(
            _described(last_write="2026-09-28T09:00:00"), now=NOW, quiet_seconds=QUIET,
        )
        assert verdict == VERDICT_TOO_RECENT

    def test_authored_content_is_never_purgeable_whatever_its_age(self) -> None:
        verdict, _ = judge_orphan(
            _described(authored_nodes=43, last_write="2020-01-01T00:00:00"),
            now=NOW, quiet_seconds=QUIET,
        )
        assert verdict == VERDICT_HAS_AUTHORED

    @pytest.mark.parametrize("written", ["", "garbage"])
    def test_an_age_that_cannot_be_shown_is_not_quiet(self, written: str) -> None:
        verdict, _ = judge_orphan(_described(last_write=written), now=NOW, quiet_seconds=QUIET)
        assert verdict == VERDICT_TOO_RECENT


class TestTheOrphanReport:
    def _graph(self, scopes: dict[str, DescribeProjectScopeResponse]) -> MagicMock:
        graph = MagicMock()
        graph.list_project_scopes = AsyncMock(return_value=ListProjectScopesResponse(scopes=[
            ProjectScopeSize(project_id=pid, nodes=d.nodes) for pid, d in scopes.items()
        ]))

        async def describe(request: Any) -> DescribeProjectScopeResponse:  # noqa: ANN401
            return scopes[request.project_id]

        graph.describe_project_scope = describe
        return graph

    def _state(self, live: list[str], lookups: dict[str, Any]) -> MagicMock:
        state = MagicMock()

        async def list_projects(request: Any) -> ListProjectsResponse:  # noqa: ANN401
            page, size = request.pagination.page, request.pagination.page_size
            chunk = live[(page - 1) * size: page * size]
            return ListProjectsResponse(
                projects=[Project(id=pid) for pid in chunk],
                pagination=PaginatedResponse(total=len(live), page=page, page_size=size),
            )

        async def get_project(request: Any) -> GetProjectResponse:  # noqa: ANN401
            answer = lookups[request.id]
            if isinstance(answer, BaseException):
                raise answer
            return GetProjectResponse(project=Project(id=request.id))

        state.list_projects = list_projects
        state.get_project = get_project
        state.record_orphan_sweep = AsyncMock()
        return state

    async def test_only_a_confirmed_absence_is_judged(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        old = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
        # 1 200 live projects: the one that matters sits past the first page of 500.
        live = [f"live-{i:04d}" for i in range(1_199)] + ["late-live"]
        scopes = {
            "late-live": _described(project_id="late-live", last_write=old),
            "gone-quiet": _described(project_id="gone-quiet", last_write=old),
            "gone-authored": _described(project_id="gone-authored", authored_nodes=43, last_write=old),
            "unanswered": _described(project_id="unanswered", last_write=old),
            "came-back": _described(project_id="came-back", last_write=old),
        }
        not_found = grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "project not found")
        lookups = {
            "gone-quiet": not_found, "gone-authored": not_found,
            "unanswered": grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, "down"),
            "came-back": None,  # created after the listing was read
        }
        state = self._state(live, lookups)
        monkeypatch.setattr(project_purge, "datetime", _FrozenDatetime)
        with _stubs(monkeypatch, GraphServiceStub=self._graph(scopes), StateServiceStub=state):
            result = await ActivityEnvironment().run(project_purge.sweep_orphan_data)

        report = state.record_orphan_sweep.await_args.args[0]
        verdicts = {o.project_id: o.verdict for o in report.orphans}
        assert verdicts == {
            "gone-quiet": VERDICT_PURGEABLE,
            "gone-authored": VERDICT_HAS_AUTHORED,
            "unanswered": VERDICT_UNCONFIRMED,
        }
        assert (report.scopes_seen, report.live_projects) == (5, 1_200)
        assert (result.orphans, result.purgeable) == (3, 1)

    async def test_a_look_that_failed_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        graph = MagicMock()
        graph.list_project_scopes = AsyncMock(side_effect=OSError("graph-service unreachable"))
        state = self._state([], {})
        with (
            _stubs(monkeypatch, GraphServiceStub=graph, StateServiceStub=state),
            pytest.raises(OSError),
        ):
            await ActivityEnvironment().run(project_purge.sweep_orphan_data)
        report = state.record_orphan_sweep.await_args.args[0]
        assert "graph-service unreachable" in report.failure


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:  # noqa: ANN401
        return NOW if tz else NOW.replace(tzinfo=None)
