"""Tests for the server-side auto-reanalysis kill-switch on POST /analysis.

The convention-system hooks auto-POST ``/analysis`` with ``changed_files`` on
every turn with uncommitted changes. ``auto_reanalysis_enabled=false`` must make
the SERVER ignore those (without touching users' local hooks), while leaving
manual/UI full analyses (no ``changed_files``) untouched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.config import settings
from api_gateway.routes.analysis import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient, Response


@dataclass
class _Project:
    id: str = "p1"
    owner_id: str = "owner-x"
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


def _make_app() -> tuple[FastAPI, MagicMock]:
    orchestrator = MagicMock()
    orchestrator.start_analysis = AsyncMock(
        return_value=SimpleNamespace(job_id="job-123", workflow_id="wf-1"),
    )
    pool = MagicMock()
    pool.orchestrator = orchestrator
    # start_analysis gates on ``quality:edit`` via ``enforce_project_permission``
    # (ADR-041 phase 3.3.c) before the kill-switch no-op. Resolve a project so the
    # gate can run; the admin auth below bypasses the permission check itself
    # (the prod hook path posts under the admin ``aic_`` token).
    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(return_value=_GetProjectResp())
    app = FastAPI()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = "admin"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, orchestrator


async def _post(app: FastAPI, body: dict) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.post("/api/v1/analysis", json=body)


@pytest.mark.asyncio
class TestAutoReanalysisKillSwitch:
    async def test_disabled_ignores_hook_request_with_changed_files(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", False)
        app, orchestrator = _make_app()
        resp = await _post(app, {"project_id": "p1", "changed_files": ["a.py"]})
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == "ignored"
        assert body["job_id"] == ""
        # The workflow must NOT have been started.
        orchestrator.start_analysis.assert_not_awaited()

    async def test_disabled_still_runs_manual_full_analysis(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # No changed_files = manual/UI full analysis — unaffected by the switch.
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", False)
        app, orchestrator = _make_app()
        resp = await _post(app, {"project_id": "p1"})
        assert resp.status_code == 202
        assert resp.json()["job_id"] == "job-123"
        orchestrator.start_analysis.assert_awaited_once()

    async def test_enabled_runs_hook_request(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "auto_reanalysis_enabled", True)
        app, orchestrator = _make_app()
        resp = await _post(app, {"project_id": "p1", "changed_files": ["a.py"]})
        assert resp.status_code == 202
        assert resp.json()["job_id"] == "job-123"
        orchestrator.start_analysis.assert_awaited_once()
