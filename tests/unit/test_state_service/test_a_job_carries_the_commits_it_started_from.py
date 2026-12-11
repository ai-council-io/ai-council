"""A job's start commits reach the store when sent, are left alone when not, and come back out.

``UpdateJobStatusRequest.commits_json`` is ``optional`` (ADR-203): the orchestrator sends it once,
on the "parsing" update, and every later update — progress, the final COMPLETED — carries none.
"None" must therefore mean "leave", or the final update would wipe what the first one wrote.
Pinned through a real encode/decode, so presence survives the wire.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import JobStatus, UpdateJobStatusRequest
from state_service.models import AnalysisJob, AnalysisStatus
from state_service.project_run_rpcs import _job_to_proto
from state_service.servicer import StateServiceImpl

COMMITS = {
    "keycloak": {
        "sha": "4f0c2a9e" * 5,
        "subject": "Fix the Organizations domain lookup",
        "committed_at": "2026-10-11T09:30:00+02:00",
    },
}


def _job(commits: dict | None) -> AnalysisJob:
    job = AnalysisJob(id="job-1", project_id="proj-1", status=AnalysisStatus.ANALYZING)
    job.started_at = datetime.now(UTC)
    job.commits = commits
    return job


def _servicer(returned: AnalysisJob) -> tuple[StateServiceImpl, MagicMock]:
    repo = MagicMock()
    repo.update_job_status = AsyncMock(return_value=returned)
    return StateServiceImpl(repo), repo


def _over_the_wire(request: UpdateJobStatusRequest) -> UpdateJobStatusRequest:
    return UpdateJobStatusRequest().parse(bytes(request))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sent", "handed_to_the_store"),
    [
        pytest.param(None, None, id="absent-leaves-them"),
        pytest.param(json.dumps(COMMITS), COMMITS, id="sent-writes-them"),
        pytest.param("{not json", None, id="unreadable-leaves-them"),
        pytest.param("[1, 2]", None, id="not-an-object-leaves-them"),
    ],
)
async def test_the_store_is_told_write_or_leave(
    sent: str | None, handed_to_the_store: dict | None,
) -> None:
    servicer, repo = _servicer(_job(handed_to_the_store))
    request = _over_the_wire(UpdateJobStatusRequest(
        id="job-1", status=JobStatus.RUNNING, progress=0.1, current_layer="parsing",
        commits_json=sent,
    ))

    await servicer.update_job_status(request)

    assert repo.update_job_status.await_args.kwargs["commits"] == handed_to_the_store


@pytest.mark.parametrize("stored", [None, COMMITS])
def test_every_read_carries_what_the_store_holds(stored: dict | None) -> None:
    """NULL — a job written before the column, or one stopped before its clone — reads as ""."""
    carried = _job_to_proto(_job(stored)).commits_json
    assert (json.loads(carried) if carried else None) == stored
