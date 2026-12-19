"""Drive the open forge resolver through the client supplied to a new provider."""

from __future__ import annotations

import socket

import httpcore
import httpx
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
)
from ai_council_shared import outbound_url
from cryptography.fernet import Fernet
from forge_service.bootstrap import build_forge_deps
from forge_service.config import Settings
from forge_service.provider_table import table_with

from .test_outbound_transport import _FIRST, _HOST, _Network
from .test_outbound_transport import _clean_environment as _clean_environment
from .user_scoped_stand_in import STAND_IN, StandInAdapter, with_edition

_DENIED_ADDRESS = "10.77.0.3"


class _SavedConnection:
    async def get_forge_credential(self, request: GetForgeCredentialRequest) -> GetForgeCredentialResponse:
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                user_id=request.user_id,
                provider=request.provider,
                base_url=f"https://{_HOST}",
                auth_method="oauth_app",
                client_id="fixture-app",
                has_secret=True,
                forge_revision="fixture-version",
            ),
            client_secret="fixture-secret",
        )


def _unexpected_socket(*_args: object) -> None:
    pytest.fail("A connection escaped the in-memory HTTP backend")


@pytest.mark.asyncio
@pytest.mark.usefixtures("_clean_environment")
async def test_registered_provider_inherits_the_open_clients_address_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    network = _Network()
    address = _FIRST
    monkeypatch.setattr(outbound_url, "_default_resolver", lambda _host: [address])
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", network.connect_tcp)
    monkeypatch.setattr(socket.socket, "connect", _unexpected_socket)
    monkeypatch.setattr(socket.socket, "connect_ex", _unexpected_socket)
    provider = with_edition(STAND_IN, auth=lambda _tokens: httpx.Auth())
    deps = await build_forge_deps(
        Settings(token_encryption_keys=[Fernet.generate_key().decode("ascii")]),
        state_client=_SavedConnection(),
        forges=table_with([provider]),
    )
    try:
        adapter = await deps.resolver.resolve(user_id="fixture-user", provider=provider.provider)
        assert isinstance(adapter, StandInAdapter)
        assert (await adapter._client.get("/api/status")).text == "ok"
        assert [event for event in network.events if event[0] == "dial"] == [("dial", _FIRST, 443)]
        assert any(event[0] == "write" for event in network.events)

        address = _DENIED_ADDRESS
        before = len(network.events)
        with pytest.raises(outbound_url.OutboundUrlRefusedError) as refusal:
            await adapter._client.get("/api/status")
        assert refusal.value.code == "internal"
        assert all(event[0] not in {"dial", "write"} for event in network.events[before:])
    finally:
        await deps.close()
