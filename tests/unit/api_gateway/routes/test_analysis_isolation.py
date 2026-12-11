"""Project-isolation gates on the /analysis routes (ADR-041 phase 3.3.c).

Regression for the pre-fix hole where ANY logged-in user could start, inspect,
or cancel analysis of ANY project by guessing its UUID — the orchestrator /
state RPCs were forwarded a body-supplied (start) or job-derived (progress /
cancel) project_id with no tenant/permission check.

Gates:
  * POST   /analysis           → quality:edit on body.project_id
  * GET    /analysis/{job_id}   → quality:view on the job's project
  * POST   /analysis/{job_id}/cancel → quality:edit on the job's project
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import AnalysisJob, JobStatus
from api_gateway.authz_cache import permission_cache
from api_gateway.routes.analysis import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

JOB_ID = "00000000-0000-0000-0000-0000000000aa"
PROJECT_ID = "p1"


@dataclass
class _Project:
    id: str = PROJECT_ID
    owner_id: str = "owner-x"  # never the caller → owner bypass off
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _job(project_id: str = PROJECT_ID, notices: list[str] | None = None) -> AnalysisJob:
    # The REAL proto message, not a lookalike: a hand-built double lists the fields its author
    # remembered, and the route reads every field the producer carries (``notices`` was the
    # one a SimpleNamespace here did not have). Through the wire too: a message built in Python
    # holds its enum as a bare int, while the one the route receives holds a ``JobStatus``.
    built = AnalysisJob(
        id=JOB_ID,
        project_id=project_id,
        status=JobStatus.RUNNING,
        progress=0.5,
        current_layer="L4",
        notices=list(notices or []),
    )
    return AnalysisJob().parse(bytes(built))


def _make_pool(*, project_company: str = "co-1", job_project: str = PROJECT_ID) -> MagicMock:
    pool = MagicMock()
    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(
        return_value=_GetProjectResp(project=_Project(company_id=project_company)),
    )
    pool.state.get_job = AsyncMock(return_value=SimpleNamespace(job=_job(job_project)))
    pool.state.update_job_status = AsyncMock(return_value=SimpleNamespace())
    pool.orchestrator = AsyncMock()
    pool.orchestrator.start_analysis = AsyncMock(
        return_value=SimpleNamespace(job_id="job-123"),
    )
    pool.orchestrator.cancel_analysis = AsyncMock(return_value=SimpleNamespace())
    return pool


def _make_app(
    pool: MagicMock, *, user_role: str = "admin", company_id: str = "co-1",
) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = user_role
        request.state.company_id = company_id
        return await call_next(request)

    app.include_router(router)
    return app


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _allow_feature(feature: str, action: str):  # type: ignore[no-untyped-def]
    async def _check(_pool: object, **kwargs: Any) -> bool:
        return kwargs.get("feature") == feature and kwargs.get("action") == action

    return _check


async def _deny(_pool: object, **_kwargs: Any) -> bool:
    return False


# ---------------------------------------------------------------------------
# POST /analysis  (start)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartAnalysisIsolation:
    async def test_cross_company_hidden_as_404_and_no_rpc(self) -> None:
        # Non-admin in co-1 starts analysis of a co-2 project → 404, orchestrator
        # MUST NOT be called. This is the pre-fix "any user reaches any project".
        pool = _make_pool(project_company="co-2")
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.post("/api/v1/analysis", json={"project_id": PROJECT_ID})
        assert resp.status_code == 404
        pool.orchestrator.start_analysis.assert_not_awaited()

    async def test_in_company_no_permission_denied_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Same-company caller lacking quality:edit → 403, no orchestrator call.
        monkeypatch.setattr(permission_cache, "check", _deny)
        pool = _make_pool()  # project in co-1
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.post("/api/v1/analysis", json={"project_id": PROJECT_ID})
        assert resp.status_code == 403
        pool.orchestrator.start_analysis.assert_not_awaited()

    async def test_gate_is_quality_edit(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A caller granted only quality:VIEW is denied — starting analysis is a
        # write, so the gate is quality:EDIT (mirrors the reanalyze router).
        monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "view"))
        pool = _make_pool()
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.post("/api/v1/analysis", json={"project_id": PROJECT_ID})
        assert resp.status_code == 403
        pool.orchestrator.start_analysis.assert_not_awaited()

    async def test_admin_can_start(self) -> None:
        pool = _make_pool()
        app = _make_app(pool)  # admin
        async with await _client(app) as c:
            resp = await c.post("/api/v1/analysis", json={"project_id": PROJECT_ID})
        assert resp.status_code == 202
        assert resp.json()["job_id"] == "job-123"
        pool.orchestrator.start_analysis.assert_awaited_once()


# ---------------------------------------------------------------------------
# GET /analysis/{job_id}  (progress)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestProgressIsolation:
    async def test_cross_company_job_hidden_as_404_no_data(self) -> None:
        # The job resolves, but its project is in another company → 404 with no
        # job fields leaked into the body.
        pool = _make_pool(project_company="co-2")
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.get(f"/api/v1/analysis/{JOB_ID}")
        assert resp.status_code == 404
        assert "progress_percent" not in resp.text

    async def test_in_company_no_permission_denied_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(permission_cache, "check", _deny)
        pool = _make_pool()
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.get(f"/api/v1/analysis/{JOB_ID}")
        assert resp.status_code == 403
        assert "progress_percent" not in resp.text

    async def test_permitted_viewer_sees_progress(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "view"))
        pool = _make_pool()
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.get(f"/api/v1/analysis/{JOB_ID}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["job_id"] == JOB_ID
        assert body["progress_percent"] == 50
        assert body["notices"] == []

    async def test_a_jobs_notices_reach_the_page(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "view"))
        pool = _make_pool()
        said = ["Knowledge bindings refreshed for 3 of 10 entries this run"]
        pool.state.get_job = AsyncMock(return_value=SimpleNamespace(job=_job(notices=said)))
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.get(f"/api/v1/analysis/{JOB_ID}")
        assert resp.status_code == 200
        assert resp.json()["notices"] == said


# ---------------------------------------------------------------------------
# POST /analysis/{job_id}/cancel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCancelIsolation:
    async def test_cross_company_job_hidden_as_404_no_mutation(self) -> None:
        pool = _make_pool(project_company="co-2")
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.post(f"/api/v1/analysis/{JOB_ID}/cancel")
        assert resp.status_code == 404
        pool.orchestrator.cancel_analysis.assert_not_awaited()
        pool.state.update_job_status.assert_not_awaited()

    async def test_in_company_no_permission_denied_403_no_mutation(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Cancel is a write: a quality:view-only caller is denied.
        monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "view"))
        pool = _make_pool()
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.post(f"/api/v1/analysis/{JOB_ID}/cancel")
        assert resp.status_code == 403
        pool.orchestrator.cancel_analysis.assert_not_awaited()
        pool.state.update_job_status.assert_not_awaited()

    async def test_permitted_editor_can_cancel(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "edit"))
        pool = _make_pool()
        app = _make_app(pool, user_role="user", company_id="co-1")
        async with await _client(app) as c:
            resp = await c.post(f"/api/v1/analysis/{JOB_ID}/cancel")
        assert resp.status_code == 200
        assert resp.json()["status"] == "cancelled"
        pool.orchestrator.cancel_analysis.assert_awaited_once()
        pool.state.update_job_status.assert_awaited_once()

    async def test_unknown_job_still_404(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        pool = _make_pool()
        pool.state.get_job = AsyncMock(
            side_effect=GRPCError(GRPCStatus.NOT_FOUND, "gone"),
        )
        app = _make_app(pool)  # admin
        async with await _client(app) as c:
            resp = await c.post(f"/api/v1/analysis/{JOB_ID}/cancel")
        assert resp.status_code == 404
        pool.orchestrator.cancel_analysis.assert_not_awaited()
