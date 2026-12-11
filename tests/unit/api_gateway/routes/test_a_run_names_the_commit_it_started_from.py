"""Both readers of a job name the commit each repository stood on as the run started (ADR-203).

The analysis page (``GET /analysis/{job_id}``) and the history (``GET /projects/{id}/jobs``) read
``AnalysisJob.commits_json`` — the job-field gate keeps it declared on both schemas; here the
VALUE is followed through a real encode/decode of the job: a list, one row per repository in
repository order, and ``null`` when nothing was recorded (a job older than the column, or a run
that stopped before its clone) — never an empty list that would read as "no repositories".
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.state.v1 import AnalysisJob, JobStatus
from api_gateway.authz_cache import permission_cache
from api_gateway.routes.jobs import router as jobs_router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.routes.test_analysis_isolation import (
    JOB_ID,
    PROJECT_ID,
    _allow_feature,
    _client,
    _make_app,
    _make_pool,
)

COMMITS = {
    "web": {"sha": "b" * 40, "subject": "Add the account console",
            "committed_at": "2026-10-10T08:00:00+00:00"},
    "keycloak": {"sha": "a" * 40, "subject": "Fix the Organizations domain lookup",
                 "committed_at": "2026-10-11T09:30:00+02:00"},
}
EXPECTED = [
    {"repo": "keycloak", **COMMITS["keycloak"]},
    {"repo": "web", **COMMITS["web"]},
]


def _job(commits: dict | None) -> AnalysisJob:
    built = AnalysisJob(
        id=JOB_ID, project_id=PROJECT_ID, status=JobStatus.RUNNING, progress=0.1,
        current_layer="parsing", commits_json=json.dumps(commits) if commits else "",
    )
    return AnalysisJob().parse(bytes(built))


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "shown"), [(COMMITS, EXPECTED), (None, None)])
async def test_the_analysis_page_reads_the_start_commits(
    monkeypatch: pytest.MonkeyPatch, stored: dict | None, shown: list | None,
) -> None:
    monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "view"))
    pool = _make_pool()
    pool.state.get_job = AsyncMock(return_value=SimpleNamespace(job=_job(stored)))
    async with await _client(_make_app(pool, user_role="user", company_id="co-1")) as c:
        resp = await c.get(f"/api/v1/analysis/{JOB_ID}")
    assert resp.status_code == 200
    assert resp.json()["commits"] == shown


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "shown"), [(COMMITS, EXPECTED), (None, None)])
async def test_every_history_row_reads_its_start_commits(
    stored: dict | None, shown: list | None,
) -> None:
    pool = _make_pool()
    pool.state.list_jobs = AsyncMock(return_value=SimpleNamespace(
        jobs=[_job(stored)], pagination=SimpleNamespace(total=1),
    ))
    app = FastAPI()
    app.state.grpc_pool = pool
    app.include_router(jobs_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.get(f"/api/v1/projects/{PROJECT_ID}/jobs")
    assert resp.status_code == 200
    assert resp.json()["jobs"][0]["commits"] == shown
