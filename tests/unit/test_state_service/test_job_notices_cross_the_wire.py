"""A job's notices reach the store as "replace" or "leave", and come back out on every read.

``UpdateJobStatus`` carries ``notices`` in a wrapper because a repeated field cannot be
``optional``: a running job's progress updates carry no wrapper and must leave the notices the
final update of an earlier attempt wrote, while a final update with nothing to say must be able
to clear them. The repository keeps the two apart only if the servicer hands it ``None`` for one
and ``[]`` for the other — that is what is pinned here, through a real encode/decode of the
request so presence survives the wire.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import JobNotices, JobStatus, UpdateJobStatusRequest
from state_service.models import AnalysisJob, AnalysisStatus
from state_service.project_run_rpcs import _job_to_proto
from state_service.servicer import StateServiceImpl


def _job(notices: list[str] | None) -> AnalysisJob:
    job = AnalysisJob(
        id="job-1", project_id="proj-1", status=AnalysisStatus.COMPLETED, progress_percent=100,
    )
    job.started_at = datetime.now(UTC)
    job.notices = notices
    return job


def _servicer(returned: AnalysisJob) -> tuple[StateServiceImpl, MagicMock]:
    repo = MagicMock()
    repo.update_job_status = AsyncMock(return_value=returned)
    return StateServiceImpl(repo), repo


def _over_the_wire(request: UpdateJobStatusRequest) -> UpdateJobStatusRequest:
    return UpdateJobStatusRequest().parse(bytes(request))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wrapper", "handed_to_the_store"),
    [
        (None, None),
        (JobNotices(items=[]), []),
        (JobNotices(items=["Knowledge bindings refreshed for 3 of 10 entries"]),
         ["Knowledge bindings refreshed for 3 of 10 entries"]),
    ],
)
async def test_the_store_is_told_replace_or_leave(
    wrapper: JobNotices | None, handed_to_the_store: list[str] | None,
) -> None:
    servicer, repo = _servicer(_job(handed_to_the_store))
    request = _over_the_wire(UpdateJobStatusRequest(
        id="job-1", status=JobStatus.COMPLETED, progress=1.0, notices=wrapper,
    ))

    await servicer.update_job_status(request)

    assert repo.update_job_status.await_args.kwargs["notices"] == handed_to_the_store


@pytest.mark.parametrize("stored", [None, [], ["a notice", "another"]])
def test_every_read_carries_what_the_store_holds(stored: list[str] | None) -> None:
    """NULL — a job written before the column existed — reads as "no notices"."""
    assert list(_job_to_proto(_job(stored)).notices) == list(stored or [])
