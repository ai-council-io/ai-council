"""Tests for ``OrchestratorServiceImpl.update_toolkit`` (T-VMU).

Covers the deterministic workflow id, validation, and the in-flight
collision → FAILED_PRECONDITION mapping (gateway → 409).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import UpdateToolkitRequest
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.update_toolkit import UpdateToolkitWorkflow
from temporalio.exceptions import WorkflowAlreadyStartedError

pytestmark = pytest.mark.asyncio


def _make_servicer() -> tuple[OrchestratorServiceImpl, MagicMock]:
    fake_client = MagicMock()
    fake_client.start_workflow = AsyncMock()
    servicer = OrchestratorServiceImpl(temporal_client=fake_client)  # type: ignore[arg-type]
    return servicer, fake_client


class TestUpdateToolkit:
    async def test_happy_path_starts_workflow_with_deterministic_id(self) -> None:
        servicer, client = _make_servicer()
        resp = await servicer.update_toolkit(
            UpdateToolkitRequest(vm_id="vm-9", target_bundle_id="bnew", actor_id="u-1"),
        )
        assert resp.workflow_id == "toolkit-update-vm-9"
        client.start_workflow.assert_awaited_once()
        args = client.start_workflow.await_args.args
        kwargs = client.start_workflow.await_args.kwargs
        assert args[0] == UpdateToolkitWorkflow.run
        # Workflow input carries vm_id / target / actor.
        wf_input = args[1]
        assert wf_input.vm_id == "vm-9"
        assert wf_input.target_bundle_id == "bnew"
        assert wf_input.actor_id == "u-1"
        assert kwargs["id"] == "toolkit-update-vm-9"

    async def test_empty_vm_id_rejected(self) -> None:
        servicer, _client = _make_servicer()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_toolkit(UpdateToolkitRequest(vm_id=""))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "vm_id" in (exc_info.value.message or "")

    async def test_in_flight_collision_maps_to_failed_precondition(self) -> None:
        servicer, client = _make_servicer()
        client.start_workflow = AsyncMock(
            side_effect=WorkflowAlreadyStartedError(
                workflow_id="toolkit-update-vm-9",
                workflow_type="UpdateToolkitWorkflow",
            ),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_toolkit(UpdateToolkitRequest(vm_id="vm-9"))
        assert exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "in progress" in (exc_info.value.message or "")
