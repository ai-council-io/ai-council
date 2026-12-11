"""Tests for the task-local analysis REST endpoints (T11.5.c.2.c).

Coverage: happy path + auth + ownership + grpc-error translation for:
  POST /api/v1/tasks/{id}/analysis  → orchestrator.StartTaskAnalysis
  GET  /api/v1/tasks/{id}/analysis  → task_workspace.GetTaskAnalysisReport

Focused test file (not extending ``test_tasks.py``'s builder) — the analysis
surface is decoupled from the rest of the task lifecycle, so a small local
``_make_app`` keeps the tests readable (mirrors test_tasks_dev_server.py).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Test doubles for proto messages
# ---------------------------------------------------------------------------


@dataclass
class _ProtoTask:
    id: str = "t-1"
    user_id: str = "user-1"
    vm_id: str = "vm-1"
    project_id: str = "p-1"
    base_commit: str = "base0"


@dataclass
class _GetTaskResp:
    task: _ProtoTask = field(default_factory=_ProtoTask)


@dataclass
class _ProtoProject:
    id: str = "p-1"
    languages: list[str] = field(default_factory=lambda: ["Python", "TypeScript"])


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


@dataclass
class _StartTaskAnalysisResp:
    workflow_id: str = "task-analysis-t-1"


@dataclass
class _TaskSmell:
    smell_type: str = "dup_code"
    severity: str = "high"
    category: str = "design"
    description: str = "x"
    entity_fqn: str = "p::class/New"
    file_path: str = ""


@dataclass
class _TaskAnalysisDelta:
    added: list[_TaskSmell] = field(default_factory=lambda: [_TaskSmell()])
    resolved: list[_TaskSmell] = field(default_factory=list)
    unchanged_count: int = 1
    main_smell_count: int = 1
    task_smell_count: int = 2
    delta_available: bool = True


@dataclass
class _TaskAnalysisReport:
    task_id: str = "t-1"
    project_id: str = "p-1"
    head_sha: str = "head-1"
    base_commit: str = "base0"
    generated_at: str = "2026-05-28T00:00:00+00:00"
    computed_at: str = "2026-05-28T00:01:00+00:00"
    report_json: str = field(
        default_factory=lambda: json.dumps(
            {"format_version": "1.1", "summary": {"smells": 2}},
        ),
    )
    delta: _TaskAnalysisDelta = field(default_factory=_TaskAnalysisDelta)


@dataclass
class _GetTaskAnalysisReportResp:
    report: _TaskAnalysisReport = field(default_factory=_TaskAnalysisReport)


@dataclass
class _GetTaskAnalysisStatusResp:
    status: str = "not_found"


# ---------------------------------------------------------------------------
# App builder
# ---------------------------------------------------------------------------


def _make_app(  # noqa: PLR0913 — keyword-only stub-injection helper
    *,
    get_task_return: _GetTaskResp | None = None,
    get_task_exc: BaseException | None = None,
    get_project_return: _GetProjectResp | None = None,
    get_project_exc: BaseException | None = None,
    start_return: _StartTaskAnalysisResp | None = None,
    start_exc: BaseException | None = None,
    report_return: _GetTaskAnalysisReportResp | None = None,
    report_exc: BaseException | None = None,
    status_return: _GetTaskAnalysisStatusResp | None = None,
    status_exc: BaseException | None = None,
    user_id: str | None = "user-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()

    state = AsyncMock()
    state.get_task = AsyncMock(
        return_value=get_task_return or _GetTaskResp(),
        side_effect=get_task_exc,
    )
    state.get_project = AsyncMock(
        return_value=get_project_return or _GetProjectResp(),
        side_effect=get_project_exc,
    )
    pool.state = state

    orch = AsyncMock()
    orch.start_task_analysis = AsyncMock(
        return_value=start_return or _StartTaskAnalysisResp(),
        side_effect=start_exc,
    )
    orch.get_task_analysis_status = AsyncMock(
        return_value=status_return or _GetTaskAnalysisStatusResp(),
        side_effect=status_exc,
    )
    pool.orchestrator = orch

    tw = AsyncMock()
    tw.get_task_analysis_report = AsyncMock(
        return_value=report_return or _GetTaskAnalysisReportResp(),
        side_effect=report_exc,
    )
    pool.task_workspace = tw

    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{id}/analysis
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartTaskAnalysis:
    async def test_happy_path_returns_202_and_threads_fields(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 202  # noqa: PLR2004
        assert resp.json() == {"workflow_id": "task-analysis-t-1"}
        pool.orchestrator.start_task_analysis.assert_awaited_once()
        proto = pool.orchestrator.start_task_analysis.await_args.args[0]
        assert proto.task_id == "t-1"
        assert proto.project_id == "p-1"
        assert proto.vm_id == "vm-1"
        assert proto.base_commit == "base0"
        # Languages lowered + passed through (apples-to-apples with main).
        assert list(proto.languages) == ["python", "typescript"]

    async def test_unauthenticated_returns_401(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 401  # noqa: PLR2004
        pool.orchestrator.start_task_analysis.assert_not_awaited()

    async def test_non_owner_returns_404(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(user_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 404  # noqa: PLR2004
        pool.orchestrator.start_task_analysis.assert_not_awaited()

    async def test_missing_vm_returns_409(self) -> None:
        """No VM attached → 409: the agent ships the snapshot, so a
        task with no VM can't be analysed."""
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(vm_id="")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 409  # noqa: PLR2004
        pool.orchestrator.start_task_analysis.assert_not_awaited()

    async def test_project_not_found_returns_404(self) -> None:
        app, _pool = _make_app(
            get_project_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no project",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 404  # noqa: PLR2004

    async def test_orchestrator_unavailable_returns_503(self) -> None:
        app, _pool = _make_app(
            start_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "orchestrator down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 503  # noqa: PLR2004

    async def test_empty_languages_passed_through(self) -> None:
        """A project with no detected languages passes an empty list —
        the pipeline auto-detects from file extensions."""
        app, pool = _make_app(
            get_project_return=_GetProjectResp(project=_ProtoProject(languages=[])),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 202  # noqa: PLR2004
        proto = pool.orchestrator.start_task_analysis.await_args.args[0]
        assert list(proto.languages) == []


# ---------------------------------------------------------------------------
# GET /api/v1/tasks/{id}/analysis
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskAnalysis:
    async def test_happy_path_returns_parsed_report_and_delta(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 200  # noqa: PLR2004
        body = resp.json()
        assert body["task_id"] == "t-1"
        assert body["status"] == "completed"
        assert body["head_sha"] == "head-1"
        # report_json parsed into a structured object (not a string).
        assert body["report"] == {"format_version": "1.1", "summary": {"smells": 2}}
        delta = body["delta"]
        assert delta["delta_available"] is True
        assert [s["smell_type"] for s in delta["added"]] == ["dup_code"]
        assert delta["added"][0]["entity_fqn"] == "p::class/New"
        assert delta["unchanged_count"] == 1
        assert delta["main_smell_count"] == 1
        assert delta["task_smell_count"] == 2  # noqa: PLR2004
        # GET does NOT route through orchestrator.
        pool.orchestrator.start_task_analysis.assert_not_awaited()

    async def test_no_report_never_ran_returns_404(self) -> None:
        # No cached report + workflow not_found (never ran) → 404 idle.
        app, pool = _make_app(
            report_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no report",
            ),
            status_return=_GetTaskAnalysisStatusResp(status="not_found"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 404  # noqa: PLR2004
        # The 404 path consulted the orchestrator for the workflow state.
        pool.orchestrator.get_task_analysis_status.assert_awaited_once()

    async def test_no_report_running_returns_404(self) -> None:
        # No cached report + workflow still running → 404 (UI keeps polling).
        app, _pool = _make_app(
            report_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no report",
            ),
            status_return=_GetTaskAnalysisStatusResp(status="running"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 404  # noqa: PLR2004

    async def test_failed_workflow_returns_200_failed(self) -> None:
        # No cached report + workflow failed → 200 status=failed so the UI
        # stops the spinner (the KI-13 fix). report/delta come back empty.
        app, _pool = _make_app(
            report_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no report",
            ),
            status_return=_GetTaskAnalysisStatusResp(status="failed"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 200  # noqa: PLR2004
        body = resp.json()
        assert body["status"] == "failed"
        assert body["task_id"] == "t-1"
        assert body["delta"]["added"] == []

    async def test_completed_without_report_returns_200_failed(self) -> None:
        # Edge: workflow completed but no cached report (persist failed /
        # cache expired) → surfaced as failed so the spinner still stops.
        app, _pool = _make_app(
            report_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no report",
            ),
            status_return=_GetTaskAnalysisStatusResp(status="completed"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 200  # noqa: PLR2004
        assert resp.json()["status"] == "failed"

    async def test_status_query_failure_degrades_to_404(self) -> None:
        # No cached report + the status query itself errors → fail-safe 404
        # (keep polling), never a fabricated failure or a 500.
        app, _pool = _make_app(
            report_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no report",
            ),
            status_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "orch down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 404  # noqa: PLR2004

    async def test_unauthenticated_returns_401(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 401  # noqa: PLR2004
        pool.task_workspace.get_task_analysis_report.assert_not_awaited()

    async def test_non_owner_returns_404(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(user_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 404  # noqa: PLR2004
        pool.task_workspace.get_task_analysis_report.assert_not_awaited()

    async def test_task_workspace_unavailable_returns_503(self) -> None:
        app, _pool = _make_app(
            report_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "tw down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 503  # noqa: PLR2004

    async def test_corrupt_report_json_degrades_to_empty_report(self) -> None:
        """A corrupt cached blob must not 500 the read — surface an empty
        report object so the UI degrades gracefully."""
        app, _pool = _make_app(
            report_return=_GetTaskAnalysisReportResp(
                report=_TaskAnalysisReport(report_json="not json{"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-1/analysis")
        assert resp.status_code == 200  # noqa: PLR2004
        assert resp.json()["report"] == {}
