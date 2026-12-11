"""Update on a machine whose updater cannot read what Council serves is refused at once, in words.

An agent installed from wheels carries the updater of that time. It fails on the current manifest
(``manifest parse error: 'wheels'``) and does not restart the agent, which is the only road its
verdict has to Council. Measured 2026-11-02 on a real VM of release 10-25: ten minutes of
``updating``, then ``timed_out`` saying "it may have rolled back", with nothing changed on the VM.
That updater cannot be fixed from here, but the agent says what it can do when it connects: one
from the wheels era names no capability, so Council knows before it asks and can name the way out.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from agent_gateway.internal_servicer import AgentGatewayServicer
from agent_gateway.registry import InFlightRegistry
from agent_gateway.toolkit_gate import TASK_IDENTITY_CAPABILITY
from ai_council_proto.ai_council.agent.v1 import (
    CancelTurnRequest,
    RpcRequest,
    RpcResponse,
    UpdateToolkitRequest,
    UpdateToolkitResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import DispatchToAgentRequest
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from orchestrator_service.activities import toolkit as toolkit_activities

_VM = "vm-a"


def _update() -> DispatchToAgentRequest:
    return DispatchToAgentRequest(
        vm_id=_VM,
        rpc_request=RpcRequest(request_id="update-1", update_toolkit=UpdateToolkitRequest(target_bundle_id="bnew")),
        timeout_seconds=30,
    )


async def _servicer(capabilities: frozenset[str]):  # noqa: ANN202 — (servicer, session)
    registry = InFlightRegistry(agent_grace_seconds=0)
    session = await registry.register(_VM, capabilities=capabilities)
    return AgentGatewayServicer(registry=registry, state_client=object()), session  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_an_agent_naming_no_capability_is_refused_without_being_asked() -> None:
    servicer, session = await _servicer(frozenset())

    with pytest.raises(GRPCError) as refused:
        await servicer.dispatch_to_agent(_update())

    assert refused.value.status == GRPCStatus.FAILED_PRECONDITION
    message = str(refused.value.message)
    assert "the token it already has" in message, "the way out keeps the machine's own token"
    assert "updating the agent on a VM" in message, "the guide's section is named in words"
    # Machines with this updater came from the offline bundle, whose guide the open tree does
    # not carry; a file name here would send an open-build reader to nothing.
    assert "INSTALL" not in message
    assert session.outbound.qsize() == 0, "the old updater never receives a request it cannot serve"


@pytest.mark.asyncio
async def test_control_an_agent_with_the_capability_gets_the_update() -> None:
    servicer, session = await _servicer(frozenset({TASK_IDENTITY_CAPABILITY}))

    dispatch = asyncio.ensure_future(servicer.dispatch_to_agent(_update()))
    sent = await asyncio.wait_for(session.outbound.get(), timeout=5)
    session.resolve_pending(
        "update-1", RpcResponse(request_id="update-1", update_toolkit=UpdateToolkitResponse(scheduled=True)),
    )
    response = await asyncio.wait_for(dispatch, timeout=5)

    assert sent.rpc_request is not None
    assert sent.rpc_request.request_id == "update-1"
    assert response.rpc_response is not None


@pytest.mark.asyncio
async def test_control_an_old_agent_still_receives_every_other_operation() -> None:
    servicer, session = await _servicer(frozenset())
    request = DispatchToAgentRequest(
        vm_id=_VM,
        rpc_request=RpcRequest(request_id="cancel-1", cancel_turn=CancelTurnRequest(prompt_request_id="turn-1")),
        timeout_seconds=30,
    )

    dispatch = asyncio.ensure_future(servicer.dispatch_to_agent(request))
    sent = await asyncio.wait_for(session.outbound.get(), timeout=5)
    session.resolve_pending("cancel-1", RpcResponse(request_id="cancel-1"))
    await asyncio.wait_for(dispatch, timeout=5)

    assert sent.rpc_request is not None
    assert sent.rpc_request.request_id == "cancel-1"


@pytest.mark.asyncio
async def test_a_machine_with_no_agent_connected_is_not_called_old() -> None:
    """``capabilities_of`` answers empty for an unknown machine too, and that says nothing about its age."""
    servicer = AgentGatewayServicer(registry=InFlightRegistry(agent_grace_seconds=0), state_client=object())  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as refused:
        await servicer.dispatch_to_agent(_update())

    assert refused.value.status == GRPCStatus.FAILED_PRECONDITION
    assert "no agent connected" in str(refused.value.message)
    assert "INSTALL" not in str(refused.value.message)


@pytest.mark.asyncio
async def test_the_sentence_reaches_the_record_a_person_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real gateway refusal through the real activity: a status only it can read must not be
    flattened into "agent not connected" on the way to ``update_error``."""
    servicer, _session = await _servicer(frozenset())

    async def _through_the_gateway(vm_id: str, rpc_request_json: str, timeout_seconds: int) -> object:
        request = RpcRequest().from_json(rpc_request_json)
        return await servicer.dispatch_to_agent(
            DispatchToAgentRequest(vm_id=vm_id, rpc_request=request, timeout_seconds=timeout_seconds),
        )

    monkeypatch.setattr(toolkit_activities, "dispatch_to_agent", _through_the_gateway)

    result = await toolkit_activities.dispatch_update_toolkit(_VM, "bnew")

    assert result.scheduled is False
    assert "updating the agent on a VM" in result.error


def test_the_open_guide_holds_the_way_out_the_refusal_names() -> None:
    """The open tree's VM guide has the section the refusal sends a reader to, with the command
    that reinstalls under the machine's own token (the bundle's guide is held by the paid build's tests)."""
    guide = (Path(__file__).resolve().parents[3] / "docs" / "vm-install-guide.md").read_text()
    section = guide[guide.index("\n### Toolkit updates") :]
    section = section[: section.index("\n## ")]

    assert "updater cannot read the new manifest" in section
    assert "s/^AI_COUNCIL_AGENT_JWT_TOKEN=//p" in section, "the command that keeps the machine's own token"
