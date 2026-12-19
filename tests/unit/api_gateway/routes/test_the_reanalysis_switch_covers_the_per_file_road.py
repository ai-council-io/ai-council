"""The edit hook queues the same project-scoped structural layers as other analyses."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from api_gateway.config import settings
from api_gateway.routes import analysis, reanalyze
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_edit_hook_queues_project_context_only_when_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(settings, "auto_reanalysis_enabled", enabled)
    monkeypatch.setattr(analysis, "admit_company_work", AsyncMock())
    enqueue = AsyncMock(return_value=SimpleNamespace(job_id="analysis-job"))
    app = FastAPI()
    app.include_router(reanalyze.router)
    app.state.grpc_pool = SimpleNamespace(orchestrator=SimpleNamespace(start_analysis=enqueue))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/projects/p1/reanalyze-file", json={"file_path": "src/A.java"})

    assert response.status_code == 202
    if not enabled:
        assert response.json() == {"status": "ignored", "message": "auto-reanalysis disabled"}
        enqueue.assert_not_awaited()
        return

    assert response.json() == {"status": "accepted", "message": "", "job_id": "analysis-job"}
    enqueue.assert_awaited_once()
    assert enqueue.await_args is not None
    request = enqueue.await_args.args[0]
    assert request.project_id == "p1"
    assert list(request.layers) == ["hot"]
    assert not request.changed_files, "the project must supply context for inbound and outbound L3 edges"
