"""Tests for ``AgentRpcDispatcher`` (T8.3.0.b, ADR-024 §4 Gitpod pattern).

The dispatcher is the agent-side half of the new agent-initiated RPC
direction (T8.3.0.a proto). It mints uuid4 request_ids, sends
``AgentMessage(agent_rpc_request=…)`` via the stream's outbound queue,
and awaits matching ``AgentRpcResponse`` frames via per-request
``asyncio.Future`` resolved by an external ``handle_response`` call
from the inbound handler.

Critical invariant under test (per T8.3.0.a knowledge note):
**separate request_id namespace from forward direction.** This module
mints + tracks its own ids; the existing forward-direction RpcResponse
frames go nowhere near this dispatcher.
"""
from __future__ import annotations

import asyncio

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    AgentRpcResponse,
    RequestPushCredentialRequest,
    RequestPushCredentialResponse,
    TaskDiffChangedRequest,
    TaskDiffChangedResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from council_agent.agent_rpc_dispatcher import (
    AgentRpcDispatcher,
    AgentRpcError,
    AgentRpcTimeoutError,
)


def _ok_response(request_id: str, *, token: str = "tok") -> AgentRpcResponse:
    """Helper — successful Council response for a given request_id."""
    return AgentRpcResponse(
        request_id=request_id,
        error="",
        request_push_credential=RequestPushCredentialResponse(
            username="oauth2",
            token=token,
            expires_at=Timestamp(seconds=1700000000, nanos=0),
        ),
    )


def _err_response(request_id: str, *, error: str) -> AgentRpcResponse:
    return AgentRpcResponse(
        request_id=request_id,
        error=error,
        request_push_credential=RequestPushCredentialResponse(),
    )


class _CapturingSend:
    """Records every outbound AgentMessage so tests can inspect them."""

    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_sends_agent_rpc_request_with_uuid_request_id() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload = RequestPushCredentialRequest(provider_repo_id="acme/alpha")

    async def _resolve_later() -> None:
        # Wait for the request to land in `send.sent`, then resolve.
        await asyncio.sleep(0)
        assert len(send.sent) == 1
        inner = send.sent[0].agent_rpc_request
        assert inner is not None
        disp.handle_response(_ok_response(inner.request_id))

    resolver = asyncio.create_task(_resolve_later())
    response = await disp.call(request_push_credential=payload, timeout=2.0)
    await resolver

    # Sent envelope shape.
    assert len(send.sent) == 1
    msg = send.sent[0]
    assert msg.agent_rpc_request is not None
    inner = msg.agent_rpc_request
    # request_id = uuid4().hex → 32 hex chars.
    assert inner.request_id and len(inner.request_id) == 32
    assert all(c in "0123456789abcdef" for c in inner.request_id)
    # Payload threaded through.
    assert inner.request_push_credential is not None
    assert inner.request_push_credential.provider_repo_id == "acme/alpha"

    # Response surfaced verbatim.
    assert response.request_id == inner.request_id
    assert response.error == ""
    assert response.request_push_credential is not None
    assert response.request_push_credential.token == "tok"


@pytest.mark.asyncio
async def test_two_concurrent_calls_use_distinct_request_ids() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload_a = RequestPushCredentialRequest(provider_repo_id="repo-a")
    payload_b = RequestPushCredentialRequest(provider_repo_id="repo-b")

    async def _resolve_both() -> None:
        # Both calls should have queued their requests by the time we
        # land here on the next event-loop tick.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(send.sent) == 2
        for sent_msg in send.sent:
            inner = sent_msg.agent_rpc_request
            assert inner is not None
            payload = inner.request_push_credential
            assert payload is not None
            disp.handle_response(
                _ok_response(
                    inner.request_id,
                    token="tok-" + payload.provider_repo_id,
                ),
            )

    resolver = asyncio.create_task(_resolve_both())
    results = await asyncio.gather(
        disp.call(request_push_credential=payload_a, timeout=2.0),
        disp.call(request_push_credential=payload_b, timeout=2.0),
    )
    await resolver

    # Two distinct request_ids in the outbound stream.
    inners = [msg.agent_rpc_request for msg in send.sent]
    assert all(i is not None for i in inners)
    ids = {i.request_id for i in inners if i is not None}
    assert len(ids) == 2

    # Each call returned its own payload (correlation via request_id).
    payloads = [r.request_push_credential for r in results]
    assert all(p is not None for p in payloads)
    tokens = {p.token for p in payloads if p is not None}
    assert tokens == {"tok-repo-a", "tok-repo-b"}


# ---------------------------------------------------------------------------
# Timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_raises_agent_rpc_timeout_when_no_response() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload = RequestPushCredentialRequest(provider_repo_id="repo")
    with pytest.raises(AgentRpcTimeoutError):
        await disp.call(request_push_credential=payload, timeout=0.05)

    # Pending registry must be cleaned — a stale future left around
    # would leak memory across reconnect cycles.
    assert disp.pending_count == 0


@pytest.mark.asyncio
async def test_default_timeout_is_60_seconds() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)
    assert disp.default_timeout_seconds == 60.0


