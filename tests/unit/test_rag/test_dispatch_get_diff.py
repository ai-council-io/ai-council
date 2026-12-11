"""Tests for the rag-service GetDiff dispatch helper (T8.2.b.3.a).

Mirror of ``test_dispatch_suggest_commit_message`` for the ``GetDiff``
op (T4.6). The helper's only job is envelope translation: build a
``DispatchToAgentRequest`` carrying ``RpcRequest{get_diff=GetDiffRequest}``
with a fresh uuid4 request_id, await the agent-gateway, return the
``diff`` blob (or raise ``GetDiffDispatchError`` for both agent-side
errors and transport failures — single exception type so the glue
function in T8.2.b.3.b has one thing to catch).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    GetDiffResponse,
    RpcResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import GET_DIFF_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError, Status
from rag_service.dispatch_get_diff import (
    AgentStubFactory,
    GetDiffDispatchError,
    dispatch_get_diff,
)


@dataclass
class _Captured:
    last_request: DispatchToAgentRequest | None = None
    last_timeout: float | None = None


class _StubStub:
    """Minimal stand-in for AgentGatewayServiceStub."""

    def __init__(
        self,
        *,
        diff: str = "diff --git a/x b/x\n@@ -1 +1 @@\n-old\n+new\n",
        files_changed: int = 1,
        lines_added: int = 1,
        lines_removed: int = 1,
        agent_error: str = "",
        raises: BaseException | None = None,
    ) -> None:
        self._diff = diff
        self._files_changed = files_changed
        self._lines_added = lines_added
        self._lines_removed = lines_removed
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
                get_diff=GetDiffResponse(
                    diff=self._diff if not self._agent_error else "",
                    files_changed=self._files_changed if not self._agent_error else 0,
                    lines_added=self._lines_added if not self._agent_error else 0,
                    lines_removed=self._lines_removed if not self._agent_error else 0,
                ),
            ),
        )


def _factory(stub: _StubStub) -> AgentStubFactory:
    return cast(AgentStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_diff_blob_on_success() -> None:
    diff = "diff --git a/foo.py b/foo.py\n@@ -1 +1 @@\n-1\n+2\n"
    stub = _StubStub(diff=diff)
    out = await dispatch_get_diff(
        vm_id="vm-1",
        task_id="task-abc",
        agent_stub_factory=_factory(stub),
    )
    assert out == diff


@pytest.mark.asyncio
async def test_request_envelope_carries_get_diff_branch_and_uuid() -> None:
    stub = _StubStub()
    await dispatch_get_diff(
        vm_id="vm-1",
        task_id="task-abc",
        base_commit="abc123",
        include_untracked=True,
        agent_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert req.vm_id == "vm-1"
    inner = req.rpc_request
    assert inner.request_id and len(inner.request_id) >= 32
    assert inner.get_diff is not None
    payload = inner.get_diff
    assert payload.task_id == "task-abc"
    assert payload.base_commit == "abc123"
    assert payload.include_untracked is True


@pytest.mark.asyncio
async def test_default_base_commit_is_empty_for_head_diff() -> None:
    """Empty base_commit makes the agent run `git diff HEAD` per
    GetDiffRequest.base_commit semantics."""
    stub = _StubStub()
    await dispatch_get_diff(
        vm_id="vm-1",
        task_id="t",
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_request is not None
    payload = stub.captured.last_request.rpc_request.get_diff
    assert payload is not None
    assert payload.base_commit == ""


@pytest.mark.asyncio
async def test_default_include_untracked_is_true() -> None:
    """Workspace-task model: AI runners create new files; untracked
    must be included so the commit-message draft sees them."""
    stub = _StubStub()
    await dispatch_get_diff(
        vm_id="vm-1",
        task_id="t",
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_request is not None
    payload = stub.captured.last_request.rpc_request.get_diff
    assert payload is not None
    assert payload.include_untracked is True


@pytest.mark.asyncio
async def test_each_call_uses_fresh_request_id() -> None:
    stub_a = _StubStub()
    stub_b = _StubStub()
    await dispatch_get_diff(
        vm_id="vm-1", task_id="t",
        agent_stub_factory=_factory(stub_a),
    )
    await dispatch_get_diff(
        vm_id="vm-1", task_id="t",
        agent_stub_factory=_factory(stub_b),
    )
    a_id = stub_a.captured.last_request.rpc_request.request_id  # type: ignore[union-attr]
    b_id = stub_b.captured.last_request.rpc_request.request_id  # type: ignore[union-attr]
    assert a_id and b_id and a_id != b_id


@pytest.mark.asyncio
async def test_explicit_budget_threads_into_both_layers() -> None:
    """Budget rides the request; the transport deadline is DERIVED."""
    stub = _StubStub()
    await dispatch_get_diff(
        vm_id="vm-1", task_id="t",
        timeout_seconds=15.0,
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_request.timeout_seconds == 15  # type: ignore[union-attr]
    assert stub.captured.last_timeout == deadline_for_budget(15.0)


@pytest.mark.asyncio
async def test_default_budget_and_derived_transport() -> None:
    stub = _StubStub()
    await dispatch_get_diff(
        vm_id="vm-1", task_id="t",
        agent_stub_factory=_factory(stub),
    )
    assert stub.captured.last_request.timeout_seconds == (  # type: ignore[union-attr]
        GET_DIFF_BUDGET_SECONDS
    )
    assert stub.captured.last_timeout == deadline_for_budget(
        GET_DIFF_BUDGET_SECONDS,
    )


@pytest.mark.asyncio
async def test_returns_empty_string_for_clean_branch() -> None:
    """A clean tree (no diff) is not an error — the helper returns an
    empty string and lets the orchestrator (T8.2.b.3.b) decide whether
    to raise «no changes to commit»."""
    stub = _StubStub(diff="")
    out = await dispatch_get_diff(
        vm_id="vm-1", task_id="t",
        agent_stub_factory=_factory(stub),
    )
    assert out == ""


# ---------------------------------------------------------------------------
# Error envelope translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_side_error_raises_dispatch_error() -> None:
    stub = _StubStub(agent_error="task directory does not exist: /tmp/task-x")
    with pytest.raises(GetDiffDispatchError) as ei:
        await dispatch_get_diff(
            vm_id="vm-1", task_id="x",
            agent_stub_factory=_factory(stub),
        )
    assert "task directory does not exist" in str(ei.value)


@pytest.mark.asyncio
async def test_transport_grpc_error_wraps_into_dispatch_error() -> None:
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "agent-gateway down"))
    with pytest.raises(GetDiffDispatchError) as ei:
        await dispatch_get_diff(
            vm_id="vm-1", task_id="t",
            agent_stub_factory=_factory(stub),
        )
    msg = str(ei.value)
    assert "agent-gateway" in msg.lower() or "unavailable" in msg.lower()


@pytest.mark.asyncio
async def test_unexpected_exception_wraps_into_dispatch_error() -> None:
    stub = _StubStub(raises=RuntimeError("wire glitch"))
    with pytest.raises(GetDiffDispatchError) as ei:
        await dispatch_get_diff(
            vm_id="vm-1", task_id="t",
            agent_stub_factory=_factory(stub),
        )
    assert "wire glitch" in str(ei.value)


# ---------------------------------------------------------------------------
# Local validation (no gateway round-trip)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_vm_id_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(GetDiffDispatchError, match="vm_id"):
        await dispatch_get_diff(
            vm_id="",
            task_id="t",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None


@pytest.mark.asyncio
async def test_empty_task_id_rejected_locally() -> None:
    stub = _StubStub()
    with pytest.raises(GetDiffDispatchError, match="task_id"):
        await dispatch_get_diff(
            vm_id="vm-1",
            task_id="",
            agent_stub_factory=_factory(stub),
        )
    assert stub.captured.last_request is None
