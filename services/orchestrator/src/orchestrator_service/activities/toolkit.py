"""Toolkit-update activities (T-VMU).

Thin Temporal activities the ``UpdateToolkitWorkflow`` composes:

  * ``begin_toolkit_update`` — flip the VM's ``update_status`` to
    ``updating`` (+ audit row) in state-service.
  * ``dispatch_update_toolkit`` — build the ``RpcRequest.update_toolkit``
    and dispatch it to the agent via agent-gateway.  The agent only drops
    a request file for the root updater and replies "scheduled"; the real
    install + restart happen out-of-process.
  * ``get_vm_toolkit_state`` — read the VM's current toolkit columns so
    the workflow can poll for the agent's post-restart re-report.
  * ``record_toolkit_update_result`` — write the terminal status (+ audit).

State-service calls follow the per-activity channel lifecycle used by the
dev_server activities (fresh channel per call, closed in ``finally``).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

import grpclib
from ai_council_proto.ai_council.agent.v1 import RpcRequest, UpdateToolkitRequest
from ai_council_proto.ai_council.state.v1 import (
    BeginToolkitUpdateRequest,
    GetDeveloperVmRequest,
    RecordToolkitUpdateResultRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.activities.dispatch_agent import (
    dispatch_to_agent,
    parse_rpc_response,
)
from orchestrator_service.config import settings

# Non-retryable ApplicationError type for malformed agent replies.
TOOLKIT_ERROR_TYPE = "ToolkitUpdateError"


def _new_request_id() -> str:
    return uuid.uuid4().hex


def build_update_toolkit_rpc_request(*, request_id: str, target_bundle_id: str) -> str:
    """``RpcRequest.update_toolkit`` JSON for ``dispatch_to_agent``."""
    return RpcRequest(
        request_id=request_id,
        update_toolkit=UpdateToolkitRequest(target_bundle_id=target_bundle_id),
    ).to_json()


@dataclass
class DispatchUpdateResult:
    """Outcome of dispatching the UpdateToolkit op to the agent."""

    scheduled: bool
    current_bundle_id: str
    error: str


@dataclass
class ToolkitState:
    """Snapshot of a VM's toolkit columns (read while polling)."""

    installed_bundle_id: str
    update_status: str
    requested_bundle_id: str
    update_error: str


@activity.defn
async def begin_toolkit_update(
    vm_id: str, target_bundle_id: str, actor_id: str,
) -> None:
    """Mark the update in flight in state-service (+ audit)."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.begin_toolkit_update(
            BeginToolkitUpdateRequest(
                vm_id=vm_id,
                target_bundle_id=target_bundle_id,
                actor_id=actor_id,
            ),
        )
    finally:
        await close_channel_safely(channel)


@activity.defn
async def dispatch_update_toolkit(
    vm_id: str, target_bundle_id: str,
) -> DispatchUpdateResult:
    """Dispatch the UpdateToolkit op; return whether the agent scheduled it.

    A disconnected agent, and one whose updater cannot serve the request,
    surface as agent-gateway ``FAILED_PRECONDITION`` — caught and returned as
    ``scheduled=False`` with the gateway's own sentence, so the workflow can
    mark ``dispatch_failed`` cleanly and the person reads why.  Other transport
    errors propagate so Temporal's retry policy decides.
    """
    rpc_request_json = build_update_toolkit_rpc_request(
        request_id=_new_request_id(), target_bundle_id=target_bundle_id,
    )
    try:
        result = await dispatch_to_agent(vm_id, rpc_request_json, timeout_seconds=30)
    except grpclib.GRPCError as exc:
        if exc.status == grpclib.const.Status.FAILED_PRECONDITION:
            return DispatchUpdateResult(
                scheduled=False, current_bundle_id="",
                error=exc.message or "agent not connected",
            )
        raise
    if result.error:
        return DispatchUpdateResult(
            scheduled=False, current_bundle_id="", error=result.error,
        )
    rpc_response = parse_rpc_response(
        result.rpc_response_json, error_type=TOOLKIT_ERROR_TYPE,
    )
    ut = rpc_response.update_toolkit
    if ut is None:
        return DispatchUpdateResult(
            scheduled=False, current_bundle_id="",
            error="agent reply missing update_toolkit branch",
        )
    return DispatchUpdateResult(
        scheduled=bool(ut.scheduled),
        current_bundle_id=ut.current_bundle_id,
        error="",
    )


@activity.defn
async def get_vm_toolkit_state(vm_id: str) -> ToolkitState:
    """Read the VM's current toolkit columns from state-service."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.get_developer_vm(GetDeveloperVmRequest(vm_id=vm_id))
    finally:
        await close_channel_safely(channel)
    vm = resp.vm
    return ToolkitState(
        installed_bundle_id=vm.installed_bundle_id,
        update_status=vm.update_status,
        requested_bundle_id=vm.requested_bundle_id,
        update_error=vm.update_error,
    )


@activity.defn
async def record_toolkit_update_result(
    vm_id: str, status: str, bundle_id: str, error: str, actor_id: str,
) -> None:
    """Write the terminal update outcome to state-service (+ audit)."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.record_toolkit_update_result(
            RecordToolkitUpdateResultRequest(
                vm_id=vm_id,
                status=status,
                bundle_id=bundle_id,
                error=error,
                actor_id=actor_id,
            ),
        )
    finally:
        await close_channel_safely(channel)
