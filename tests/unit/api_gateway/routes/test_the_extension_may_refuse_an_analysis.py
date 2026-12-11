"""Starting an analysis asks the gateway extension about the caller's company (ADR-230).

`POST /api/v1/analysis` calls `api_gateway.dependencies.admit_company_work` after the project
permission and before the orchestrator: an extension that refuses the company stops the
workflow from starting, and the open gateway lets it start.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.extension import GatewayExtension
from api_gateway.routes.analysis import router
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient, Response

from tests.unit.api_gateway.authz_stubs import stub_permissions


@dataclass
class _Project:
    id: str = "p1"
    owner_id: str = "owner-x"
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


class _Refuses(GatewayExtension):
    async def admit_company_work(self, company_id: str) -> None:
        raise HTTPException(status_code=403, detail=f"refused for {company_id}")


def _app(extension: GatewayExtension) -> tuple[FastAPI, MagicMock]:
    orchestrator = MagicMock()
    orchestrator.start_analysis = AsyncMock(
        return_value=SimpleNamespace(job_id="job-123", workflow_id="wf-1"),
    )
    pool = MagicMock()
    pool.orchestrator = orchestrator
    pool.state = AsyncMock()
    pool.state.get_project = AsyncMock(return_value=_GetProjectResp())
    app = FastAPI()
    app.state.grpc_pool = pool
    app.state.extension = extension

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "member-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, orchestrator


async def _post(app: FastAPI) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        return await client.post("/api/v1/analysis", json={"project_id": "p1"})


@pytest.mark.asyncio
async def test_a_refused_company_starts_no_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "quality")])
    app, orchestrator = _app(_Refuses())

    response = await _post(app)

    assert response.status_code == 403
    assert response.json()["detail"] == "refused for co-1"
    orchestrator.start_analysis.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_open_gateway_starts_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the same member, the same project, the contract's own admission."""
    stub_permissions(monkeypatch, allow=[("project_feature", "quality")])
    app, orchestrator = _app(GatewayExtension())

    response = await _post(app)

    assert response.status_code == 202
    orchestrator.start_analysis.assert_awaited_once()
