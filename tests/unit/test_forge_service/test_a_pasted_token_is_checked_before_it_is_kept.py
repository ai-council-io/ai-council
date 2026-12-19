"""ConnectWithToken: the address, then the token, then the account, then the store (ADR-213).

Driven through the real servicer, its road and the real :class:`TokenConnector`; only the
forge's own token check (``verify_token``) and state-service are doubles. The tests' stand-in
forge (``user_scoped_stand_in``, under the listed name ``gitlab``) stands in, with a shared-list
entry copied so that it allows a pasted token: the road is held apart from any one forge's check,
and the refusal for the real entry and the acceptance for the copy are the same code. A real
forge's check through the same connector — Bitbucket Data Center's — is driven in
the paid build's tests.
"""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import ConnectWithTokenRequest, DisconnectForgeRequest
from ai_council_proto.ai_council.state.v1 import (
    DeleteForgeCredentialRequest,
    DeleteForgeCredentialResponse,
    DeleteUserOAuthTokenRequest,
    DeleteUserOAuthTokenResponse,
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    UpsertForgeTokenConnectionRequest,
    UpsertForgeTokenConnectionResponse,
    UserOAuthToken,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS, AuthMethod
from cryptography.fernet import Fernet
from forge_service import token_connection
from forge_service.config import Settings
from forge_service.connection_roads import OwnCredentialRoad
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.forge_build import ForgeBuild
from forge_service.provider_table import ForgeTable
from forge_service.token_auth import PresentedToken
from forge_service.token_connection import TokenConnector, TokenConnectorDeps
from forge_service.user_scoped import ForgeInstance, TokenIdentity, TokenRefusedError

from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN, with_edition

_UID = "u-1"
_PUBLIC = "93.184.216.34"  # a routable address; TEST-NET ranges count as internal


class _State:
    """state-service as the connector meets it: one credential row, one token row."""

    def __init__(self) -> None:
        self.upserts: list[UpsertForgeTokenConnectionRequest] = []
        self.method = ""
        self.deleted: list[str] = []

    async def upsert_forge_token_connection(
        self, upsert_forge_token_connection_request: UpsertForgeTokenConnectionRequest,
    ) -> UpsertForgeTokenConnectionResponse:
        req = upsert_forge_token_connection_request
        self.upserts.append(req)
        self.method = "personal_token"
        return UpsertForgeTokenConnectionResponse(
            entry=ForgeCredentialEntry(user_id=req.user_id, provider=req.provider,
                                       base_url=req.base_url, auth_method="personal_token"),
            token=UserOAuthToken(
                user_id=req.user_id, provider=req.provider, access_token_enc=req.access_token_enc,
                scopes=list(req.scopes), account_username=req.account_username,
                created_at=Timestamp(seconds=1_700_000_000),
            ),
        )

    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        if not self.method:
            return GetForgeCredentialResponse(found=False)
        return GetForgeCredentialResponse(found=True, entry=ForgeCredentialEntry(
            user_id=_UID, provider="gitlab", base_url="https://git.example.test",
            auth_method=self.method,
        ))

    async def delete_user_o_auth_token(
        self, delete_user_o_auth_token_request: DeleteUserOAuthTokenRequest,
    ) -> DeleteUserOAuthTokenResponse:
        self.deleted.append("token")
        return DeleteUserOAuthTokenResponse(deleted=True)

    async def delete_forge_credential(
        self, delete_forge_credential_request: DeleteForgeCredentialRequest,
    ) -> DeleteForgeCredentialResponse:
        self.deleted.append("credential")
        self.method = ""
        return DeleteForgeCredentialResponse(deleted=True)


class _Flows:
    """The flow source a road reads: no OAuth application, a real token connector."""

    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    def __init__(self, connector: TokenConnector) -> None:
        self.connector = connector
        self.code_flow_asked = 0

    async def get_code_flow(self, provider: str, user_id: str) -> None:  # noqa: ARG002
        self.code_flow_asked += 1

    async def get_code_completion_flow(self, provider: str) -> None:  # noqa: ARG002
        return None

    async def get_github_flow(self) -> None:
        return None

    def token_connector(self) -> TokenConnector:
        return self.connector


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """The stand-in under ``gitlab``, as if the shared list let people connect it with a token; a pinned DNS."""
    asked: list[tuple[str, str]] = []
    answer: dict[str, object] = {"identity": TokenIdentity(
        account_username="jdoe", scopes=("REPO_READ",),
        expires_at=datetime(2027, 1, 1, tzinfo=UTC),
    )}

    async def verify(instance: ForgeInstance, token: PresentedToken, http: httpx.AsyncClient) -> TokenIdentity:  # noqa: ARG001
        asked.append((instance.instance_url, token.token))
        outcome = answer["identity"]
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, TokenIdentity)
        return outcome

    spec = dataclasses.replace(
        FORGE_PROVIDERS["gitlab"], default_instance_url="https://git.example.test",
        auth_methods=frozenset({AuthMethod.OAUTH_APP, AuthMethod.PERSONAL_TOKEN}),
    )
    monkeypatch.setattr(token_connection, "forge_provider", lambda key: spec)
    forges = ForgeTable(
        user_scoped={"gitlab": with_edition(STAND_IN, verify_token=verify)},
        installation=frozenset(),
    )
    state = _State()
    cipher = TokenCipher([Fernet.generate_key()])
    credentials = ForgeCredentialResolver(state_client=state)
    dns = {"git.example.test": [_PUBLIC], "inside.example.test": ["10.0.0.5"]}
    connector = TokenConnector(TokenConnectorDeps(
        cipher=cipher, state_client=state, http_client=httpx.AsyncClient(),
        credential_resolver=credentials, resolver=lambda host: dns[host],
        build=ForgeBuild(settings=Settings(), forges=forges),  # type: ignore[call-arg]
    ))
    flows = _Flows(connector)
    return {
        "road": OwnCredentialRoad("gitlab", flows), "state": state, "cipher": cipher,
        "asked": asked, "answer": answer, "credentials": credentials, "flows": flows,
    }


