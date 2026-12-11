"""Tests for ``AgentRpcHandlerHub`` (T8.3.0.c, ADR-024 §4 Gitpod pattern).

The hub is the Council-side counterpart of the agent's
``AgentRpcDispatcher`` (T8.3.0.b). It receives ``AgentRpcRequest``
frames from any open ControlChannel stream, looks up the matching
handler by oneof branch, invokes it, and pushes a terminal
``AgentRpcResponse`` envelope back onto the session's outbound queue
for the writer task to drain.

Critical design property under test: the hub itself does NOT track
pending state. There is no reverse `InFlightRegistry` mirroring T3.6.c
forward registry — Council doesn't await responses from itself, it
just *sends* them. The agent owns the awaiting future (per T8.3.0.b);
Council just dispatches → handles → pushes response → done.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from agent_gateway.agent_rpc_hub import AgentRpcHandlerHub
from agent_gateway.registry import StreamSession
from ai_council_proto.ai_council.agent.v1 import (
    AgentRpcRequest,
    CouncilMessage,
    RequestPushCredentialRequest,
    RequestPushCredentialResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp


def _make_session(vm_id: str = "vm-1") -> StreamSession:
    return StreamSession(vm_id=vm_id)


def _request_push_credential(
    *, request_id: str = "req-1", provider_repo_id: str = "acme/alpha"
) -> AgentRpcRequest:
    return AgentRpcRequest(
        request_id=request_id,
        request_push_credential=RequestPushCredentialRequest(
            provider_repo_id=provider_repo_id,
        ),
    )


# ---------------------------------------------------------------------------
# No registered handler → unknown-op error response
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_unknown_op_pushes_error_response() -> None:
    hub = AgentRpcHandlerHub()
    session = _make_session()
    req = _request_push_credential(request_id="req-42")

    await hub.dispatch(req, vm_id="vm-1", session=session)

    # One outbound CouncilMessage queued.
    assert session.outbound.qsize() == 1
    out: CouncilMessage = session.outbound.get_nowait()
    assert out.agent_rpc_response is not None
    response = out.agent_rpc_response
    # request_id echoed verbatim — agent's pending future correlates
    # by this id.
    assert response.request_id == "req-42"
    # Unknown op → non-empty error mentioning the op name so operators
    # debugging logs see what handler was missing.
    assert "request_push_credential" in response.error
    assert (
        "no handler" in response.error.lower()
        or "unknown" in response.error.lower()
    )


# ---------------------------------------------------------------------------
# Successful handler invocation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registered_handler_called_with_payload_and_vm_id() -> None:
    hub = AgentRpcHandlerHub()
    captured: dict[str, object] = {}

    async def _handler(
        payload: RequestPushCredentialRequest, vm_id: str
    ) -> RequestPushCredentialResponse:
        captured["payload"] = payload
        captured["vm_id"] = vm_id
        return RequestPushCredentialResponse(
            username="oauth2",
            token="tok-success",
            expires_at=Timestamp(seconds=1700000000, nanos=0),
        )

    hub.register_request_push_credential(_handler)
    session = _make_session(vm_id="vm-7")
    req = _request_push_credential(
        request_id="req-1", provider_repo_id="repo-x"
    )

    await hub.dispatch(req, vm_id="vm-7", session=session)

    # Handler received the payload + vm_id.
    assert captured["vm_id"] == "vm-7"
    payload = captured["payload"]
    assert isinstance(payload, RequestPushCredentialRequest)
    assert payload.provider_repo_id == "repo-x"

    # Response wrapped + pushed.
    out: CouncilMessage = session.outbound.get_nowait()
    assert out.agent_rpc_response is not None
    response = out.agent_rpc_response
    assert response.request_id == "req-1"
    assert response.error == ""
    assert response.request_push_credential is not None
    assert response.request_push_credential.username == "oauth2"
    assert response.request_push_credential.token == "tok-success"


# ---------------------------------------------------------------------------
# Handler raises → error response with exception text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handler_exception_caught_and_surfaced_as_error_response() -> None:
    hub = AgentRpcHandlerHub()

    async def _failing_handler(
        payload: RequestPushCredentialRequest, vm_id: str
    ) -> RequestPushCredentialResponse:
        msg = "user not connected to forge"
        raise RuntimeError(msg)

    hub.register_request_push_credential(_failing_handler)
    session = _make_session()
    req = _request_push_credential(request_id="req-bad")

    await hub.dispatch(req, vm_id="vm-1", session=session)

    out: CouncilMessage = session.outbound.get_nowait()
    response = out.agent_rpc_response
    assert response is not None
    assert response.request_id == "req-bad"
    # Error string preserves the exception's message — agent surfaces
    # this verbatim.
    assert "user not connected to forge" in response.error


# ---------------------------------------------------------------------------
# Concurrent dispatch — multiple agent_rpc_request frames don't interfere
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_concurrent_dispatches_both_complete() -> None:
    """Hub itself is stateless — concurrent dispatches must each push
    their own response onto the same session's outbound."""
    hub = AgentRpcHandlerHub()

    async def _slow_handler(
        payload: RequestPushCredentialRequest, vm_id: str
    ) -> RequestPushCredentialResponse:
        # Cheap yield to interleave the two coroutines.
        await asyncio.sleep(0)
        return RequestPushCredentialResponse(
            username="oauth2",
            token="tok-" + payload.provider_repo_id,
        )

    hub.register_request_push_credential(_slow_handler)
    session = _make_session()

    await asyncio.gather(
        hub.dispatch(
            _request_push_credential(request_id="r1", provider_repo_id="a"),
            vm_id="vm-1", session=session,
        ),
        hub.dispatch(
            _request_push_credential(request_id="r2", provider_repo_id="b"),
            vm_id="vm-1", session=session,
        ),
    )

    # Two responses queued, both with their own request_id.
    assert session.outbound.qsize() == 2
    out1: CouncilMessage = session.outbound.get_nowait()
    out2: CouncilMessage = session.outbound.get_nowait()
    ids = {
        out1.agent_rpc_response.request_id,  # type: ignore[union-attr]
        out2.agent_rpc_response.request_id,  # type: ignore[union-attr]
    }
    assert ids == {"r1", "r2"}


