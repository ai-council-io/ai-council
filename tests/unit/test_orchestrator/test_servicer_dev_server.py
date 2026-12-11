"""Tests for ``OrchestratorServiceImpl.start_dev_server`` /
``stop_dev_server`` (T10.4.d + T10.4.followup-e race-safe rewrite).

Drives the servicer directly with a mocked Temporal client +
patches ``_current_dev_server_status`` to drive the L3 pre-flight
check decision matrix.  The workflows themselves are exercised by
integration tests; this file pins the RPC-level contract:
validation, pre-flight branching, shared workflow id, cross-op
FAILED_PRECONDITION mapping, and ALLOW_DUPLICATE reuse policy.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartDevServerRequest,
    StopDevServerRequest,
)
from ai_council_shared.dev_server_state import (
    CRASHED,
    NOT_REGISTERED,
    RUNNING,
    STARTING,
    STOPPED,
)
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.dev_server_lifecycle import (
    StartDevServerWorkflow,
)
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError


def _make_servicer() -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Servicer with a mock Temporal client.

    Returns (servicer, fake_client) so tests can inspect the
    ``start_workflow`` call shape.
    """
    fake_client = MagicMock()
    fake_client.start_workflow = AsyncMock()
    servicer = OrchestratorServiceImpl(temporal_client=fake_client)  # type: ignore[arg-type]
    return servicer, fake_client


def _patch_status(
    servicer: OrchestratorServiceImpl, status_value: str,
) -> AbstractContextManager[AsyncMock]:
    """Stub the servicer's state-service round-trip used by the L3
    pre-flight check to avoid touching the network in unit tests.

    Returns the ``patch.object`` patcher (a context manager); callers use
    it as ``with _patch_status(...):`` — it is not the mock itself."""
    mock = AsyncMock(return_value=status_value)
    return patch.object(
        servicer, "_current_dev_server_status", mock,
    )


# ---------------------------------------------------------------------------
# start_dev_server — pre-flight branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartDevServerPreflight:
    async def test_not_registered_schedules_workflow_with_shared_id(
        self,
    ) -> None:
        servicer, client = _make_servicer()
        with _patch_status(servicer, NOT_REGISTERED):
            resp = await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="vm-1",
                    command="npm run dev",
                    env={"NODE_ENV": "development"},
                ),
            )
        # T10.4.followup-e: shared workflow id for both Start and Stop
        # so Temporal serialises cross-op attempts.
        assert resp.workflow_id == "dev-server-t-1"
        client.start_workflow.assert_awaited_once()
        args = client.start_workflow.await_args.args
        kwargs = client.start_workflow.await_args.kwargs
        assert args[0] is StartDevServerWorkflow.run
        wf_input = args[1]
        assert wf_input.task_id == "t-1"
        assert wf_input.vm_id == "vm-1"
        assert wf_input.command == "npm run dev"
        assert wf_input.env == {"NODE_ENV": "development"}
        assert kwargs["id"] == "dev-server-t-1"
        # ALLOW_DUPLICATE enables sequential Start → Stop → Start
        # cycles with the same id.
        assert kwargs["id_reuse_policy"] is WorkflowIDReusePolicy.ALLOW_DUPLICATE

    @pytest.mark.parametrize("schedule_status", [STOPPED, CRASHED])
    async def test_stopped_or_crashed_schedules_workflow(
        self, schedule_status: str,
    ) -> None:
        servicer, client = _make_servicer()
        with _patch_status(servicer, schedule_status):
            await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="vm-1", command="npm run dev",
                ),
            )
        client.start_workflow.assert_awaited_once()

    async def test_starting_returns_idempotent_workflow_id_no_schedule(
        self,
    ) -> None:
        """T10.4.followup-e: retried POST while Start in flight returns
        the deterministic id (200) without scheduling a duplicate
        workflow.  The pre-flight check sees STARTING and returns
        immediately."""
        servicer, client = _make_servicer()
        with _patch_status(servicer, STARTING):
            resp = await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="vm-1", command="npm run dev",
                ),
            )
        assert resp.workflow_id == "dev-server-t-1"
        client.start_workflow.assert_not_awaited()

    async def test_running_returns_noop_workflow_id_no_schedule(
        self,
    ) -> None:
        """T10.4.followup-e: Start on already-running task = 200 no-op
        (returns the deterministic id but does NOT schedule a new
        workflow)."""
        servicer, client = _make_servicer()
        with _patch_status(servicer, RUNNING):
            resp = await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="vm-1", command="npm run dev",
                ),
            )
        assert resp.workflow_id == "dev-server-t-1"
        client.start_workflow.assert_not_awaited()


# ---------------------------------------------------------------------------
# start_dev_server — validation + cross-op collision
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartDevServerValidation:
    async def test_empty_task_id_rejected(self) -> None:
        servicer, _client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="", vm_id="vm-1", command="npm run dev",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "task_id" in (exc_info.value.message or "")

    async def test_empty_vm_id_rejected(self) -> None:
        servicer, _client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="", command="npm run dev",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "vm_id" in (exc_info.value.message or "")

    async def test_empty_command_rejected(self) -> None:
        servicer, _client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="vm-1", command="",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "command" in (exc_info.value.message or "")

    async def test_cross_op_collision_maps_to_failed_precondition(
        self,
    ) -> None:
        """T10.4.followup-e L4: Temporal shared-id collision fires when
        pre-flight check authorised Start but a parallel Stop holds
        the shared workflow id (race between check and start_workflow).
        Must surface FAILED_PRECONDITION → gateway maps to 409, distinct
        from the same-op idempotent retry which never even reaches
        Temporal (pre-flight returns 200 directly)."""
        servicer, client = _make_servicer()
        client.start_workflow = AsyncMock(
            side_effect=WorkflowAlreadyStartedError(
                workflow_id="dev-server-t-1",
                workflow_type="StartDevServerWorkflow",
            ),
        )
        with _patch_status(servicer, NOT_REGISTERED), pytest.raises(
            grpclib.GRPCError,
        ) as exc_info:
            await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-1", vm_id="vm-1", command="npm run dev",
                ),
            )
        assert (
            exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        )
        assert "in progress" in (exc_info.value.message or "")


