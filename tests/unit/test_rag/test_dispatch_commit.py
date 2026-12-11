"""Tests for the rag-service Commit dispatch helper (T8.2.d.1.b.1).

Mirror of ``test_dispatch_get_diff.py`` for the agent's ``Commit`` op
(T8.2.d.1.a). The helper builds the typed DispatchToAgent envelope,
returns a small ``CommitResult`` dataclass on success, and folds both
agent-side ``RpcResponse.error`` and transport exceptions into a
single ``CommitDispatchError`` so the upstream rag-service handler
(T8.2.d.1.b.2) has one thing to catch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    CommitResponse,
    RpcResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import COMMIT_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError, Status
from rag_service.dispatch_commit import (
    AgentStubFactory,
    CommitDispatchError,
    CommitResult,
    dispatch_commit,
)


@dataclass
class _Captured:
    last_request: DispatchToAgentRequest | None = None
    last_timeout: float | None = None


class _StubStub:
    """Minimal stand-in for AgentGatewayServiceStub.dispatch_to_agent."""

    def __init__(
        self,
        *,
        commit_sha: str = "0123456789abcdef0123456789abcdef01234567",
        commit_subject: str = "feat(stub): committed",
        signed: bool = False,
        agent_error: str = "",
        raises: BaseException | None = None,
    ) -> None:
        self._sha = commit_sha
        self._subject = commit_subject
        self._signed = signed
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
        return DispatchToAgentResponse(
            rpc_response=RpcResponse(
                request_id=request.rpc_request.request_id,
                error=self._agent_error,
                commit=CommitResponse(
                    commit_sha=self._sha if not self._agent_error else "",
                    commit_subject=self._subject if not self._agent_error else "",
                    signed=self._signed if not self._agent_error else False,
                ),
            ),
        )


def _factory(stub: _StubStub) -> AgentStubFactory:
    return cast(AgentStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_commit_result_on_success() -> None:
    stub = _StubStub(
        commit_sha="abcdef0123456789abcdef0123456789abcdef01",
        commit_subject="feat(workspace): wire commit dispatch",
        signed=True,
    )
    out = await dispatch_commit(
        vm_id="vm-1",
        task_id="task-abc",
        message="feat(workspace): wire commit dispatch",
        agent_stub_factory=_factory(stub),
    )
    assert isinstance(out, CommitResult)
    assert out.sha == "abcdef0123456789abcdef0123456789abcdef01"
    assert out.subject == "feat(workspace): wire commit dispatch"
    assert out.signed is True


@pytest.mark.asyncio
async def test_request_envelope_carries_commit_branch_and_uuid() -> None:
    stub = _StubStub()
    body = "feat(workspace): wire commit dispatch\n\nMulti-line body.\n"
    await dispatch_commit(
        vm_id="vm-1",
        task_id="task-abc",
        message=body,
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.vm_id == "vm-1"
    inner = req.rpc_request
    # request_id non-empty + uuid-shaped (hex >= 32 chars).
    assert inner.request_id and len(inner.request_id) >= 32
    assert inner.commit is not None
    payload = inner.commit
    assert payload.task_id == "task-abc"
    # Multi-line body MUST pass verbatim — agent uses argv-only invocation.
    assert payload.message == body


@pytest.mark.asyncio
async def test_each_call_uses_fresh_request_id() -> None:
    stub_a = _StubStub()
    stub_b = _StubStub()
    await dispatch_commit(
        vm_id="vm-1", task_id="t", message="feat: a",
        agent_stub_factory=_factory(stub_a),
    )
    await dispatch_commit(
        vm_id="vm-1", task_id="t", message="feat: b",
        agent_stub_factory=_factory(stub_b),
    )
    a_id = stub_a.captured.last_request.rpc_request.request_id  # type: ignore[union-attr]
    b_id = stub_b.captured.last_request.rpc_request.request_id  # type: ignore[union-attr]
    assert a_id and b_id and a_id != b_id


@pytest.mark.asyncio
async def test_explicit_budget_threads_into_both_layers() -> None:
    """Budget rides the request; the transport deadline is DERIVED."""
    stub = _StubStub()
    await dispatch_commit(
        vm_id="vm-1", task_id="t", message="feat: x",
        timeout_seconds=30.0,
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_request.timeout_seconds == 30  # type: ignore[union-attr]
    assert stub.captured.last_timeout == deadline_for_budget(30.0)


@pytest.mark.asyncio
async def test_default_budget_and_derived_transport() -> None:
    """Commit may take longer than a fast git op because GPG signing /
    pre-commit hooks can stretch wall time — the shared budget covers
    it, and the transport gets budget + margin so the gateway's
    wait_for fires first."""
    stub = _StubStub()
    await dispatch_commit(
        vm_id="vm-1", task_id="t", message="feat: x",
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_request.timeout_seconds == (  # type: ignore[union-attr]
        COMMIT_BUDGET_SECONDS
    )
    assert stub.captured.last_timeout == deadline_for_budget(
        COMMIT_BUDGET_SECONDS,
    )


@pytest.mark.asyncio
async def test_signed_false_when_agent_did_not_sign() -> None:
    stub = _StubStub(signed=False)
    out = await dispatch_commit(
        vm_id="vm-1", task_id="t", message="feat: x",
        agent_stub_factory=_factory(stub),
    )
    assert out.signed is False


# ---------------------------------------------------------------------------
# Error envelope translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_side_error_raises_dispatch_error_verbatim() -> None:
    """Canonical phrase from the commit handler — preserved so the
    rag-service status mapper (T8.2.d.1.b.2) can substring-match."""
    stub = _StubStub(
        agent_error="nothing to commit (working tree clean): ...",
    )
    with pytest.raises(CommitDispatchError) as ei:
        await dispatch_commit(
            vm_id="vm-1", task_id="t", message="feat: x",
            agent_stub_factory=_factory(stub),
        )
    assert "nothing to commit" in str(ei.value)


@pytest.mark.asyncio
async def test_transport_grpc_error_wraps_into_dispatch_error() -> None:
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "agent-gateway down"))
    with pytest.raises(CommitDispatchError) as ei:
        await dispatch_commit(
            vm_id="vm-1", task_id="t", message="feat: x",
            agent_stub_factory=_factory(stub),
        )
    msg = str(ei.value)
    assert "agent-gateway" in msg.lower() or "unavailable" in msg.lower()


@pytest.mark.asyncio
async def test_unexpected_exception_wraps_into_dispatch_error() -> None:
    stub = _StubStub(raises=RuntimeError("wire glitch"))
    with pytest.raises(CommitDispatchError) as ei:
        await dispatch_commit(
            vm_id="vm-1", task_id="t", message="feat: x",
            agent_stub_factory=_factory(stub),
        )
    assert "wire glitch" in str(ei.value)


# ---------------------------------------------------------------------------
# Local validation (no gateway round-trip)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_vm_id_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(CommitDispatchError, match="vm_id"):
        await dispatch_commit(
            vm_id="", task_id="t", message="feat: x",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None


@pytest.mark.asyncio
async def test_empty_task_id_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(CommitDispatchError, match="task_id"):
        await dispatch_commit(
            vm_id="vm-1", task_id="", message="feat: x",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None


@pytest.mark.asyncio
async def test_empty_message_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(CommitDispatchError, match="message"):
        await dispatch_commit(
            vm_id="vm-1", task_id="t", message="",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None


@pytest.mark.asyncio
async def test_whitespace_only_message_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(CommitDispatchError, match="message"):
        await dispatch_commit(
            vm_id="vm-1", task_id="t", message="  \n\t  ",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None
