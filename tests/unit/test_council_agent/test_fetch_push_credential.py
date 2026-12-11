"""Tests for ``fetch_push_credential`` agent-side helper (T8.3.1.b).

Thin wrapper over ``AgentRpcDispatcher.call(request_push_credential=…)``
that op handlers (T8.3.2 Push) call JIT before running ``git push``.
The wrapper:
  * builds the typed `RequestPushCredentialRequest` payload
  * calls dispatcher and unwraps the response into a small
    ``PushCredential`` dataclass
  * surfaces dispatcher errors verbatim (AgentRpcError /
    AgentRpcTimeoutError just propagate)
  * raises ``NoActiveStreamError`` when called with ``dispatcher=None``
    (no active session — agent is between reconnects)
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentRpcResponse,
    RequestPushCredentialRequest,
    RequestPushCredentialResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from council_agent.fetch_push_credential import (
    NoActiveStreamError,
    PushCredential,
    fetch_push_credential,
)


def _ok_response(token: str = "tok-abc") -> AgentRpcResponse:
    return AgentRpcResponse(
        request_id="ignored",
        error="",
        request_push_credential=RequestPushCredentialResponse(
            username="oauth2",
            token=token,
            expires_at=Timestamp(seconds=1700000000, nanos=0),
        ),
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_returns_push_credential_from_dispatcher_response() -> None:
    dispatcher = AsyncMock()
    dispatcher.call = AsyncMock(return_value=_ok_response(token="real-token"))

    creds = await fetch_push_credential(
        dispatcher=dispatcher,
        provider="github",
        provider_repo_id="acme/alpha",
    )

    assert isinstance(creds, PushCredential)
    assert creds.username == "oauth2"
    assert creds.token == "real-token"
    assert creds.expires_at_seconds == 1700000000


@pytest.mark.asyncio
async def test_dispatcher_called_with_typed_request_payload() -> None:
    dispatcher = AsyncMock()
    dispatcher.call = AsyncMock(return_value=_ok_response())

    await fetch_push_credential(
        dispatcher=dispatcher,
        provider="gitlab",
        provider_repo_id="42",
    )

    dispatcher.call.assert_awaited_once()
    kwargs = dispatcher.call.await_args.kwargs
    assert "request_push_credential" in kwargs
    payload = kwargs["request_push_credential"]
    assert isinstance(payload, RequestPushCredentialRequest)
    assert payload.provider == "gitlab"
    assert payload.provider_repo_id == "42"


# ---------------------------------------------------------------------------
# No active stream
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raises_when_dispatcher_is_none() -> None:
    """``StreamClient.current_dispatcher`` is None outside an active
    session. The helper must fail loud rather than NoneType-attribute
    crash so op handlers can decide to wait or surface an error."""
    with pytest.raises(NoActiveStreamError):
        await fetch_push_credential(
            dispatcher=None,
            provider="github",
            provider_repo_id="acme/alpha",
        )


# ---------------------------------------------------------------------------
# Local validation — fail-fast (mirror handler factory contract)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_provider_raises_value_error_locally() -> None:
    dispatcher = AsyncMock()
    with pytest.raises(ValueError, match="provider"):
        await fetch_push_credential(
            dispatcher=dispatcher, provider="", provider_repo_id="repo",
        )
    dispatcher.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_provider_repo_id_raises_value_error_locally() -> None:
    dispatcher = AsyncMock()
    with pytest.raises(ValueError, match="provider_repo_id"):
        await fetch_push_credential(
            dispatcher=dispatcher, provider="github", provider_repo_id="",
        )
    dispatcher.call.assert_not_awaited()


# ---------------------------------------------------------------------------
# Error transparency — dispatcher exceptions propagate verbatim
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_rpc_error_propagates_verbatim() -> None:
    """When Council returns ``AgentRpcResponse(error=…)``, dispatcher
    raises ``AgentRpcError``. The helper does not wrap or rebrand —
    op handlers want to see the original Council-side reason."""
    from council_agent.agent_rpc_dispatcher import AgentRpcError

    dispatcher = AsyncMock()
    dispatcher.call = AsyncMock(
        side_effect=AgentRpcError("user not connected to forge"),
    )

    with pytest.raises(AgentRpcError, match="user not connected to forge"):
        await fetch_push_credential(
            dispatcher=dispatcher,
            provider="github",
            provider_repo_id="acme/alpha",
        )


@pytest.mark.asyncio
async def test_agent_rpc_timeout_propagates_verbatim() -> None:
    from council_agent.agent_rpc_dispatcher import AgentRpcTimeoutError

    dispatcher = AsyncMock()
    dispatcher.call = AsyncMock(side_effect=AgentRpcTimeoutError("timed out"))

    with pytest.raises(AgentRpcTimeoutError, match="timed out"):
        await fetch_push_credential(
            dispatcher=dispatcher,
            provider="github",
            provider_repo_id="acme/alpha",
        )


# ---------------------------------------------------------------------------
# Defensive — agent contract violation (success but missing payload)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_response_with_no_payload_raises_runtime_error() -> None:
    """Council should always populate `request_push_credential` on
    success per AgentRpcResponse contract (T8.3.0.c). If it doesn't,
    something is broken — surface as RuntimeError rather than silently
    return zero-valued credential."""
    dispatcher = AsyncMock()
    bad_response = AgentRpcResponse(
        request_id="x", error="",
        # No payload set on success — agent contract violation.
    )
    dispatcher.call = AsyncMock(return_value=bad_response)

    with pytest.raises(RuntimeError, match="missing|empty|payload"):
        await fetch_push_credential(
            dispatcher=dispatcher,
            provider="github",
            provider_repo_id="acme/alpha",
        )
