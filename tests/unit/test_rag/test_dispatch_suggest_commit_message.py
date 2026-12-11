"""Tests for the rag-service agent dispatch helper (T8.2.b.2).

The helper wraps a single ``AgentGatewayService.DispatchToAgent`` call
that ships a ``SuggestCommitMessage`` op down the reverse-connect
stream to the council-agent on the developer's VM. Council-side
business is just envelope translation:

  * Stamp the RpcRequest with a unique request_id (uuid4).
  * Drop the assembled prompt + provider + model into the right
    oneof branch.
  * Carry the shared application budget in the request and derive the
    transport deadline from it (``deadline_for_budget``).
  * Translate ``RpcResponse.error`` (agent-side failure) and any
    transport exception into a single ``CommitMessageDispatchError``.

Tests inject a fake stub matching the same one-method Protocol pattern
T8.2.b.1 uses for the graph stub.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    RpcResponse,
    SuggestCommitMessageResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import (
    SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
)
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError, Status
from rag_service.dispatch_commit_message import (
    AgentStubFactory,
    CommitMessageDispatchError,
    dispatch_suggest_commit_message,
)

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class _Captured:
    last_request: DispatchToAgentRequest | None = None
    last_timeout: float | None = None


class _StubStub:
    """Minimal stand-in for AgentGatewayServiceStub."""

    def __init__(
        self,
        *,
        commit_message: str = "feat(stub): ok",
        agent_error: str = "",
        raises: BaseException | None = None,
    ) -> None:
        self._commit_message = commit_message
        self._agent_error = agent_error
        self._raises = raises
        self.captured = _Captured()

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None = None,
    ) -> DispatchToAgentResponse:
        self.captured.last_request = request
        self.captured.last_timeout = timeout
        if self._raises is not None:
            raise self._raises
        # Echo the request_id back, populate matching oneof branch.
        return DispatchToAgentResponse(
            rpc_response=RpcResponse(
                request_id=request.rpc_request.request_id,
                error=self._agent_error,
                suggest_commit_message=SuggestCommitMessageResponse(
                    commit_message=self._commit_message
                    if not self._agent_error
                    else "",
                ),
            ),
        )


def _factory(stub: _StubStub) -> AgentStubFactory:
    """Wrap the stub instance into a factory the helper can call."""
    return cast(AgentStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_commit_message_on_success() -> None:
    stub = _StubStub(commit_message="feat(workspace): wire dispatch")
    out = await dispatch_suggest_commit_message(
        vm_id="vm-1",
        task_id="task-abc",
        prompt="...prompt body...",
        provider="claude-code",
        model="sonnet",
        agent_stub_factory=_factory(stub),
    )
    assert out == "feat(workspace): wire dispatch"


@pytest.mark.asyncio
async def test_request_envelope_carries_oneof_and_unique_request_id() -> None:
    stub = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1",
        task_id="task-abc",
        prompt="please summarise",
        provider="codex",
        model="gpt-5",
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.vm_id == "vm-1"
    inner = req.rpc_request
    # request_id must be non-empty (proto contract); we generate uuid4
    # client-side, so length should be >= 32 chars (hex+dashes).
    assert inner.request_id and len(inner.request_id) >= 32
    # The oneof must carry the SuggestCommitMessage branch with all four
    # fields threaded through verbatim.
    assert inner.suggest_commit_message is not None
    payload = inner.suggest_commit_message
    assert payload.task_id == "task-abc"
    assert payload.prompt == "please summarise"
    assert payload.provider == "codex"
    assert payload.model == "gpt-5"


@pytest.mark.asyncio
async def test_each_call_uses_a_fresh_request_id() -> None:
    """Two consecutive dispatches must NOT collide on request_id —
    InFlightRegistry on agent-gateway rejects ALREADY_EXISTS for repeats."""
    stub_a = _StubStub()
    stub_b = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p1",
        provider="claude-code", model="sonnet",
        agent_stub_factory=_factory(stub_a),
    )
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p2",
        provider="claude-code", model="sonnet",
        agent_stub_factory=_factory(stub_b),
    )
    a_id = stub_a.captured.last_request.rpc_request.request_id  # type: ignore[union-attr]
    b_id = stub_b.captured.last_request.rpc_request.request_id  # type: ignore[union-attr]
    assert a_id and b_id and a_id != b_id


@pytest.mark.asyncio
async def test_default_budget_rides_the_request() -> None:
    """The shared one-shot budget (NOT a local 60s) bounds the gateway
    wait_for — a commit-message draft over a big diff legitimately takes
    minutes (incident 2026-08-06: killed at 60s mid-generation)."""
    stub = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p",
        provider="claude-code", model="sonnet",
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.timeout_seconds == SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS


@pytest.mark.asyncio
async def test_transport_deadline_is_derived_from_the_budget() -> None:
    """budget + margin on the wire, never the budget itself: the
    gateway's wait_for must fire FIRST so this caller gets the server's
    specific DEADLINE instead of racing it (the old code sent both equal
    — the two clocks expired at the same instant)."""
    stub = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p",
        provider="claude-code", model="sonnet",
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_timeout == deadline_for_budget(
        SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
    )
    assert stub.captured.last_timeout is not None
    assert stub.captured.last_timeout > SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS


@pytest.mark.asyncio
async def test_explicit_budget_threads_into_both_layers() -> None:
    """An override still splits budget (request) vs derived transport."""
    stub = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p",
        provider="claude-code", model="sonnet",
        timeout_seconds=10.0,
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.timeout_seconds == 10
    assert stub.captured.last_timeout == deadline_for_budget(10.0)


@pytest.mark.asyncio
async def test_budget_rides_the_inner_request_too() -> None:
    """The agent enforces the budget around the runner spawn — it can
    only see it on the INNER SuggestCommitMessageRequest (the gateway
    never inspects the oneof payload). Without the inner copy the VM
    side is unbounded (incident 2026-08-07: an 11-minute agentic loop
    outlived every Council-side deadline and kept burning tokens)."""
    stub = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p",
        provider="claude-code", model="sonnet",
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    inner = req.rpc_request.suggest_commit_message
    assert inner is not None
    assert inner.timeout_seconds == SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS


@pytest.mark.asyncio
async def test_explicit_budget_reaches_the_inner_request() -> None:
    stub = _StubStub()
    await dispatch_suggest_commit_message(
        vm_id="vm-1", task_id="t1", prompt="p",
        provider="claude-code", model="sonnet",
        timeout_seconds=42.0,
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    inner = req.rpc_request.suggest_commit_message
    assert inner is not None
    assert inner.timeout_seconds == 42


# ---------------------------------------------------------------------------
# Error envelope translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_side_error_raises_dispatch_error() -> None:
    stub = _StubStub(agent_error="task directory does not exist: /tmp/task-x")
    with pytest.raises(CommitMessageDispatchError) as ei:
        await dispatch_suggest_commit_message(
            vm_id="vm-1", task_id="x", prompt="p",
            provider="claude-code", model="sonnet",
            agent_stub_factory=_factory(stub),
        )
    # Error message must contain the agent's detail verbatim — the UI
    # surfaces this to the operator so they know what went wrong.
    assert "task directory does not exist" in str(ei.value)


@pytest.mark.asyncio
async def test_transport_grpc_error_wraps_into_dispatch_error() -> None:
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "agent-gateway down"))
    with pytest.raises(CommitMessageDispatchError) as ei:
        await dispatch_suggest_commit_message(
            vm_id="vm-1", task_id="t", prompt="p",
            provider="claude-code", model="sonnet",
            agent_stub_factory=_factory(stub),
        )
    msg = str(ei.value)
    # The transport failure category must be visible — caller decides
    # whether to retry or surface as 503 vs 4xx.
    assert "agent-gateway" in msg.lower() or "unavailable" in msg.lower()


@pytest.mark.asyncio
async def test_unexpected_exception_wraps_into_dispatch_error() -> None:
    stub = _StubStub(raises=RuntimeError("unexpected wire glitch"))
    with pytest.raises(CommitMessageDispatchError) as ei:
        await dispatch_suggest_commit_message(
            vm_id="vm-1", task_id="t", prompt="p",
            provider="claude-code", model="sonnet",
            agent_stub_factory=_factory(stub),
        )
    assert "unexpected wire glitch" in str(ei.value)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_vm_id_rejected_locally() -> None:
    """Don't bother the gateway — fail fast on a missing vm_id."""
    stub = _StubStub()
    with pytest.raises(CommitMessageDispatchError, match="vm_id"):
        await dispatch_suggest_commit_message(
            vm_id="",
            task_id="t",
            prompt="p",
            provider="claude-code",
            model="sonnet",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None


@pytest.mark.asyncio
async def test_empty_prompt_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(CommitMessageDispatchError, match="prompt"):
        await dispatch_suggest_commit_message(
            vm_id="vm-1",
            task_id="t",
            prompt="",
            provider="claude-code",
            model="sonnet",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None


@pytest.mark.asyncio
async def test_empty_provider_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(CommitMessageDispatchError, match="provider"):
        await dispatch_suggest_commit_message(
            vm_id="vm-1",
            task_id="t",
            prompt="p",
            provider="",
            model="sonnet",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None
