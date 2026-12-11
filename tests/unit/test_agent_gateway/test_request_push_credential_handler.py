"""Tests for the request_push_credential handler factory (T8.3.1.a).

The factory builds the agent-initiated handler that fetches a
short-lived ``git push`` credential JIT. Council-side flow:

    payload (provider, provider_repo_id) + vm_id (from stream JWT) →
    state.GetDeveloperVm(vm_id) → user_id →
    forge.GetPushCredential(user_id, provider, provider_repo_id) →
    RequestPushCredentialResponse(username, token, expires_at)

The handler is wired into AgentRpcHandlerHub at agent-gateway startup.
Failures bubble as exceptions — the hub catches them and surfaces as
``AgentRpcResponse(error=…)`` per T8.3.0.c contract.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from agent_gateway.handlers.request_push_credential import (
    make_request_push_credential_handler,
)
from ai_council_proto.ai_council.agent.v1 import (
    RequestPushCredentialRequest,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgePushCredential,
)
from ai_council_proto.ai_council.forge.v1 import (
    GetPushCredentialRequest as ForgeGetPushCredentialRequest,
)
from ai_council_proto.ai_council.forge.v1 import (
    GetPushCredentialResponse as ForgeGetPushCredentialResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
)


def _vm_response(*, vm_id: str = "vm-1", user_id: str = "user-7") -> GetDeveloperVmResponse:
    return GetDeveloperVmResponse(
        vm=DeveloperVm(
            id=vm_id,
            user_id=user_id,
            name="test-vm",
        ),
    )


def _forge_response(
    *, username: str = "oauth2", token: str = "tok-abc",
    expires_seconds: int = 1700000000,
) -> ForgeGetPushCredentialResponse:
    return ForgeGetPushCredentialResponse(
        credential=ForgePushCredential(
            username=username,
            token=token,
            expires_at=Timestamp(seconds=expires_seconds, nanos=0),
        ),
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handler_resolves_vm_then_calls_forge_with_resolved_user_id() -> None:
    state = AsyncMock()
    state.get_developer_vm = AsyncMock(return_value=_vm_response(user_id="user-42"))
    forge = AsyncMock()
    forge.get_push_credential = AsyncMock(return_value=_forge_response())

    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="acme/alpha", provider="github",
    )

    response = await handler(payload, "vm-7")

    # State call shape — used vm_id from arg.
    state.get_developer_vm.assert_awaited_once()
    state_args = state.get_developer_vm.await_args.args[0]
    assert isinstance(state_args, GetDeveloperVmRequest)
    assert state_args.vm_id == "vm-7"

    # Forge call shape — user_id from state response, others from payload.
    forge.get_push_credential.assert_awaited_once()
    forge_args = forge.get_push_credential.await_args.args[0]
    assert isinstance(forge_args, ForgeGetPushCredentialRequest)
    assert forge_args.user_id == "user-42"
    assert forge_args.provider == "github"
    assert forge_args.provider_repo_id == "acme/alpha"

    # Response mapping.
    assert response.username == "oauth2"
    assert response.token == "tok-abc"
    assert response.expires_at.seconds == 1700000000


@pytest.mark.asyncio
async def test_handler_passes_through_gitlab_provider_too() -> None:
    state = AsyncMock()
    state.get_developer_vm = AsyncMock(return_value=_vm_response())
    forge = AsyncMock()
    forge.get_push_credential = AsyncMock(
        return_value=_forge_response(username="oauth2", token="gl-tok"),
    )

    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="42", provider="gitlab",
    )
    response = await handler(payload, "vm-1")

    forge_args = forge.get_push_credential.await_args.args[0]
    assert forge_args.provider == "gitlab"
    assert forge_args.provider_repo_id == "42"
    assert response.token == "gl-tok"


# ---------------------------------------------------------------------------
# Error transparency — handler raises, hub catches in production (T8.3.0.c)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_state_failure_propagates_as_exception() -> None:
    """state.GetDeveloperVm failure must bubble — hub will turn it
    into an AgentRpcResponse error per T8.3.0.c contract."""
    state = AsyncMock()
    state.get_developer_vm = AsyncMock(side_effect=RuntimeError("state down"))
    forge = AsyncMock()  # never reached

    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="repo", provider="github",
    )

    with pytest.raises(RuntimeError, match="state down"):
        await handler(payload, "vm-1")
    forge.get_push_credential.assert_not_awaited()


@pytest.mark.asyncio
async def test_forge_failure_propagates_as_exception() -> None:
    state = AsyncMock()
    state.get_developer_vm = AsyncMock(return_value=_vm_response())
    forge = AsyncMock()
    forge.get_push_credential = AsyncMock(side_effect=RuntimeError("forge unreachable"))

    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="repo", provider="github",
    )

    with pytest.raises(RuntimeError, match="forge unreachable"):
        await handler(payload, "vm-1")


# ---------------------------------------------------------------------------
# Local validation — empty provider / provider_repo_id fail-fast
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_provider_raises_value_error_locally() -> None:
    state = AsyncMock()
    forge = AsyncMock()
    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="repo", provider="",
    )
    with pytest.raises(ValueError, match="provider"):
        await handler(payload, "vm-1")
    state.get_developer_vm.assert_not_awaited()
    forge.get_push_credential.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_provider_repo_id_raises_value_error_locally() -> None:
    state = AsyncMock()
    forge = AsyncMock()
    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="", provider="github",
    )
    with pytest.raises(ValueError, match="provider_repo_id"):
        await handler(payload, "vm-1")
    state.get_developer_vm.assert_not_awaited()
    forge.get_push_credential.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_vm_id_raises_value_error_locally() -> None:
    """vm_id should always be supplied by the hub from the JWT, but
    defensive check protects against stream/auth bugs."""
    state = AsyncMock()
    forge = AsyncMock()
    handler = make_request_push_credential_handler(
        state_client=state, forge_client=forge,
    )
    payload = RequestPushCredentialRequest(
        provider_repo_id="repo", provider="github",
    )
    with pytest.raises(ValueError, match="vm_id"):
        await handler(payload, "")
    state.get_developer_vm.assert_not_awaited()