def _connect(base_url: str = "https://git.example.test", token: str = "pasted") -> ConnectWithTokenRequest:
    return ConnectWithTokenRequest(user_id=_UID, provider="gitlab", base_url=base_url, token=token)


@pytest.mark.asyncio
class TestConnectWithToken:
    async def test_the_token_is_kept_sealed_with_the_account_the_forge_named(
        self, world: dict[str, object],
    ) -> None:
        road, state, cipher = world["road"], world["state"], world["cipher"]
        assert isinstance(road, OwnCredentialRoad) and isinstance(state, _State)
        assert isinstance(cipher, TokenCipher)
        credentials = world["credentials"]
        assert isinstance(credentials, ForgeCredentialResolver)
        before = credentials.generation(_UID, "gitlab")

        connection = await road.connect_with_token(_connect())

        (stored,) = state.upserts
        assert cipher.decrypt(stored.access_token_enc) == "pasted"
        assert b"pasted" not in stored.access_token_enc
        assert (stored.base_url, stored.account_username, list(stored.scopes)) == (
            "https://git.example.test", "jdoe", ["REPO_READ"],
        )
        assert stored.expires_at.seconds == int(datetime(2027, 1, 1, tzinfo=UTC).timestamp())
        assert (connection.auth_method, connection.account_username) == ("personal_token", "jdoe")
        # The cached credential is dropped, so the next adapter is built for the token.
        assert credentials.generation(_UID, "gitlab") == before + 1

    async def test_no_address_means_the_forge_s_one_public_address(
        self, world: dict[str, object],
    ) -> None:
        road = world["road"]
        assert isinstance(road, OwnCredentialRoad)
        await road.connect_with_token(_connect(base_url=""))
        assert world["asked"] == [("https://git.example.test", "pasted")]

    async def test_an_address_inside_the_network_is_refused_before_the_token_is_sent(
        self, world: dict[str, object],
    ) -> None:
        road = world["road"]
        assert isinstance(road, OwnCredentialRoad)
        with pytest.raises(grpclib.GRPCError) as exc:
            await road.connect_with_token(_connect(base_url="https://inside.example.test"))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert exc.value.message == "forge_internal_address"
        assert world["asked"] == []

    @pytest.mark.parametrize(("answer", "status", "words"), [
        (TokenRefusedError("GitLab refused the token (HTTP 401)"),
         grpclib.const.Status.INVALID_ARGUMENT, "forge_token_refused"),
        (TokenIdentity(account_username=""), grpclib.const.Status.INVALID_ARGUMENT, "anonymous"),
        (httpx.ConnectTimeout("slow"), grpclib.const.Status.UNAVAILABLE, "provider_unavailable"),
    ])
    async def test_a_token_the_forge_does_not_vouch_for_is_not_kept(
        self, world: dict[str, object], answer: object, status: grpclib.const.Status, words: str,
    ) -> None:
        road, state, outcome = world["road"], world["state"], world["answer"]
        assert isinstance(road, OwnCredentialRoad) and isinstance(state, _State)
        assert isinstance(outcome, dict)
        outcome["identity"] = answer
        with pytest.raises(grpclib.GRPCError) as exc:
            await road.connect_with_token(_connect())
        assert exc.value.status == status
        assert words in str(exc.value.message)
        assert state.upserts == []

    async def test_a_forge_the_list_connects_otherwise_refuses_before_anything(
        self, world: dict[str, object], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(token_connection, "forge_provider", lambda key: FORGE_PROVIDERS["gitlab"])
        road = world["road"]
        assert isinstance(road, OwnCredentialRoad)
        with pytest.raises(grpclib.GRPCError) as exc:
            await road.connect_with_token(_connect())
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "oauth_app" in str(exc.value.message)
        assert world["asked"] == []


@pytest.mark.asyncio
async def test_disconnecting_a_pasted_token_drops_it_without_an_oauth_flow(
    world: dict[str, object],
) -> None:
    road, state, flows = world["road"], world["state"], world["flows"]
    assert isinstance(road, OwnCredentialRoad) and isinstance(state, _State)
    assert isinstance(flows, _Flows)
    await road.connect_with_token(_connect())

    assert await road.disconnect(DisconnectForgeRequest(user_id=_UID, provider="gitlab")) is True
    # The token goes; the credential row stays, as an OAuth application's does.
    assert state.deleted == ["token"]
    assert flows.code_flow_asked == 0