# ---------------------------------------------------------------------------
# Empty payload — defensive
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_with_no_payload_oneof_pushes_error_response() -> None:
    """An AgentRpcRequest with no payload set is a protocol error — the
    hub must surface that as an error response, not crash."""
    hub = AgentRpcHandlerHub()
    session = _make_session()
    # Build request with NO payload oneof set.
    req = AgentRpcRequest(request_id="req-empty")

    await hub.dispatch(req, vm_id="vm-1", session=session)

    out: CouncilMessage = session.outbound.get_nowait()
    response = out.agent_rpc_response
    assert response is not None
    assert response.request_id == "req-empty"
    assert "payload" in response.error.lower() or "empty" in response.error.lower()


# ---------------------------------------------------------------------------
# Handler signature contract — type alias surface
# ---------------------------------------------------------------------------


def test_handler_protocol_is_callable_async_returning_response() -> None:
    """The hub's `register_request_push_credential` accepts only callables
    matching the documented async signature. We don't enforce static
    typing in the hub itself (Python is duck-typed), but the test
    documents the expected shape so future ops follow the same pattern."""
    hub = AgentRpcHandlerHub()
    # Signature: (payload, vm_id) -> Awaitable[response_proto]
    handler: Callable[
        [RequestPushCredentialRequest, str],
        Awaitable[RequestPushCredentialResponse],
    ]

    async def _h(
        payload: RequestPushCredentialRequest, vm_id: str
    ) -> RequestPushCredentialResponse:
        return RequestPushCredentialResponse()

    handler = _h
    hub.register_request_push_credential(handler)
    # Just confirms registration didn't raise; behaviour tested elsewhere.
    assert hub.has_handler("request_push_credential")
