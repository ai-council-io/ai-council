"""UpsertForgeTokenConnection and the credential read of a token connection (ADR-213).

Until a forge in the shared list is connected with a pasted token, the tests stand one up by
replacing GitLab's entry with a copy that allows it — the RPC reads the list, so the refusal
for the real entry and the acceptance for the copy are the same code answering two inputs.
"""
from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    GetForgeCredentialRequest,
    UpsertForgeTokenConnectionRequest,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS, AuthMethod
from cryptography.fernet import Fernet
from state_service import connection_rpcs
from state_service.crypto import SystemConfigCipher
from state_service.models import ForgeCredential, UserOAuthToken
from state_service.servicer import StateServiceImpl

_UID = "11111111-1111-1111-1111-111111111111"
_NOW = datetime(2026, 10, 22, tzinfo=UTC)


def _credential(auth_method: str = "personal_token") -> ForgeCredential:
    return ForgeCredential(
        user_id=_UID, provider="gitlab", auth_method=auth_method, client_id=None,
        client_secret_enc=None, base_url="https://git.example.test", updated_at=_NOW,
    )


def _token() -> UserOAuthToken:
    return UserOAuthToken(
        user_id=_UID, provider="gitlab", access_token_enc=b"sealed", refresh_token_enc=None,
        expires_at=None, scopes=["REPO_READ"], account_username="jdoe",
        created_at=_NOW, updated_at=_NOW,
    )


@pytest.fixture
def repo() -> MagicMock:
    repo = MagicMock()
    repo.upsert_forge_token_connection = AsyncMock(return_value=(_credential(), _token()))
    repo.get_forge_credential = AsyncMock(return_value=_credential())
    return repo


@pytest.fixture
def servicer(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(
        repo, system_config_cipher=SystemConfigCipher([Fernet.generate_key().decode()]),
    )


@pytest.fixture
def gitlab_takes_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = dataclasses.replace(
        FORGE_PROVIDERS["gitlab"],
        auth_methods=frozenset({AuthMethod.OAUTH_APP, AuthMethod.PERSONAL_TOKEN}),
    )
    monkeypatch.setattr(connection_rpcs, "forge_provider", lambda key: spec)


def _request(**overrides: object) -> UpsertForgeTokenConnectionRequest:
    fields: dict[str, object] = {
        "user_id": _UID, "provider": "gitlab", "base_url": "https://git.example.test",
        "access_token_enc": b"sealed", "expires_at": Timestamp(seconds=1_800_000_000),
        "scopes": ["REPO_READ"], "account_username": "jdoe", "forge_binding": "a" * 64,
    }
    fields.update(overrides)
    return UpsertForgeTokenConnectionRequest(**fields)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestUpsertForgeTokenConnection:
    async def test_a_forge_the_list_connects_otherwise_is_refused(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_token_connection(_request())
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "oauth_app" in str(exc.value.message)
        repo.upsert_forge_token_connection.assert_not_awaited()

    @pytest.mark.usefixtures("gitlab_takes_tokens")
    async def test_both_rows_go_to_the_repository_in_one_call(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        resp = await servicer.upsert_forge_token_connection(_request())
        kwargs = repo.upsert_forge_token_connection.await_args.kwargs
        assert (kwargs["user_id"], kwargs["provider"], kwargs["base_url"]) == (
            _UID, "gitlab", "https://git.example.test",
        )
        token = kwargs["token"]
        assert (token.access_token_enc, token.refresh_token_enc, token.account_username) == (
            b"sealed", None, "jdoe",
        )
        assert token.forge_binding == "a" * 64
        assert token.expires_at == datetime.fromtimestamp(1_800_000_000, tz=UTC)
        assert (resp.entry.auth_method, resp.entry.client_id, resp.entry.has_secret) == (
            "personal_token", "", False,
        )
        assert resp.token.account_username == "jdoe"

    @pytest.mark.usefixtures("gitlab_takes_tokens")
    @pytest.mark.parametrize(("field", "value", "named"), [
        ("base_url", "", "base_url"),
        ("access_token_enc", b"", "access_token_enc"),
        ("forge_binding", "", "forge_binding"),
        ("forge_binding", "legacy-audited", "forge_binding"),
        ("user_id", "", "user_id"),
    ])
    async def test_what_is_missing_is_named(
        self, servicer: StateServiceImpl, repo: MagicMock, field: str, value: object, named: str,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_token_connection(_request(**{field: value}))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert named in str(exc.value.message)
        repo.upsert_forge_token_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_token_connection_reads_back_without_a_secret_to_decrypt(
    servicer: StateServiceImpl,
) -> None:
    """The row of a pasted-token connection has no ciphertext; reading it must not try to
    decrypt one, and says how the user connects."""
    resp = await servicer.get_forge_credential(
        GetForgeCredentialRequest(user_id=_UID, provider="gitlab"),
    )
    assert resp.found
    assert (resp.entry.auth_method, resp.client_secret, resp.entry.base_url) == (
        "personal_token", "", "https://git.example.test",
    )


@pytest.mark.asyncio
async def test_the_login_a_cloud_token_is_signed_with_travels_both_ways(
    servicer: StateServiceImpl, repo: MagicMock,
) -> None:
    """Migration 080: Bitbucket Cloud signs an API token with the Atlassian account email. The
    shared list's real Bitbucket entry takes pasted tokens; the login reaches the repository and
    comes back on the token the RPC answers with."""
    stored = _token()
    stored.provider, stored.token_login = "bitbucket", "jane@example.test"
    repo.upsert_forge_token_connection = AsyncMock(return_value=(_credential(), stored))

    resp = await servicer.upsert_forge_token_connection(_request(
        provider="bitbucket", base_url="https://bitbucket.org", token_login="jane@example.test",
    ))

    assert repo.upsert_forge_token_connection.await_args.kwargs["token"].token_login == "jane@example.test"
    assert resp.token.token_login == "jane@example.test"
