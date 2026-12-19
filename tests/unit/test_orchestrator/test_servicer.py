"""Tests for OrchestratorServiceImpl."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.orchestrator.v1 import (
    CancelAnalysisRequest,
    GetProgressRequest,
    StartAnalysisRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob,
    CreateJobResponse,
    GetJobResponse,
    GetProjectResponse,
    JobStatus,
    Project,
    UpdateJobStatusResponse,
)
from orchestrator_service.servicer import OrchestratorServiceImpl

from tests.unit.grpc_stub_seam import fake_create_stub


@pytest.fixture
def mock_temporal_client() -> AsyncMock:
    client = AsyncMock()
    client.start_workflow = AsyncMock()
    handle = AsyncMock()
    handle.cancel = AsyncMock()
    client.get_workflow_handle = MagicMock(return_value=handle)
    return client


@pytest.fixture
def mock_state_stub() -> AsyncMock:
    stub = AsyncMock()
    stub.get_project = AsyncMock(return_value=GetProjectResponse(
        project=Project(
            id="p1",
            name="test-project",
            path="/path/to/project",
            languages=["python", "typescript"],
        )
    ))
    stub.create_job = AsyncMock(return_value=CreateJobResponse(
        job=AnalysisJob(
            id="job-123",
            project_id="p1",
            status=JobStatus.PENDING,
        )
    ))
    stub.update_job_status = AsyncMock(return_value=UpdateJobStatusResponse(
        job=AnalysisJob(
            id="job-123",
            project_id="p1",
            status=JobStatus.RUNNING,
        )
    ))
    stub.get_job = AsyncMock(return_value=GetJobResponse(
        job=AnalysisJob(
            id="job-123",
            project_id="p1",
            status=JobStatus.RUNNING,
            progress=0.5,
            current_layer="analyzing",
        )
    ))
    return stub


def _patch_state_stub(mock_stub: AsyncMock) -> tuple:
    """Create a patch context for StateServiceStub."""
    mock_channel = MagicMock()
    mock_channel.close = MagicMock()

    return (
        patch(
            "orchestrator_service.servicer.create_stub",
            side_effect=fake_create_stub(
                StateServiceStub=mock_stub, channel=mock_channel,
            ),
        ),
    )


class TestStartAnalysis:
    """``start_analysis`` only ENQUEUES (ADR-052).

    It must not read the project row: the repository set and forge identity are
    resolved by ``resolve_analyze_input`` when the queue starts the analysis.
    Snapshotting here is what let a stale 13-repo run delete 13 newer
    repositories on 2026-07-09. The input-construction contract now lives in
    ``test_resolve_analyze_input.py``.
    """

    @pytest.mark.asyncio
    async def test_creates_job_and_leaves_it_pending(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            resp = await servicer.start_analysis(
                StartAnalysisRequest(project_id="p1")
            )

        assert resp.job_id == "job-123"
        mock_state_stub.create_job.assert_called_once()
        # PENDING is the "queued" state the UI renders; the queue flips it to
        # RUNNING when the analysis actually starts.
        mock_state_stub.update_job_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_snapshot_the_project(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        """What is enqueued carries nothing read from the project row (ADR-052): repositories
        and identity are resolved when the queue starts the run, because a snapshot taken here
        let a stale 13-repo run delete 13 newer repositories (2026-07-09).

        The row IS read — for one thing, whether a purge holds the project (ADR-180) — so the
        property is asserted on what reaches the queue, not on whether the row was touched.
        """
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            await servicer.start_analysis(
                StartAnalysisRequest(project_id="p1", layers=["L1"], user_id="u-1"),
            )

        spec = mock_temporal_client.start_workflow.call_args.kwargs["start_signal_args"][0]
        # `mode` is the kind of run (a default), not something read off the row.
        from_request = {"project_id", "job_id", "request_key", "layers", "changed_files",
                        "requester_user_id", "mode"}
        carried = {k for k, v in vars(spec).items() if v not in (None, "", [], ())}
        assert carried <= from_request, carried - from_request

    @pytest.mark.asyncio
    async def test_signal_with_start_targets_the_project_queue(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            await servicer.start_analysis(
                StartAnalysisRequest(project_id="p1", user_id="u-9")
            )

        kwargs = mock_temporal_client.start_workflow.call_args.kwargs
        assert kwargs["id"] == "analysis-queue-p1"
        assert kwargs["start_signal"] == "enqueue"
        assert kwargs["id_conflict_policy"].name == "USE_EXISTING"

        spec = kwargs["start_signal_args"][0]
        assert spec.project_id == "p1"
        assert spec.job_id == "job-123"
        assert spec.requester_user_id == "u-9"
        # Unique key: the user's N triggers are N honest analyses, never merged.
        assert spec.request_key == "job-123"

    @pytest.mark.asyncio
    async def test_returns_deterministic_child_workflow_id(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        """Cancellation rebuilds this id from the job row alone."""
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            resp = await servicer.start_analysis(
                StartAnalysisRequest(project_id="p1")
            )

        assert resp.workflow_id == "analyze-p1-job-123"

    @pytest.mark.asyncio
    async def test_carries_layers_and_changed_files(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            await servicer.start_analysis(
                StartAnalysisRequest(
                    project_id="p1", layers=["L1"], changed_files=["a.py"],
                )
            )

        spec = mock_temporal_client.start_workflow.call_args.kwargs["start_signal_args"][0]
        assert spec.layers == ["L1"]
        assert spec.changed_files == ["a.py"]

    @pytest.mark.asyncio
    async def test_hot_selector_queues_project_scope_without_external_scanners(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock,
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        with _patch_state_stub(mock_state_stub)[0]:
            await servicer.start_analysis(StartAnalysisRequest(project_id="p1", layers=["hot"], user_id="u-1"))

        spec = mock_temporal_client.start_workflow.call_args.kwargs["start_signal_args"][0]
        assert spec.mode == "hot"
        assert spec.layers is None and spec.changed_files is None and spec.commit_sha is None
        assert spec.requester_user_id == "u-1"


class TestGetProgress:
    @pytest.mark.asyncio
    async def test_get_progress_returns_job_status(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            resp = await servicer.get_progress(
                GetProgressRequest(job_id="job-123")
            )

        assert resp.job_id == "job-123"
        assert resp.status == "running"
        assert resp.overall_progress == 0.5

    @pytest.mark.asyncio
    async def test_get_progress_returns_unknown_on_error(
        self, mock_temporal_client: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)

        error_stub = AsyncMock()
        error_stub.get_job = AsyncMock(side_effect=Exception("not found"))
        patches = _patch_state_stub(error_stub)

        with patches[0]:
            resp = await servicer.get_progress(
                GetProgressRequest(job_id="nonexistent")
            )

        assert resp.status == "unknown"
        assert resp.overall_progress == 0.0


class TestCancelAnalysis:
    """Cancellation addresses BOTH targets, using ids derived from the job row.

    Deriving them from the row rather than from a process-local map is what
    makes cancellation survive an orchestrator restart — the old
    ``_job_workflows`` dict did not.
    """

    @pytest.mark.asyncio
    async def test_signals_the_queue_and_cancels_the_child(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            resp = await servicer.cancel_analysis(
                CancelAnalysisRequest(job_id="job-123")
            )

        assert resp.cancelled is True
        targets = [
            c.args[0] for c in mock_temporal_client.get_workflow_handle.call_args_list
        ]
        # 1. drop it from the queue if it is still waiting;
        # 2. cancel the analysis itself if it already started.
        assert targets == ["analysis-queue-p1", "analyze-p1-job-123"]

    @pytest.mark.asyncio
    async def test_unreadable_job_cannot_be_cancelled(
        self, mock_temporal_client: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        error_stub = AsyncMock()
        error_stub.get_job = AsyncMock(side_effect=Exception("not found"))
        patches = _patch_state_stub(error_stub)

        with patches[0]:
            resp = await servicer.cancel_analysis(
                CancelAnalysisRequest(job_id="unknown-job")
            )

        assert resp.cancelled is False
        mock_temporal_client.get_workflow_handle.assert_not_called()

    @pytest.mark.asyncio
    async def test_cancel_analysis_updates_state(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            await servicer.cancel_analysis(
                CancelAnalysisRequest(job_id="job-123")
            )

        update_calls = mock_state_stub.update_job_status.call_args_list
        assert len(update_calls) == 1
        assert update_calls[0].args[0].status == JobStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_terminal_job_is_not_overwritten(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        """Cancelling a finished analysis must not erase its real outcome.

        ``update_job_status`` has no terminal-transition guard, so writing
        CANCELLED over a COMPLETED job would silently lose the result.
        """
        mock_state_stub.get_job = AsyncMock(return_value=GetJobResponse(
            job=AnalysisJob(id="job-123", project_id="p1", status=JobStatus.COMPLETED),
        ))
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            resp = await servicer.cancel_analysis(
                CancelAnalysisRequest(job_id="job-123")
            )

        assert resp.cancelled is False
        mock_state_stub.update_job_status.assert_not_called()
        mock_temporal_client.get_workflow_handle.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_claim_success_when_temporal_is_down(
        self, mock_temporal_client: AsyncMock, mock_state_stub: AsyncMock
    ) -> None:
        """A real Temporal outage must not be reported as a successful cancel."""
        handle = AsyncMock()
        handle.signal = AsyncMock(side_effect=RuntimeError("temporal unreachable"))
        handle.cancel = AsyncMock(side_effect=RuntimeError("temporal unreachable"))
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub)

        with patches[0]:
            resp = await servicer.cancel_analysis(
                CancelAnalysisRequest(job_id="job-123")
            )

        assert resp.cancelled is False


# ---------------------------------------------------------------------------
# Task lifecycle (T4.7.a)
# ---------------------------------------------------------------------------


class TestStartTaskLifecycle:
    @pytest.mark.asyncio
    async def test_starts_workflow_with_deterministic_id(
        self, mock_temporal_client: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.orchestrator.v1 import (
            StartTaskLifecycleRequest,
        )

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        resp = await servicer.start_task_lifecycle(
            StartTaskLifecycleRequest(
                task_id="abc",
                vm_id="vm-1",
                canonical_url="https://github.com/acme/alpha.git",
                branch="feat/foo",
            ),
        )
        assert resp.workflow_id == "task-lifecycle-abc"
        # Workflow was started with the deterministic id.
        call = mock_temporal_client.start_workflow.await_args
        assert call.kwargs["id"] == "task-lifecycle-abc"
        # Input dataclass populated from request.
        inp = call.args[1]  # workflow.run, input
        assert inp.task_id == "abc"
        assert inp.vm_id == "vm-1"
        assert inp.canonical_url == "https://github.com/acme/alpha.git"
        assert inp.branch == "feat/foo"
        assert inp.clone_depth == 1  # default

    @pytest.mark.asyncio
    async def test_clone_depth_zero_falls_back_to_one(
        self, mock_temporal_client: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.orchestrator.v1 import (
            StartTaskLifecycleRequest,
        )

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        await servicer.start_task_lifecycle(
            StartTaskLifecycleRequest(
                task_id="abc", vm_id="vm-1",
                canonical_url="https://x.git", branch="main",
                clone_depth=0,  # explicit zero
            ),
        )
        inp = mock_temporal_client.start_workflow.await_args.args[1]
        assert inp.clone_depth == 1

    @pytest.mark.asyncio
    async def test_already_started_is_idempotent(
        self, mock_temporal_client: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.orchestrator.v1 import (
            StartTaskLifecycleRequest,
        )
        from temporalio.exceptions import WorkflowAlreadyStartedError

        # T8.5.followup-c: the servicer now imports the real Temporal
        # exception class and catches it via isinstance / try-except
        # (rather than matching ``type(exc).__name__``). Tests must
        # raise the actual exception type.
        mock_temporal_client.start_workflow.side_effect = WorkflowAlreadyStartedError(
            workflow_id="task-lifecycle-abc",
            workflow_type="TaskLifecycleWorkflow",
        )
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        resp = await servicer.start_task_lifecycle(
            StartTaskLifecycleRequest(
                task_id="abc", vm_id="vm-1",
                canonical_url="https://x.git", branch="main",
            ),
        )
        # Idempotent: returned the same deterministic id.
        assert resp.workflow_id == "task-lifecycle-abc"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("task_id", ""),
            ("vm_id", ""),
            ("canonical_url", ""),
            ("branch", ""),
        ],
    )
    async def test_missing_required_field_raises_invalid_argument(
        self, mock_temporal_client: AsyncMock, field: str, value: str,
    ) -> None:
        import grpclib
        from ai_council_proto.ai_council.orchestrator.v1 import (
            StartTaskLifecycleRequest,
        )

        # ``Any`` — the request has mixed-type fields; parametrising the
        # str-only subset would force per-field branches.
        kwargs: dict[str, Any] = {
            "task_id": "abc", "vm_id": "vm-1",
            "canonical_url": "https://x.git", "branch": "main",
        }
        kwargs[field] = value
        servicer = OrchestratorServiceImpl(mock_temporal_client)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.start_task_lifecycle(StartTaskLifecycleRequest(**kwargs))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


class TestAbandonTask:
    """Abandon writes ``status='abandoned'`` to state-service and then
    terminates the workflow.

    The split-by-step assertions matter: a regression that drops the
    state-service write (or that re-introduces the old "signal-only"
    flow) would let a stuck workflow swallow the user's intent
    silently — exactly the bug this fix addresses (non-deterministic
    workflow blocked the abandon signal from ever being processed).
    """

    @pytest.fixture
    def mock_state_stub_for_abandon(self) -> AsyncMock:
        from ai_council_proto.ai_council.state.v1 import (
            Task,
            UpdateTaskResponse,
        )
        stub = AsyncMock()
        stub.update_task = AsyncMock(return_value=UpdateTaskResponse(
            task=Task(id="abc", status="abandoned"),
        ))
        return stub

    @pytest.mark.asyncio
    async def test_persists_abandoned_status_then_terminates_workflow(
        self,
        mock_temporal_client: AsyncMock,
        mock_state_stub_for_abandon: AsyncMock,
    ) -> None:
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )
        from ai_council_proto.ai_council.state.v1 import UpdateTaskRequest

        handle = AsyncMock()
        handle.terminate = AsyncMock()
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub_for_abandon)
        with patches[0]:
            resp = await servicer.abandon_task(AbandonTaskRequest(task_id="abc"))

        # State-service got the canonical write — this is the part the
        # UI watches via /tasks/{id}.
        mock_state_stub_for_abandon.update_task.assert_awaited_once_with(
            UpdateTaskRequest(task_id="abc", status="abandoned"),
        )
        # Workflow termination is the cleanup step.
        mock_temporal_client.get_workflow_handle.assert_called_once_with(
            "task-lifecycle-abc",
        )
        handle.terminate.assert_awaited_once()
        assert resp.workflow_id == "task-lifecycle-abc"

    @pytest.mark.asyncio
    async def test_workflow_not_found_still_persists_abandoned(
        self,
        mock_temporal_client: AsyncMock,
        mock_state_stub_for_abandon: AsyncMock,
    ) -> None:
        """Stale/missing workflow doesn't block the user's abandon.

        T8.5.followup-c: the servicer now detects "no workflow" via
        ``isinstance(exc, RPCError) and exc.status == NOT_FOUND`` (rather
        than the previous fragile ``type(exc).__name__`` match), so tests
        must raise a real ``temporalio.service.RPCError``.
        """
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )
        from temporalio.service import RPCError, RPCStatusCode

        handle = AsyncMock()
        handle.terminate = AsyncMock(side_effect=RPCError(
            "workflow gone", RPCStatusCode.NOT_FOUND, raw_grpc_status=b"",
        ))
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub_for_abandon)
        with patches[0]:
            resp = await servicer.abandon_task(AbandonTaskRequest(task_id="abc"))

        # DB still got the write — the user's intent is what matters,
        # not whether a workflow happened to be alive.
        mock_state_stub_for_abandon.update_task.assert_awaited_once()
        assert resp.workflow_id == ""

    @pytest.mark.asyncio
    async def test_terminate_unavailable_still_returns_workflow_id(
        self,
        mock_temporal_client: AsyncMock,
        mock_state_stub_for_abandon: AsyncMock,
    ) -> None:
        """T8.5.followup-c coverage: a transient Temporal outage during
        terminate (RPCError with status != NOT_FOUND) is logged but does
        NOT swap the response shape — the DB write already succeeded at
        Step 1, the user-visible operation is complete. A janitor sweep
        can mop up the still-running workflow later. Crucially, the
        workflow_id stays populated (NOT empty) so the response shape
        distinguishes "terminated successfully" from "didn't exist"."""
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )
        from temporalio.service import RPCError, RPCStatusCode

        handle = AsyncMock()
        handle.terminate = AsyncMock(side_effect=RPCError(
            "frontend down", RPCStatusCode.UNAVAILABLE, raw_grpc_status=b"",
        ))
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub_for_abandon)
        with patches[0]:
            resp = await servicer.abandon_task(AbandonTaskRequest(task_id="abc"))

        # DB write still happened, workflow_id reflects the attempted
        # terminate target (non-empty), terminate raised but was logged
        # not raised onward.
        mock_state_stub_for_abandon.update_task.assert_awaited_once()
        assert resp.workflow_id == "task-lifecycle-abc"

    @pytest.mark.asyncio
    async def test_stuck_workflow_terminate_kills_it(
        self,
        mock_temporal_client: AsyncMock,
        mock_state_stub_for_abandon: AsyncMock,
    ) -> None:
        """A workflow whose tasks fail (non-determinism, hung activity)
        must still be cleaned up — terminate, not signal."""
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )

        handle = AsyncMock()
        handle.terminate = AsyncMock()
        # Crucially: ``signal`` is NOT called any more — it would queue
        # forever on a workflow with failing workflow tasks.
        handle.signal = AsyncMock()
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub_for_abandon)
        with patches[0]:
            await servicer.abandon_task(AbandonTaskRequest(task_id="abc"))

        handle.terminate.assert_awaited_once()
        handle.signal.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_state_service_not_found_propagates(
        self,
        mock_temporal_client: AsyncMock,
    ) -> None:
        """Hard-deleted task row → 404 from state-service surfaces to
        the caller; abandoning a non-existent task is an error, not a
        silent success."""
        import grpclib
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )

        stub = AsyncMock()
        stub.update_task = AsyncMock(side_effect=grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, "Task not found: abc",
        ))

        handle = AsyncMock()
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(stub)
        with patches[0], pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.abandon_task(AbandonTaskRequest(task_id="abc"))

        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND
        # Workflow not touched — the row is gone, no cleanup needed.
        handle.terminate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_terminate_failure_does_not_undo_persistence(
        self,
        mock_temporal_client: AsyncMock,
        mock_state_stub_for_abandon: AsyncMock,
    ) -> None:
        """A non-NotFound terminate failure (network blip, etc.) is
        logged but does not fail the call — the user-visible state
        already changed."""
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )

        handle = AsyncMock()
        handle.terminate = AsyncMock(side_effect=ConnectionError("boom"))
        mock_temporal_client.get_workflow_handle = MagicMock(return_value=handle)

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        patches = _patch_state_stub(mock_state_stub_for_abandon)
        with patches[0]:
            resp = await servicer.abandon_task(AbandonTaskRequest(task_id="abc"))

        mock_state_stub_for_abandon.update_task.assert_awaited_once()
        # Returned the workflow_id we attempted to terminate — caller
        # logs it for tracing but doesn't see a failure.
        assert resp.workflow_id == "task-lifecycle-abc"

    @pytest.mark.asyncio
    async def test_missing_task_id_raises_invalid_argument(
        self, mock_temporal_client: AsyncMock,
    ) -> None:
        import grpclib
        from ai_council_proto.ai_council.orchestrator.v1 import (
            AbandonTaskRequest,
        )

        servicer = OrchestratorServiceImpl(mock_temporal_client)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.abandon_task(AbandonTaskRequest(task_id=""))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
