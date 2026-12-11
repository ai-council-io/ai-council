"""What ``GET /analysis/{job_id}`` tells the analysis page: the percent as stored, and the run's clock.

Two defects of this answer, both measured on the local stand 2026-09-30 (job 61830423):

* **The percent read a point low.** ``AnalysisJob.progress`` is float32 on the wire: a stored 89
  arrives as 0.889999986 and ``int()`` made it 88 — the "88%" on the page for a run the store
  held at 89 (and the workflow had reported at 90; the store's half is pinned in
  ``tests/unit/test_state_service/test_job_progress_survives_the_wire.py``).
* **The page could not say how long a run had been going.** The job carries ``started_at`` and
  ``finished_at``; the response dropped both (classified "the progress page shows progress, not
  timing"), so a search index that ran 38 minutes looked the same at minute 1 and minute 37.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import AnalysisJob, JobStatus
from api_gateway.authz_cache import permission_cache

from tests.unit.api_gateway.routes.test_analysis_isolation import (
    JOB_ID,
    PROJECT_ID,
    _allow_feature,
    _client,
    _make_app,
    _make_pool,
)

#: 2026-09-30 15:00:35 UTC — when job 61830423 started.
_STARTED = 1_790_780_435


def _over_the_wire(job: AnalysisJob) -> AnalysisJob:
    return AnalysisJob().parse(bytes(job))


async def _progress(monkeypatch: pytest.MonkeyPatch, job: AnalysisJob) -> dict[str, object]:
    monkeypatch.setattr(permission_cache, "check", _allow_feature("quality", "view"))
    pool = _make_pool()
    pool.state.get_job = AsyncMock(return_value=SimpleNamespace(job=_over_the_wire(job)))
    async with await _client(_make_app(pool, user_role="user", company_id="co-1")) as c:
        resp = await c.get(f"/api/v1/analysis/{JOB_ID}")
    assert resp.status_code == 200
    return resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [5, 10, 20, 61, 64, 65, 77, 88, 89, 90, 100])
async def test_the_page_reads_the_percent_the_store_holds(
    monkeypatch: pytest.MonkeyPatch, stored: int,
) -> None:
    # state-service sends the stored percent as a fraction (``_job_to_proto``).
    job = AnalysisJob(
        id=JOB_ID, project_id=PROJECT_ID, status=JobStatus.RUNNING,
        progress=stored / 100.0, current_layer="vectorizing",
    )
    assert (await _progress(monkeypatch, job))["progress_percent"] == stored


@pytest.mark.asyncio
async def test_a_running_job_carries_when_it_started(monkeypatch: pytest.MonkeyPatch) -> None:
    job = AnalysisJob(
        id=JOB_ID, project_id=PROJECT_ID, status=JobStatus.RUNNING, progress=0.9,
        current_layer="vectorizing", started_at=Timestamp(seconds=_STARTED),
    )
    body = await _progress(monkeypatch, job)
    assert body["started_at"] == "2026-09-30T15:00:35+00:00"
    assert body["finished_at"] is None


@pytest.mark.asyncio
async def test_a_finished_job_carries_both_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    job = AnalysisJob(
        id=JOB_ID, project_id=PROJECT_ID, status=JobStatus.COMPLETED, progress=1.0,
        started_at=Timestamp(seconds=_STARTED), finished_at=Timestamp(seconds=_STARTED + 1_120),
    )
    body = await _progress(monkeypatch, job)
    assert body["started_at"] == "2026-09-30T15:00:35+00:00"
    assert body["finished_at"] == "2026-09-30T15:19:15+00:00"


@pytest.mark.asyncio
async def test_a_job_that_never_started_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """A queued job has no start: absent, never the epoch."""
    job = AnalysisJob(id=JOB_ID, project_id=PROJECT_ID, status=JobStatus.PENDING)
    body = await _progress(monkeypatch, job)
    assert body["started_at"] is None
    assert body["finished_at"] is None
