"""Tests for ``OrchestratorServiceImpl.start_task_analysis`` (T11.5.c.2.c).

Drives the servicer directly with a mocked Temporal client. The
``TaskAnalysisWorkflow`` itself is exercised by the .c.2.a workflow tests;
this file pins the RPC-level contract: validation, deterministic shared
workflow id, ALLOW_DUPLICATE reuse, and idempotent handling of a trigger
that races an in-flight run.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import (
    GetTaskAnalysisStatusRequest,
    StartTaskAnalysisRequest,
)
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.task_analysis import TaskAnalysisWorkflow
from temporalio.client import WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode


def _make_servicer() -> tuple[OrchestratorServiceImpl, MagicMock]:
    fake_client = MagicMock()
    fake_client.start_workflow = AsyncMock()
    servicer = OrchestratorServiceImpl(temporal_client=fake_client)  # type: ignore[arg-type]
    return servicer, fake_client


@pytest.mark.asyncio
class TestStartTaskAnalysis:
    async def test_schedules_workflow_with_deterministic_id_and_input(
        self,
    ) -> None:
        servicer, client = _make_servicer()
        resp = await servicer.start_task_analysis(
            StartTaskAnalysisRequest(
                task_id="t-1",
                project_id="p-1",
                vm_id="vm-1",
                languages=["python", "typescript"],
                base_commit="abc123",
            ),
        )
        assert resp.workflow_id == "task-analysis-t-1"
        client.start_workflow.assert_awaited_once()
        args = client.start_workflow.await_args.args
        kwargs = client.start_workflow.await_args.kwargs
        assert args[0] is TaskAnalysisWorkflow.run
        wf_input = args[1]
        assert wf_input.task_id == "t-1"
        assert wf_input.project_id == "p-1"
        assert wf_input.vm_id == "vm-1"
        assert wf_input.languages == ["python", "typescript"]
        assert wf_input.base_commit == "abc123"
        assert kwargs["id"] == "task-analysis-t-1"
        assert kwargs["id_reuse_policy"] is WorkflowIDReusePolicy.ALLOW_DUPLICATE

    async def test_optional_fields_default_empty(self) -> None:
        """languages + base_commit are optional — an empty request body
        still schedules the workflow (the pipeline auto-detects languages)."""
        servicer, client = _make_servicer()
        await servicer.start_task_analysis(
            StartTaskAnalysisRequest(
                task_id="t-1", project_id="p-1", vm_id="vm-1",
            ),
        )
        wf_input = client.start_workflow.await_args.args[1]
        assert wf_input.languages == []
        assert wf_input.base_commit == ""

    async def test_in_flight_collision_is_idempotent(self) -> None:
        """A trigger that races an already-running analysis returns the
        same deterministic workflow id without erroring — clicking "Run
        analysis" twice tracks the single in-flight run."""
        servicer, client = _make_servicer()
        client.start_workflow = AsyncMock(
            side_effect=WorkflowAlreadyStartedError(
                workflow_id="task-analysis-t-1",
                workflow_type="TaskAnalysisWorkflow",
            ),
        )
        resp = await servicer.start_task_analysis(
            StartTaskAnalysisRequest(
                task_id="t-1", project_id="p-1", vm_id="vm-1",
            ),
        )
        assert resp.workflow_id == "task-analysis-t-1"

    @pytest.mark.parametrize(
        ("task_id", "project_id", "vm_id", "missing"),
        [
            ("", "p-1", "vm-1", "task_id"),
            ("t-1", "", "vm-1", "project_id"),
            ("t-1", "p-1", "", "vm_id"),
        ],
    )
    async def test_required_fields_rejected(
        self, task_id: str, project_id: str, vm_id: str, missing: str,
    ) -> None:
        servicer, client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.start_task_analysis(
                StartTaskAnalysisRequest(
                    task_id=task_id, project_id=project_id, vm_id=vm_id,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert missing in (exc_info.value.message or "")
        client.start_workflow.assert_not_awaited()


def _servicer_with_describe(
    *, status: WorkflowExecutionStatus | None = None,
    describe_error: Exception | None = None,
) -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Build a servicer whose ``task-analysis-*`` workflow describe() returns
    a given execution status (or raises ``describe_error``)."""
    fake_client = MagicMock()
    handle = MagicMock()
    if describe_error is not None:
        handle.describe = AsyncMock(side_effect=describe_error)
    else:
        desc = MagicMock()
        desc.status = status
        handle.describe = AsyncMock(return_value=desc)
    fake_client.get_workflow_handle = MagicMock(return_value=handle)
    servicer = OrchestratorServiceImpl(temporal_client=fake_client)  # type: ignore[arg-type]
    return servicer, fake_client


@pytest.mark.asyncio
class TestGetTaskAnalysisStatus:
    @pytest.mark.parametrize(
        ("wf_status", "expected"),
        [
            (WorkflowExecutionStatus.RUNNING, "running"),
            (WorkflowExecutionStatus.CONTINUED_AS_NEW, "running"),
            (WorkflowExecutionStatus.COMPLETED, "completed"),
            (WorkflowExecutionStatus.FAILED, "failed"),
            (WorkflowExecutionStatus.CANCELED, "failed"),
            (WorkflowExecutionStatus.TERMINATED, "failed"),
            (WorkflowExecutionStatus.TIMED_OUT, "failed"),
        ],
    )
    async def test_maps_execution_status(
        self, wf_status: WorkflowExecutionStatus, expected: str,
    ) -> None:
        servicer, client = _servicer_with_describe(status=wf_status)
        resp = await servicer.get_task_analysis_status(
            GetTaskAnalysisStatusRequest(task_id="t-1"),
        )
        assert resp.status == expected
        client.get_workflow_handle.assert_called_once_with("task-analysis-t-1")

    async def test_missing_workflow_is_not_found(self) -> None:
        servicer, _ = _servicer_with_describe(
            describe_error=RPCError("no wf", RPCStatusCode.NOT_FOUND, b""),
        )
        resp = await servicer.get_task_analysis_status(
            GetTaskAnalysisStatusRequest(task_id="t-1"),
        )
        assert resp.status == "not_found"

    async def test_non_not_found_rpc_error_propagates(self) -> None:
        # A real transport failure (not NOT_FOUND) must surface, not be
        # silently mapped to a status.
        servicer, _ = _servicer_with_describe(
            describe_error=RPCError("boom", RPCStatusCode.UNAVAILABLE, b""),
        )
        with pytest.raises(RPCError):
            await servicer.get_task_analysis_status(
                GetTaskAnalysisStatusRequest(task_id="t-1"),
            )

    async def test_empty_task_id_rejected(self) -> None:
        servicer, _ = _servicer_with_describe(
            status=WorkflowExecutionStatus.RUNNING,
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task_analysis_status(
                GetTaskAnalysisStatusRequest(task_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
