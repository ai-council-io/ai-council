"""Forge connection failures through the real HTTP route and gRPC dispatch."""
from __future__ import annotations

import dataclasses
import logging
import socket

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.forge.v1 import CompleteOAuthFlowRequest, ForgeServiceStub, StartOAuthFlowRequest
from api_gateway.forge_access_log import ForgeCallbackAccessFilter, gateway_log_config
from cryptography.fernet import Fernet
from forge_service.config import Settings
from forge_service.crypto import TokenCipher
from forge_service.oauth_dialect import ClientAuth, OAuthDialect
from grpclib.testing import ChannelFor

from tests.unit.api_gateway.routes.test_forge_oauth import _client, _make_app
from tests.unit.test_forge_service.test_a_code_flow_resolves_credentials_after_the_state_is_consumed import (
    _REDIRECT_URI,
    _build,
    _InMemoryState,
)
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN, table_of, with_edition

_CALLBACK = "/api/v1/auth/forge/gitlab/callback"


@pytest.mark.parametrize(
    ("failure", "opaque_code", "grpc_status", "requests"),
    [
        ("internal", "forge_internal_address", grpclib.Status.FAILED_PRECONDITION, 0),
        ("metadata", "forge_metadata_address", grpclib.Status.FAILED_PRECONDITION, 0),
        ("dns", "forge_dns_temporary", grpclib.Status.UNAVAILABLE, 0),
        ("state", "state_invalid", grpclib.Status.FAILED_PRECONDITION, 0),
        ("grant", "forge_reauth_required", grpclib.Status.FAILED_PRECONDITION, 2),
        ("application", "forge_oauth_client", grpclib.Status.FAILED_PRECONDITION, 2),
        ("malformed", "forge_token_response", grpclib.Status.FAILED_PRECONDITION, 2),
        ("success", "", None, 2),
    ],
)
async def test_callback_reasons_and_secrets_through_grpc_and_gateway(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    failure: str, opaque_code: str, grpc_status: grpclib.Status | None, requests: int,
) -> None:
    caplog.set_level(logging.INFO)
    state = _InMemoryState(gitlab_credential={"u-1": ("app-id", "app-secret-marker")})
    seen: list[httpx.Request] = []
    addresses = ["93.184.216.34"]

    def resolve(_host: str) -> list[str]:
        if not addresses:
            raise socket.gaierror(socket.EAI_AGAIN, "dns-message-marker")
        return addresses

    def provider(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.params["client_secret"] == "app-secret-marker"
        assert request.url.params["code"] == "callback-code-marker"
        return _provider_response(failure)

    monkeypatch.setattr("ai_council_shared.outbound_url._default_resolver", resolve)
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        table = table_of(with_edition(STAND_IN, dialect=_query_dialect))
        service = _build(state, cipher=TokenCipher([Fernet.generate_key()]), http=http, table=table)
        async with ChannelFor([service]) as channel:
            await _drive_callback(ForgeServiceStub(channel), addresses, failure, opaque_code, grpc_status)

    assert len(seen) == requests
    assert len(state.upserts) == (2 if failure == "success" else 0)
    text = "\n".join(record.getMessage() for record in caplog.records if record.name != "httpx")
    for marker in ("provider-body-marker", "access-token-marker", "app-secret-marker", "dns-message-marker"):
        assert marker not in caplog.text
    assert "callback-code-marker" not in text
    assert "callback-code-marker" not in "\n".join(
        record.getMessage() for record in caplog.records if record.name == "httpx" and "POST" in record.getMessage()
    )
    if opaque_code:
        assert opaque_code in caplog.text


def _query_dialect(settings: Settings) -> OAuthDialect:
    return dataclasses.replace(STAND_IN.editions[0].dialect(settings), client_auth=ClientAuth.QUERY)


def _provider_response(failure: str) -> httpx.Response:
    if failure in {"grant", "application"}:
        error = "invalid_grant" if failure == "grant" else "invalid_client"
        return httpx.Response(400, json={"error": error, "error_description": "provider-body-marker"})
    return httpx.Response(200, json={
        "access_token": "access-token-marker", "refresh_token": "refresh-token-marker",
        "expires_in": "provider-body-marker" if failure == "malformed" else 7200,
    })


async def _drive_callback(
    stub: ForgeServiceStub, addresses: list[str], failure: str, code: str, status: grpclib.Status | None,
) -> None:
    start_request = StartOAuthFlowRequest(user_id="u-1", provider="gitlab", redirect_uri=_REDIRECT_URI)
    grpc_start = await stub.start_o_auth_flow(start_request)
    http_start = await stub.start_o_auth_flow(start_request)
    if failure == "internal":
        addresses[:] = ["10.0.0.12"]
    if failure == "metadata":
        addresses[:] = ["169.254.169.254"]
    if failure == "dns":
        addresses.clear()
    grpc_state = "unknown-state-marker" if failure == "state" else grpc_start.state
    http_state = "unknown-state-marker" if failure == "state" else http_start.state
    complete = CompleteOAuthFlowRequest(
        provider="gitlab", state=grpc_state, code="callback-code-marker", redirect_uri=_REDIRECT_URI,
    )
    if status is None:
        await stub.complete_o_auth_flow(complete)
    else:
        with pytest.raises(grpclib.GRPCError) as caught:
            await stub.complete_o_auth_flow(complete)
        assert caught.value.status == status
        assert caught.value.message == code
    app, pool = _make_app()
    pool.forge = stub
    async with await _client(app) as client:
        response = await client.get(_CALLBACK, params={"state": http_state, "code": complete.code})
    assert response.status_code == 302
    expected = f"/settings/forges?forge_error={code}" if code else "/settings/forges"
    assert response.headers["location"].endswith(expected)
    assert response.headers["referrer-policy"] == "no-referrer"


def test_gateway_access_log_keeps_callback_path_and_status() -> None:
    config = gateway_log_config()
    assert "forge_callback" in config["handlers"]["access"]["filters"]
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("client", "GET", f"{_CALLBACK}?code=callback-code-marker", "1.1", 302), None,
    )
    assert ForgeCallbackAccessFilter().filter(record)
    assert f"GET {_CALLBACK} HTTP/1.1" in record.getMessage()
    assert "302" in record.getMessage()
    assert "callback-code-marker" not in record.getMessage()
