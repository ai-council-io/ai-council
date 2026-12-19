"""End-to-end CompleteOAuthFlow reorder tests (M3, ADR-024).

The critical M3 change: for an OAuth callback of a forge a person connects with their own
application the consumer's
``user_id`` is unknown until the one-time ``oauth_state`` row is
consumed, so per-user credentials MUST be resolved AFTER the consume.
These tests drive the whole path through the real
:class:`~forge_service.servicer.ForgeServicer` +
:class:`~forge_service.flow_provider.OAuthFlowProvider` +
:class:`~forge_service.credential_resolver.ForgeCredentialResolver` +
:class:`~forge_service.oauth.AuthorizationCodeFlow` in the tests' stand-in forge's dialect
(``user_scoped_stand_in``, under the listed name ``gitlab``), faking only the two real
boundaries: the state-service RPCs and the ``/oauth/token`` httpx call.

Asserted invariants:

* (a) a valid state whose user has creds completes and upserts the token;
* (b) an unknown / already-consumed state fails with the opaque
  ``FAILED_PRECONDITION`` state_invalid — no exchange;
* (c) a valid state whose user has NO configured creds fails with
  ``FAILED_PRECONDITION`` — and the one-time state is still consumed
  exactly once (replay protection intact), with no code exchange.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import CompleteOAuthFlowRequest, StartOAuthFlowRequest
from ai_council_proto.ai_council.state.v1 import (
    ConsumeOAuthStateRequest,
    ConsumeOAuthStateResponse,
    CreateOAuthStateRequest,
    CreateOAuthStateResponse,
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    OAuthState,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
)
from cryptography.fernet import Fernet
from forge_service.config import Settings
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.flow_provider import OAuthFlowProvider
from forge_service.forge_build import ForgeBuild
from forge_service.provider_table import ForgeTable
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE

_BASE_URL = "https://gitlab.example"
# Supplied by the api-gateway (derived from ui_base_url) on both the start
# and callback RPCs; the token exchange must echo it back.
_REDIRECT_URI = "https://council.example/api/v1/auth/forge/gitlab/callback"


class _InMemoryState:
    """In-memory state-service covering the callback path + creds lookup."""

    def __init__(self, *, gitlab_credential: dict[str, tuple[str, str]]) -> None:
        # user_id -> (client_id, client_secret); absence == not configured.
        self._creds = gitlab_credential
        self._rows: dict[str, OAuthState] = {}
        self.upserts: list[UpsertUserOAuthTokenRequest] = []
        self.consume_count = 0
        self.get_forge_credential_calls: list[str] = []

    # -- seeding (mimics a prior start_flow) ---------------------------------
    async def create_o_auth_state(
        self, create_o_auth_state_request: CreateOAuthStateRequest,
    ) -> CreateOAuthStateResponse:
        req = create_o_auth_state_request
        row = OAuthState(
            state=req.state,
            user_id=req.user_id,
            provider=req.provider,
            pkce_verifier=req.pkce_verifier,
            created_at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
        )
        self._rows[req.state] = row
        return CreateOAuthStateResponse(state_row=row)

    async def consume_o_auth_state(
        self, consume_o_auth_state_request: ConsumeOAuthStateRequest,
    ) -> ConsumeOAuthStateResponse:
        self.consume_count += 1
        row = self._rows.pop(consume_o_auth_state_request.state, None)
        if row is None:
            return ConsumeOAuthStateResponse(found=False)
        return ConsumeOAuthStateResponse(state_row=row, found=True)

    async def upsert_user_o_auth_token(
        self, upsert_user_o_auth_token_request: UpsertUserOAuthTokenRequest,
    ) -> UpsertUserOAuthTokenResponse:
        self.upserts.append(upsert_user_o_auth_token_request)
        return UpsertUserOAuthTokenResponse()

    async def delete_user_o_auth_token(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("unexpected")

    async def upsert_forge_installation(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("unexpected")

    async def delete_forge_installation(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("unexpected")

    async def upsert_forge_token_connection(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        raise AssertionError("unexpected")

    # -- per-user GitLab OAuth-app creds -------------------------------------
    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        req = get_forge_credential_request
        self.get_forge_credential_calls.append(req.user_id)
        row = self._creds.get(req.user_id)
        if req.provider != "gitlab" or row is None:
            return GetForgeCredentialResponse(found=False)
        client_id, client_secret = row
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                forge_revision="fixture-version",
                user_id=req.user_id,
                provider="gitlab",
                client_id=client_id,
                has_secret=bool(client_secret),
                base_url=_BASE_URL,
            ),
            client_secret=client_secret,
        )


class _FakeResolver:
    async def resolve(self, **_: Any) -> Any:  # pragma: no cover
        raise AssertionError("completion flow must not touch the adapter resolver")


def _settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        token_encryption_keys=[Fernet.generate_key().decode("ascii")],
    )


def _build(
    state: _InMemoryState,
    *,
    cipher: TokenCipher,
    http: httpx.AsyncClient,
    table: ForgeTable = STAND_IN_TABLE,
) -> ForgeServicer:
    settings = _settings()

    async def sysconfig(key: str) -> str | None:
        return _BASE_URL if key == "forge.gitlab.base_url" else None

    resolver = ForgeCredentialResolver(state_client=state)
    flow_provider = OAuthFlowProvider(
        build=ForgeBuild(settings=settings, forges=table),
        cipher=cipher,
        state_client=state,
        system_config=sysconfig,
        credential_resolver=resolver,
        repos_fetcher=_noop_repos_fetcher,
        http_client=http,
    )
    return ForgeServicer(
        adapter_resolver=_FakeResolver(), flow_provider=flow_provider, forges=table,
    )


async def _noop_repos_fetcher(_installation_id: str) -> str:  # pragma: no cover
    return "[]"


def _token_handler(captured: list[httpx.Request]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "access_token": "AC-fresh",
                "refresh_token": "RF-fresh",
                "expires_in": 7200,
                "scope": "read_api write_repository",
                "token_type": "Bearer",
            },
        )

    return handler


async def _seed_state(state: _InMemoryState, *, nonce: str, user_id: str) -> None:
    await state.create_o_auth_state(
        CreateOAuthStateRequest(
            state=nonce, user_id=user_id, provider="gitlab", pkce_verifier="verifier",
        ),
    )


@pytest.mark.asyncio
class TestCompleteFlowReorder:
    async def test_valid_state_with_creds_completes_and_upserts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        state = _InMemoryState(gitlab_credential={"u-1": ("cid-1", "csecret-1")})
        cipher = TokenCipher([Fernet.generate_key()])
        captured: list[httpx.Request] = []
        http = httpx.AsyncClient(transport=httpx.MockTransport(_token_handler(captured)))
        servicer = _build(state, cipher=cipher, http=http)
        monkeypatch.setattr("ai_council_shared.outbound_url._default_resolver", lambda _host: ["93.184.216.34"])
        started = await servicer.start_o_auth_flow(
            StartOAuthFlowRequest(user_id="u-1", provider="gitlab", redirect_uri=_REDIRECT_URI),
        )
        state.get_forge_credential_calls.clear()

        resp = await servicer.complete_o_auth_flow(
            CompleteOAuthFlowRequest(
                provider="gitlab",
                state=started.state,
                code="the-code",
                redirect_uri=_REDIRECT_URI,
            ),
        )

        assert resp.user_id == "u-1"
        # Creds resolved AFTER consume — u-1's row was queried.
        assert state.get_forge_credential_calls == ["u-1"]
        # Exchange used the per-user client_id/secret at the deployment base_url.
        assert len(captured) == 1
        exchange = captured[0]
        assert str(exchange.url) == f"{_BASE_URL}/oauth/token"
        body = dict(kv.split("=", 1) for kv in exchange.content.decode().split("&"))
        assert body["client_id"] == "cid-1"
        assert body["client_secret"] == "csecret-1"
        assert body["code"] == "the-code"
        # The token exchange echoes the redirect_uri the gateway passed.
        assert parse_qs(exchange.content.decode())["redirect_uri"] == [_REDIRECT_URI]
        # Token persisted, decryptable.
        assert len(state.upserts) == 1
        up = state.upserts[0]
        assert up.user_id == "u-1"
        assert cipher.decrypt(up.access_token_enc) == "AC-fresh"
        assert cipher.decrypt(up.refresh_token_enc) == "RF-fresh"
        await http.aclose()

    async def test_unknown_state_fails_opaque_and_skips_exchange(self) -> None:
        state = _InMemoryState(gitlab_credential={"u-1": ("cid-1", "csecret-1")})
        cipher = TokenCipher([Fernet.generate_key()])
        captured: list[httpx.Request] = []
        http = httpx.AsyncClient(transport=httpx.MockTransport(_token_handler(captured)))
        servicer = _build(state, cipher=cipher, http=http)
        # No state seeded — the nonce is unknown / already consumed.

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab",
                    state="never-started",
                    code="c",
                    redirect_uri=_REDIRECT_URI,
                ),
            )

        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert exc.value.message == "state_invalid"
        # Opaque failure: no creds lookup, no exchange, no upsert.
        assert state.get_forge_credential_calls == []
        assert captured == []
        assert state.upserts == []
        await http.aclose()

    async def test_valid_state_without_creds_fails_after_consuming_state(self) -> None:
        # base_url is set (GitLab deployed) but user u-2 has no OAuth app.
        state = _InMemoryState(gitlab_credential={})
        cipher = TokenCipher([Fernet.generate_key()])
        captured: list[httpx.Request] = []
        http = httpx.AsyncClient(transport=httpx.MockTransport(_token_handler(captured)))
        servicer = _build(state, cipher=cipher, http=http)
        await _seed_state(state, nonce="nonce-2", user_id="u-2")

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab",
                    state="nonce-2",
                    code="c",
                    redirect_uri=_REDIRECT_URI,
                ),
            )

        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert exc.value.message == "forge_reauth_required"
        # Creds were resolved for the consumed row's user_id (post-consume).
        assert state.get_forge_credential_calls == ["u-2"]
        # No code exchange, no token stored.
        assert captured == []
        assert state.upserts == []
        # The one-time state was consumed exactly once — a retry now fails
        # opaque (replay protection intact).
        assert state.consume_count == 1
        with pytest.raises(grpclib.GRPCError) as exc2:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab",
                    state="nonce-2",
                    code="c",
                    redirect_uri=_REDIRECT_URI,
                ),
            )
        assert exc2.value.message == "state_invalid"
        await http.aclose()
