"""Tests for the enqueue activities that feed ``AnalysisQueueWorkflow``.

These are the seam between a workflow (nightly / poll sweep) or the gRPC
servicer and the per-project queue. They reach Temporal from inside an activity
through the ``_resolve_temporal_client`` seam — the pattern already used by
``activities/task_lifecycle_reconciliation.py``.

``enqueue_and_await_analysis`` is the one the nightly sweep holds under its
``Semaphore(3)``, so it must be idempotent under Temporal's activity retry: a
retried call must re-attach to the SAME analysis, never start a second one.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob as ProtoJob,
)
from ai_council_proto.ai_council.state.v1 import (
    GetJobResponse,
    JobStatus,
)
from orchestrator_service.activities.analysis_queue import (
    enqueue_analysis,
    enqueue_and_await_analysis,
)
from orchestrator_service.analysis_request import AnalysisRequestSpec

from tests.unit.grpc_stub_seam import fake_create_stub

_MODULE = "orchestrator_service.activities.analysis_queue"


def _spec(job_id: str = "job-1", key: str | None = None) -> AnalysisRequestSpec:
    return AnalysisRequestSpec(
        project_id="proj-1", job_id=job_id, request_key=key or job_id,
    )


def _job(status: JobStatus) -> GetJobResponse:
    return GetJobResponse(job=ProtoJob(id="job-1", project_id="proj-1", status=status))


def _patch_state(*responses: object):  # noqa: ANN202
    stub = MagicMock()
    stub.get_job = AsyncMock(side_effect=list(responses))
    return (
        patch(
            f"{_MODULE}.create_stub",
            side_effect=fake_create_stub(StateServiceStub=stub),
        ),
        stub,
    )


@pytest.mark.asyncio
class TestEnqueueAnalysis:
    async def test_signal_with_start_targets_the_project_queue(self) -> None:
        client = MagicMock()
        client.start_workflow = AsyncMock()
        with patch(f"{_MODULE}._resolve_temporal_client", return_value=client):
            await enqueue_analysis(_spec())

        kwargs = client.start_workflow.call_args.kwargs
        assert kwargs["id"] == "analysis-queue-proj-1"
        assert kwargs["start_signal"] == "enqueue"
        assert kwargs["start_signal_args"] == [_spec()]
        # USE_EXISTING is what makes an enqueue attach to a live queue instead
        # of failing or spawning a second one.
        assert kwargs["id_conflict_policy"].name == "USE_EXISTING"

    async def test_missing_client_is_reported_not_swallowed(self) -> None:
        """No client = the enqueue did NOT happen; the caller must know."""
        with (
            patch(f"{_MODULE}._resolve_temporal_client", return_value=None),
            pytest.raises(RuntimeError, match="Temporal client"),
        ):
            await enqueue_analysis(_spec())


@pytest.mark.asyncio
class TestEnqueueAndAwaitAnalysis:
    async def test_returns_completed_when_job_reaches_terminal(self) -> None:
        client = MagicMock()
        client.start_workflow = AsyncMock()
        p_stub, _ = _patch_state(
            _job(JobStatus.PENDING),  # terminal short-circuit check
            _job(JobStatus.RUNNING),
            _job(JobStatus.COMPLETED),
        )
        with (
            patch(f"{_MODULE}._resolve_temporal_client", return_value=client),
            patch(f"{_MODULE}._POLL_INTERVAL_SECONDS", 0),
            p_stub,
        ):
            outcome = await enqueue_and_await_analysis(_spec())

        assert outcome == "completed"
        client.start_workflow.assert_awaited_once()

    async def test_failed_job_returns_failed_and_does_not_raise(self) -> None:
        """Raising would make Temporal retry the activity → a second analysis."""
        client = MagicMock()
        client.start_workflow = AsyncMock()
        p_stub, _ = _patch_state(
            _job(JobStatus.PENDING),
            _job(JobStatus.FAILED),
        )
        with (
            patch(f"{_MODULE}._resolve_temporal_client", return_value=client),
            patch(f"{_MODULE}._POLL_INTERVAL_SECONDS", 0),
            p_stub,
        ):
            outcome = await enqueue_and_await_analysis(_spec())

        assert outcome == "failed"

    async def test_cancelled_job_returns_cancelled(self) -> None:
        client = MagicMock()
        client.start_workflow = AsyncMock()
        p_stub, _ = _patch_state(
            _job(JobStatus.PENDING),
            _job(JobStatus.CANCELLED),
        )
        with (
            patch(f"{_MODULE}._resolve_temporal_client", return_value=client),
            patch(f"{_MODULE}._POLL_INTERVAL_SECONDS", 0),
            p_stub,
        ):
            outcome = await enqueue_and_await_analysis(_spec())

        assert outcome == "cancelled"

    async def test_already_terminal_job_short_circuits_without_enqueuing(self) -> None:
        """Activity retry idempotency: the analysis already ran, don't rerun it."""
        client = MagicMock()
        client.start_workflow = AsyncMock()
        p_stub, _ = _patch_state(_job(JobStatus.COMPLETED))
        with (
            patch(f"{_MODULE}._resolve_temporal_client", return_value=client),
            patch(f"{_MODULE}._POLL_INTERVAL_SECONDS", 0),
            p_stub,
        ):
            outcome = await enqueue_and_await_analysis(_spec())

        assert outcome == "completed"
        client.start_workflow.assert_not_awaited()

    async def test_heartbeats_while_polling(self) -> None:
        client = MagicMock()
        client.start_workflow = AsyncMock()
        p_stub, _ = _patch_state(
            _job(JobStatus.PENDING),
            _job(JobStatus.RUNNING),
            _job(JobStatus.RUNNING),
            _job(JobStatus.COMPLETED),
        )
        with (
            patch(f"{_MODULE}._resolve_temporal_client", return_value=client),
            patch(f"{_MODULE}._POLL_INTERVAL_SECONDS", 0),
            patch(f"{_MODULE}._heartbeat") as heartbeat,
            p_stub,
        ):
            await enqueue_and_await_analysis(_spec())

        assert heartbeat.call_count >= 2
