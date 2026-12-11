"""The orchestrator's purge RPCs, and the analysis refused while a purge holds a project (ADR-180).

* ``PurgeProject`` marks the project FIRST — state-service's refusal (a different kind running,
  no such project) reaches the caller as it was said, and no run is started for a purge nobody
  can see; the same purge asked for again attaches rather than starting a rival;
* ``PurgeOrphanScope`` re-checks what the report judged, at the moment of the click: the project
  must be NOT_FOUND by id, the scope must hold nothing authored, and must have been quiet;
* ``StartAnalysis`` is refused for a project being deleted, and for one being cleared unless the
  clear has failed — an analysis started under a purge writes what the purge is deleting.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.graph.v1 import DescribeProjectScopeResponse
from ai_council_proto.ai_council.orchestrator.v1 import (
    PurgeOrphanScopeRequest,
    PurgeProjectRequest,
    StartAnalysisRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob,
    CreateJobResponse,
    GetProjectResponse,
    Project,
    ProjectPurge,
)
from orchestrator_service import servicer as mod
from orchestrator_service.servicer import OrchestratorServiceImpl
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

pytestmark = pytest.mark.asyncio

PID = "11111111-1111-1111-1111-111111111111"
_NOT_FOUND = grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "project not found")


def _client(*, running: bool | None) -> MagicMock:
    handle = MagicMock()
    if running is None:
        handle.describe = AsyncMock(side_effect=RPCError("not found", RPCStatusCode.NOT_FOUND, b""))
    else:
        described = MagicMock()
        described.status = (
            WorkflowExecutionStatus.RUNNING if running else WorkflowExecutionStatus.FAILED
        )
        handle.describe = AsyncMock(return_value=described)
    client = MagicMock()
    client.get_workflow_handle = MagicMock(return_value=handle)
    client.start_workflow = AsyncMock()
    return client


def _stubs(monkeypatch: pytest.MonkeyPatch, **by_class: Any) -> None:  # noqa: ANN401
    def fake_create_stub(stub_cls: type, _host: str, **_kwargs: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
        return by_class[stub_cls.__name__], MagicMock()

    monkeypatch.setattr(mod, "create_stub", fake_create_stub)
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())


class TestPurgeProject:
    async def test_it_marks_the_project_then_starts_the_run(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = MagicMock()
        state.set_project_purge = AsyncMock(
            return_value=Project(id=PID, name="keycloak", company_id="co-1"),
        )
        _stubs(monkeypatch, StateServiceStub=state)
        client = _client(running=None)

        resp = await OrchestratorServiceImpl(temporal_client=client).purge_project(  # type: ignore[arg-type]
            PurgeProjectRequest(project_id=PID, kind="delete", requested_by="admin-1"),
        )

        marked = state.set_project_purge.await_args.args[0]
        assert (marked.kind, marked.requested_by) == ("delete", "admin-1")
        started = client.start_workflow.await_args
        assert started.args[1].company_id == "co-1" and started.kwargs["id"] == resp.workflow_id
        assert resp.started and resp.workflow_id == f"project-purge-delete-{PID}"

    async def test_asking_again_attaches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        state = MagicMock()
        state.set_project_purge = AsyncMock(return_value=Project(id=PID))
        _stubs(monkeypatch, StateServiceStub=state)
        client = _client(running=True)

        resp = await OrchestratorServiceImpl(temporal_client=client).purge_project(  # type: ignore[arg-type]
            PurgeProjectRequest(project_id=PID, kind="clear"),
        )

        assert resp.started is False
        client.start_workflow.assert_not_awaited()

    async def test_a_refusal_of_the_mark_starts_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = MagicMock()
        state.set_project_purge = AsyncMock(side_effect=grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION, "the project is being cleared; wait",
        ))
        _stubs(monkeypatch, StateServiceStub=state)
        client = _client(running=None)

        with pytest.raises(grpclib.GRPCError) as exc:
            await OrchestratorServiceImpl(temporal_client=client).purge_project(  # type: ignore[arg-type]
                PurgeProjectRequest(project_id=PID, kind="delete"),
            )

        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "being cleared" in str(exc.value.message)
        client.start_workflow.assert_not_awaited()

    async def test_a_run_that_could_not_start_is_written_on_the_project(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The mark is already set; without its reason the project would read "deleting" with no
        run behind it and no way to ask again."""
        state = MagicMock()
        state.set_project_purge = AsyncMock(return_value=Project(id=PID, name="keycloak"))
        state.set_project_purge_error = AsyncMock()
        _stubs(monkeypatch, StateServiceStub=state)
        client = _client(running=None)
        client.start_workflow = AsyncMock(
            side_effect=RPCError("frontend unavailable", RPCStatusCode.UNAVAILABLE, b""),
        )

        with pytest.raises(grpclib.GRPCError) as exc:
            await OrchestratorServiceImpl(temporal_client=client).purge_project(  # type: ignore[arg-type]
                PurgeProjectRequest(project_id=PID, kind="delete", requested_by="admin-1"),
            )

        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        written = state.set_project_purge_error.await_args.args[0]
        assert written.project_id == PID
        assert "could not be started" in written.error and "frontend unavailable" in written.error

    @pytest.mark.parametrize("kind", ["", "erase"])
    async def test_an_unknown_kind_is_refused_before_anything(
        self, monkeypatch: pytest.MonkeyPatch, kind: str,
    ) -> None:
        state = MagicMock()
        state.set_project_purge = AsyncMock()
        _stubs(monkeypatch, StateServiceStub=state)
        with pytest.raises(grpclib.GRPCError) as exc:
            await OrchestratorServiceImpl(temporal_client=_client(running=None)).purge_project(  # type: ignore[arg-type]
                PurgeProjectRequest(project_id=PID, kind=kind),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        state.set_project_purge.assert_not_awaited()


def _scope(**fields: Any) -> DescribeProjectScopeResponse:  # noqa: ANN401
    old = (datetime.now(UTC) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
    return DescribeProjectScopeResponse(**{"project_id": PID, "nodes": 78_204, "last_write": old, **fields})


class TestPurgeOrphanScope:
    def _world(
        self, monkeypatch: pytest.MonkeyPatch, *, lookup: Any, scope: DescribeProjectScopeResponse,  # noqa: ANN401
    ) -> MagicMock:
        state = MagicMock()
        if isinstance(lookup, BaseException):
            state.get_project = AsyncMock(side_effect=lookup)
        else:
            state.get_project = AsyncMock(return_value=GetProjectResponse(project=Project(id=PID)))
        graph = MagicMock()
        graph.describe_project_scope = AsyncMock(return_value=scope)
        _stubs(monkeypatch, StateServiceStub=state, GraphServiceStub=graph)
        return _client(running=None)

    async def test_a_quiet_unauthored_orphan_is_purged(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        client = self._world(monkeypatch, lookup=_NOT_FOUND, scope=_scope())
        resp = await OrchestratorServiceImpl(temporal_client=client).purge_orphan_scope(  # type: ignore[arg-type]
            PurgeOrphanScopeRequest(project_id=PID, confirmed_by="admin-1"),
        )
        assert resp.started and resp.workflow_id == f"orphan-purge-{PID}"

    @pytest.mark.parametrize(
        ("lookup", "scope", "status", "words"),
        [
            (None, _scope(), grpclib.const.Status.FAILED_PRECONDITION, "exists"),
            (grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, "down"), _scope(),
             grpclib.const.Status.UNAVAILABLE, "did not confirm"),
            (_NOT_FOUND, _scope(authored_nodes=43), grpclib.const.Status.FAILED_PRECONDITION,
             "authored node"),
            (_NOT_FOUND, _scope(last_write=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")),
             grpclib.const.Status.FAILED_PRECONDITION, "quiet window"),
            (_NOT_FOUND, _scope(nodes=0), grpclib.const.Status.NOT_FOUND, "nothing is left"),
        ],
        ids=["project-exists", "absence-unconfirmed", "authored", "too-recent", "already-empty"],
    )
    async def test_every_condition_is_checked_again_at_the_click(
        self,
        monkeypatch: pytest.MonkeyPatch,
        lookup: Any,  # noqa: ANN401
        scope: DescribeProjectScopeResponse,
        status: grpclib.const.Status,
        words: str,
    ) -> None:
        client = self._world(monkeypatch, lookup=lookup, scope=scope)
        with pytest.raises(grpclib.GRPCError) as exc:
            await OrchestratorServiceImpl(temporal_client=client).purge_orphan_scope(  # type: ignore[arg-type]
                PurgeOrphanScopeRequest(project_id=PID),
            )
        assert exc.value.status == status
        assert words in str(exc.value.message)
        client.start_workflow.assert_not_awaited()


class TestAnAnalysisUnderAPurge:
    def _servicer(self, monkeypatch: pytest.MonkeyPatch, purge: ProjectPurge) -> tuple[Any, MagicMock]:  # noqa: ANN401
        state = MagicMock()
        state.get_project = AsyncMock(
            return_value=GetProjectResponse(project=Project(id=PID, purge=purge)),
        )
        state.create_job = AsyncMock(return_value=CreateJobResponse(job=AnalysisJob(id="job-1")))
        _stubs(monkeypatch, StateServiceStub=state)
        client = _client(running=None)
        return OrchestratorServiceImpl(temporal_client=client), client  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "purge",
        [
            ProjectPurge(kind="delete"),
            ProjectPurge(kind="delete", error="the graph purge ran out of time"),
            ProjectPurge(kind="clear"),
        ],
        ids=["deleting", "deletion-failed", "clearing"],
    )
    async def test_it_is_refused_while_the_purge_holds_the_project(
        self, monkeypatch: pytest.MonkeyPatch, purge: ProjectPurge,
    ) -> None:
        servicer, client = self._servicer(monkeypatch, purge)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.start_analysis(StartAnalysisRequest(project_id=PID))
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        client.start_workflow.assert_not_awaited()

    @pytest.mark.parametrize(
        "purge",
        [ProjectPurge(), ProjectPurge(kind="clear", error="vector store unreachable")],
        ids=["no-purge", "clear-failed"],
    )
    async def test_it_runs_otherwise(
        self, monkeypatch: pytest.MonkeyPatch, purge: ProjectPurge,
    ) -> None:
        servicer, client = self._servicer(monkeypatch, purge)
        resp = await servicer.start_analysis(StartAnalysisRequest(project_id=PID))
        assert resp.job_id == "job-1"
        client.start_workflow.assert_awaited_once()