# ---------------------------------------------------------------------------
# stop_dev_server — pre-flight branches
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStopDevServerPreflight:
    @pytest.mark.parametrize("noop_status", [NOT_REGISTERED, STOPPED])
    async def test_noop_statuses_return_workflow_id_no_schedule(
        self, noop_status: str,
    ) -> None:
        """T10.4.followup-e: Stop on stopped / not-registered = 200
        no-op (idempotent retry-friendly; no error noise in
        monitoring)."""
        servicer, client = _make_servicer()
        with _patch_status(servicer, noop_status):
            resp = await servicer.stop_dev_server(
                StopDevServerRequest(task_id="t-1", vm_id="vm-1"),
            )
        assert resp.workflow_id == "dev-server-t-1"
        client.start_workflow.assert_not_awaited()

    @pytest.mark.parametrize("schedule_status", [RUNNING, CRASHED])
    async def test_running_or_crashed_schedules_workflow(
        self, schedule_status: str,
    ) -> None:
        """RUNNING is the happy-path tear-down; CRASHED is cleanup of
        leftover state row + Caddy route (still valuable Stop work)."""
        servicer, client = _make_servicer()
        with _patch_status(servicer, schedule_status):
            await servicer.stop_dev_server(
                StopDevServerRequest(task_id="t-1", vm_id="vm-1"),
            )
        client.start_workflow.assert_awaited_once()
        kwargs = client.start_workflow.await_args.kwargs
        assert kwargs["id"] == "dev-server-t-1"
        assert kwargs["id_reuse_policy"] is WorkflowIDReusePolicy.ALLOW_DUPLICATE

    async def test_starting_rejected_with_failed_precondition(
        self,
    ) -> None:
        """T10.4.followup-e L3: Stop arriving during Start's 5s
        bind-verification window must be rejected — cannot tear down
        a partially-set-up dev server (orphan agent + caddy route
        risk).  Operator waits for Start to complete or crash."""
        servicer, client = _make_servicer()
        with _patch_status(servicer, STARTING), pytest.raises(
            grpclib.GRPCError,
        ) as exc_info:
            await servicer.stop_dev_server(
                StopDevServerRequest(task_id="t-1", vm_id="vm-1"),
            )
        assert (
            exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        )
        assert "Start is in flight" in (exc_info.value.message or "")
        client.start_workflow.assert_not_awaited()


# ---------------------------------------------------------------------------
# stop_dev_server — validation + cross-op collision
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStopDevServerValidation:
    async def test_empty_task_id_rejected(self) -> None:
        servicer, _client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.stop_dev_server(
                StopDevServerRequest(task_id="", vm_id="vm-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_vm_id_rejected(self) -> None:
        servicer, _client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.stop_dev_server(
                StopDevServerRequest(task_id="t-1", vm_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_cross_op_collision_maps_to_failed_precondition(
        self,
    ) -> None:
        """Symmetric to Start's cross-op test — Stop's pre-flight check
        authorised proceed (e.g. row was RUNNING) but Temporal rejects
        because a parallel Start that just transitioned the row away
        holds the shared workflow id."""
        servicer, client = _make_servicer()
        client.start_workflow = AsyncMock(
            side_effect=WorkflowAlreadyStartedError(
                workflow_id="dev-server-t-1",
                workflow_type="StopDevServerWorkflow",
            ),
        )
        with _patch_status(servicer, RUNNING), pytest.raises(
            grpclib.GRPCError,
        ) as exc_info:
            await servicer.stop_dev_server(
                StopDevServerRequest(task_id="t-1", vm_id="vm-1"),
            )
        assert (
            exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        )


# ---------------------------------------------------------------------------
# Workflow-id symmetry pin
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSharedWorkflowId:
    async def test_start_and_stop_share_workflow_id_for_same_task(
        self,
    ) -> None:
        """T10.4.followup-e pin: the workflow id format MUST be identical
        for Start and Stop on the same task — that's what makes Temporal
        serialise cross-op attempts.  Regression test: any drift in
        either signature breaks the L2 mutex."""
        servicer, client = _make_servicer()
        with _patch_status(servicer, NOT_REGISTERED):
            await servicer.start_dev_server(
                StartDevServerRequest(
                    task_id="t-shared", vm_id="vm-1", command="x",
                ),
            )
        start_id = client.start_workflow.await_args.kwargs["id"]

        client.start_workflow = AsyncMock()
        with _patch_status(servicer, RUNNING):
            await servicer.stop_dev_server(
                StopDevServerRequest(task_id="t-shared", vm_id="vm-1"),
            )
        stop_id = client.start_workflow.await_args.kwargs["id"]

        assert start_id == stop_id == "dev-server-t-shared"
