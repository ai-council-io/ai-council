"""A job's progress reaches the store and the reader as the percent the workflow reported.

``UpdateJobStatusRequest.progress`` and ``AnalysisJob.progress`` are proto ``float`` — float32 on
the wire — and 0.9 there is 0.899999976. Truncating it took the value down a point at EACH of the
two conversions: the workflow reported 0.9 for the search index, the store wrote 89, the gateway
read it back as 88, and on 2026-09-30 the analysis page showed "88%" for a run the workflow had
put at 90 (job 61830423, stored ``progress_percent`` 89). 0.65, where the external phase starts,
landed on 64 and read as 63.

The gateway's half is pinned in ``tests/unit/api_gateway/routes/test_analysis_progress_route.py``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import AnalysisJob as ProtoJob
from ai_council_proto.ai_council.state.v1 import JobStatus, UpdateJobStatusRequest
from state_service.models import AnalysisJob, AnalysisStatus
from state_service.project_run_rpcs import _job_to_proto
from state_service.servicer import StateServiceImpl

#: Every progress value the analysis workflow and the worker report, plus the ends.
_REPORTED = [0.0, 0.05, 0.1, 0.2, 0.2375, 0.6125, 0.65, 0.775, 0.9, 1.0]


def _over_the_wire(request: UpdateJobStatusRequest) -> UpdateJobStatusRequest:
    return UpdateJobStatusRequest().parse(bytes(request))


@pytest.mark.asyncio
@pytest.mark.parametrize("progress", _REPORTED)
async def test_the_store_is_handed_the_percent_the_workflow_reported(progress: float) -> None:
    repo = MagicMock()
    job = AnalysisJob(id="job-1", project_id="p", status=AnalysisStatus.ANALYZING)
    repo.update_job_status = AsyncMock(return_value=job)
    servicer = StateServiceImpl(repo)

    await servicer.update_job_status(_over_the_wire(UpdateJobStatusRequest(
        id="job-1", status=JobStatus.RUNNING, current_layer="L3", progress=progress,
    )))

    stored = repo.update_job_status.await_args.kwargs["progress_percent"]
    # Within half a point of what was reported — not "equal to round(p * 100)": 0.775 is a tie
    # that float32 delivers as 77.4999…, and 77 and 78 are both honest. Truncation broke the
    # bound by a whole point at 0.9 and 0.65.
    assert abs(stored - progress * 100) <= 0.5


@pytest.mark.parametrize("percent", [0, 5, 10, 20, 61, 65, 78, 90, 100])
def test_a_stored_percent_reads_back_as_itself(percent: int) -> None:
    job = AnalysisJob(id="job-1", project_id="p", status=AnalysisStatus.ANALYZING, progress_percent=percent)
    read = ProtoJob().parse(bytes(_job_to_proto(job)))
    assert round(read.progress * 100) == percent
