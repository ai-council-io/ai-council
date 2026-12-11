"""A machine whose agent cannot act as a task's owner never runs anyone else's task (RN-3.1c).

Since RN-3.1 an agent asks Council whom each task acts as and runs the task as its owner. An agent
whose toolkit predates that does not ask: its task's claude reaches Council with the MACHINE's
token, which the gateway reads as the machine's owner. For the owner's own task that is the same
person and nothing changes; for another person's task it would show that person the machine
owner's projects and sign their work as the machine owner.

So agent-gateway learns what the agent can do from its hello (``AgentHello.capabilities``) and
refuses such a turn before it reaches the agent — ending it in words the person reads in the chat,
the way any turn that never started is ended (``TurnSupervisor.terminalize``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest
from agent_gateway.internal_servicer import AgentGatewayServicer
from agent_gateway.prompt_persistence import PromptEventPersister
from agent_gateway.registry import InFlightRegistry
from agent_gateway.toolkit_gate import TASK_IDENTITY_CAPABILITY, TOOLKIT_OUTDATED_CODE
from agent_gateway.turn_supervisor import TurnSupervisor
from ai_council_proto.ai_council.agent.v1 import RpcRequest, RpcResponse, RunPromptRequest, RunPromptResponse
from ai_council_proto.ai_council.agent_gateway.v1 import DispatchToAgentRequest
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
    GetTaskRequest,
    GetTaskResponse,
    PromptChatEventEnvelope,
    RecordPromptEventsResponse,
    Task,
)
from ai_council_shared.prompt_events import current_oneof as _current_oneof
from council_agent.capabilities import AGENT_CAPABILITIES, TASK_IDENTITY
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

_VM = "vm-a"


class _State:
    """state-service as the gate and the history writer read it: one task, one machine."""

    def __init__(self, *, task_owner: str, vm_owner: str = "user-a") -> None:
        self.task_owner = task_owner
        self.vm_owner = vm_owner
        self.history: list[PromptChatEventEnvelope] = []

    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse:
        if request.task_id != "task-1":
            raise GRPCError(GRPCStatus.NOT_FOUND, "task not found")
        return GetTaskResponse(task=Task(id="task-1", user_id=self.task_owner, vm_id=_VM, status="active"))

    async def get_developer_vm(self, request: GetDeveloperVmRequest, /) -> GetDeveloperVmResponse:
        if request.vm_id != _VM:
            raise GRPCError(GRPCStatus.NOT_FOUND, "vm not found")
        return GetDeveloperVmResponse(vm=DeveloperVm(id=_VM, user_id=self.vm_owner, name="shared"))

    async def record_prompt_events(
        self, request_iterator: AsyncIterator[PromptChatEventEnvelope],
    ) -> RecordPromptEventsResponse:
        async for envelope in request_iterator:
            self.history.append(envelope)
        return RecordPromptEventsResponse(rows_persisted=len(self.history))


def _turn() -> DispatchToAgentRequest:
    return DispatchToAgentRequest(
        vm_id=_VM,
        rpc_request=RpcRequest(
            request_id="turn-1",
            run_prompt=RunPromptRequest(task_id="task-1", message="hi", provider="claude-code"),
        ),
        timeout_seconds=30,
    )


async def _servicer(state: _State, capabilities: frozenset[str]):  # noqa: ANN202 — (servicer, session)
    registry = InFlightRegistry(agent_grace_seconds=0)
    session = await registry.register(_VM, capabilities=capabilities)
    session.ensure_turn_supervisor(lambda s: TurnSupervisor(s, PromptEventPersister(state)))
    return AgentGatewayServicer(registry=registry, state_client=state), session


@pytest.mark.asyncio
async def test_an_old_toolkit_is_refused_a_turn_of_someone_else_s_task() -> None:
    state = _State(task_owner="user-b")
    servicer, session = await _servicer(state, frozenset())

    response = await asyncio.wait_for(servicer.dispatch_to_agent(_turn()), timeout=5)

    sent = [session.outbound.get_nowait() for _ in range(session.outbound.qsize())]
    ops = [_current_oneof(m.rpc_request, "payload") for m in sent if m.rpc_request is not None]
    assert "run_prompt" not in ops, f"the agent never received the turn, it got {ops}"
    assert response.rpc_response is not None
    assert "toolkit" in response.rpc_response.error.lower()
    errors = [json.loads(e.payload_json) for e in state.history if e.event_kind == "error"]
    assert [e.get("code") for e in errors] == [TOOLKIT_OUTDATED_CODE], "the person reads the refusal in the chat"
    assert "update" in str(errors[0].get("message", "")).lower(), "the sentence says what fixes it"


async def _forwarded(state: _State, capabilities: frozenset[str]) -> bool:
    servicer, session = await _servicer(state, capabilities)
    dispatch = asyncio.ensure_future(servicer.dispatch_to_agent(_turn()))
    sent = await asyncio.wait_for(session.outbound.get(), timeout=5)
    supervisor = session.turn_supervisor
    assert supervisor is not None
    await supervisor.complete("turn-1", RpcResponse(request_id="turn-1", run_prompt=RunPromptResponse()))
    await asyncio.wait_for(dispatch, timeout=5)
    return sent.rpc_request is not None and sent.rpc_request.request_id == "turn-1"


@pytest.mark.asyncio
async def test_control_an_agent_that_acts_as_the_owner_runs_anyone_s_task() -> None:
    assert await _forwarded(_State(task_owner="user-b"), frozenset({TASK_IDENTITY_CAPABILITY}))


@pytest.mark.asyncio
async def test_control_an_old_toolkit_still_runs_its_owner_s_own_task() -> None:
    assert await _forwarded(_State(task_owner="user-a"), frozenset())


def test_the_agent_and_the_gateway_name_the_capability_alike() -> None:
    """The two packages share no code: the name is spelled twice, and a typo on either side would
    refuse every task of every new agent."""
    assert TASK_IDENTITY == TASK_IDENTITY_CAPABILITY
    assert TASK_IDENTITY in AGENT_CAPABILITIES