# ---------------------------------------------------------------------------
# Error envelope
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_raises_agent_rpc_error_on_council_side_error() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload = RequestPushCredentialRequest(provider_repo_id="forbidden")

    async def _resolve_later() -> None:
        await asyncio.sleep(0)
        inner = send.sent[0].agent_rpc_request
        assert inner is not None
        disp.handle_response(
            _err_response(inner.request_id, error="user not connected to forge"),
        )

    resolver = asyncio.create_task(_resolve_later())
    with pytest.raises(AgentRpcError) as ei:
        await disp.call(request_push_credential=payload, timeout=2.0)
    await resolver

    # Original message preserved verbatim — operator-facing error.
    assert "user not connected to forge" in str(ei.value)
    # Registry cleaned after error too.
    assert disp.pending_count == 0


# ---------------------------------------------------------------------------
# Unknown / late response handling
# ---------------------------------------------------------------------------


def test_handle_response_with_unknown_request_id_does_not_crash() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    # Late frame for a long-cancelled or never-issued request_id:
    # MUST be silent (with log warning, not exception). If we crashed
    # here, one stale Council reply would tear down the inbound
    # handler.
    disp.handle_response(_ok_response("ghost-request-id"))


@pytest.mark.asyncio
async def test_handle_response_after_timeout_does_not_crash() -> None:
    """Council finally responds after the agent already timed out —
    the late frame must be silently dropped, not raise."""
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload = RequestPushCredentialRequest(provider_repo_id="repo")
    with pytest.raises(AgentRpcTimeoutError):
        await disp.call(request_push_credential=payload, timeout=0.05)

    # Council's late reply lands now — dispatcher must NOT crash.
    inner = send.sent[0].agent_rpc_request
    assert inner is not None
    disp.handle_response(_ok_response(inner.request_id))


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# T-WD-010-watcher — TaskDiffChanged op branch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_diff_changed_call_round_trips() -> None:
    """The dispatcher knows how to send a ``task_diff_changed`` payload
    (the second op-branch on AgentRpcRequest) and resolve its
    ``TaskDiffChangedResponse`` reply through the same machinery as
    the push-credential branch."""
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload = TaskDiffChangedRequest(
        task_id="task-abc",
        head_sha="0123456789abcdef0123456789abcdef01234567",
        working_tree_hash="a" * 64,
        # Wall-clock unix nanos.  Field is `int64`; a previous draft
        # constructed `at=Timestamp(...)` which betterproto silently
        # discarded — see file_watcher fix 2026-05-02.
        at_unix_nanos=1_700_000_000_000_000_000,
    )

    async def _resolve_later() -> None:
        await asyncio.sleep(0)
        assert len(send.sent) == 1
        inner = send.sent[0].agent_rpc_request
        assert inner is not None
        # The op branch on the wire must be ``task_diff_changed`` —
        # betterproto exposes the active oneof branch name via the
        # private ``_group_current`` discriminant, and accessing the
        # non-active branch raises AttributeError, so we assert on
        # the discriminant directly.
        assert inner._group_current.get("payload") == "task_diff_changed"  # noqa: SLF001
        assert inner.task_diff_changed is not None
        disp.handle_response(
            AgentRpcResponse(
                request_id=inner.request_id,
                error="",
                task_diff_changed=TaskDiffChangedResponse(),
            ),
        )

    resolver = asyncio.create_task(_resolve_later())
    response = await disp.call(task_diff_changed=payload, timeout=2.0)
    await resolver

    # Outbound payload threaded through verbatim.
    inner = send.sent[0].agent_rpc_request
    assert inner is not None
    assert inner.task_diff_changed is not None
    assert inner.task_diff_changed.task_id == "task-abc"
    assert (
        inner.task_diff_changed.head_sha
        == "0123456789abcdef0123456789abcdef01234567"
    )
    assert inner.task_diff_changed.working_tree_hash == "a" * 64
    # Regression guard for the at_unix_nanos field-name fix.
    assert inner.task_diff_changed.at_unix_nanos == 1_700_000_000_000_000_000

    # Response surfaces the op-branch back to the caller.
    assert response.task_diff_changed is not None
    assert response.error == ""


@pytest.mark.asyncio
async def test_call_with_no_payload_raises_value_error() -> None:
    """No op-payload kwarg ⇒ fail-fast at the agent boundary instead
    of round-tripping to Council."""
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    with pytest.raises(ValueError, match="no payload supplied"):
        await disp.call(timeout=1.0)
    assert disp.pending_count == 0


@pytest.mark.asyncio
async def test_call_with_two_payloads_raises_value_error() -> None:
    """Two op-payload kwargs at once ⇒ ValueError.  The proto's oneof
    would silently overwrite one branch with the other; we want a
    loud failure at the call-site."""
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    push_payload = RequestPushCredentialRequest(provider_repo_id="repo")
    diff_payload = TaskDiffChangedRequest(task_id="t")

    with pytest.raises(ValueError, match="exactly one payload"):
        await disp.call(request_push_credential=push_payload, task_diff_changed=diff_payload, timeout=1.0)


@pytest.mark.asyncio
async def test_cancellation_removes_pending_future_from_registry() -> None:
    send = _CapturingSend()
    disp = AgentRpcDispatcher(send=send)

    payload = RequestPushCredentialRequest(provider_repo_id="repo")

    async def _call_and_get_cancelled() -> None:
        await disp.call(request_push_credential=payload, timeout=10.0)

    task = asyncio.create_task(_call_and_get_cancelled())
    await asyncio.sleep(0)  # let the call queue itself
    # Sanity: future is in the registry.
    assert disp.pending_count == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Registry cleaned — cancellation must not leak the entry.
    assert disp.pending_count == 0
