"""Unit tests for the per-user forge_credential servicer (M2).

Mirrors ``test_system_config_servicer`` — a MagicMock repo + a real
``SystemConfigCipher`` so encrypt-on-write / decrypt-on-read is exercised
end to end. Invariant under test: the client_secret is encrypted at rest and
NEVER surfaced in the metadata projection; only the decrypted-secret Get path
returns it (for internal forge-service callers).
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeleteForgeCredentialRequest,
    GetForgeCredentialRequest,
    UpsertForgeCredentialRequest,
)
from cryptography.fernet import Fernet
from state_service.crypto import SystemConfigCipher
from state_service.servicer import StateServiceImpl

_UID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def cipher() -> SystemConfigCipher:
    return SystemConfigCipher([Fernet.generate_key().decode()])


def _row(
    client_id: str,
    secret_enc: bytes,
    base_url: str | None = "https://gitlab.example",
) -> MagicMock:
    row = MagicMock()
    row.user_id = _UID
    row.provider = "gitlab"
    row.client_id = client_id
    row.client_secret_enc = secret_enc
    row.base_url = base_url
    row.auth_method = "oauth_app"
    row.forge_revision = "22222222-2222-2222-2222-222222222222"
    row.updated_at = datetime(2026, 7, 14, tzinfo=UTC)
    return row


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.get_forge_credential = AsyncMock(return_value=None)
    repo.upsert_forge_credential = AsyncMock()
    repo.delete_forge_credential = AsyncMock(return_value=False)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock, cipher: SystemConfigCipher) -> StateServiceImpl:
    return StateServiceImpl(repo_mock, system_config_cipher=cipher)


@pytest.mark.asyncio
class TestUpsert:
    async def test_encrypts_secret_and_returns_metadata_only(
        self, servicer: StateServiceImpl, repo_mock: MagicMock, cipher: SystemConfigCipher,
    ) -> None:
        repo_mock.upsert_forge_credential.return_value = _row("cid", b"ciphertext")
        resp = await servicer.upsert_forge_credential(
            UpsertForgeCredentialRequest(
                user_id=_UID, provider="gitlab",
                client_id="cid", client_secret="s3cret",
                base_url="https://gitlab.example",
            ),
        )
        # Secret persisted as ciphertext, decryptable back to the plaintext.
        kwargs = repo_mock.upsert_forge_credential.call_args.kwargs
        assert kwargs["client_id"] == "cid"
        assert cipher.decrypt(kwargs["client_secret_enc"]) == "s3cret"
        # Response carries only metadata — no secret field exists on the entry.
        assert resp.entry.client_id == "cid"
        assert resp.entry.has_secret is True
        assert resp.entry.forge_revision == "22222222-2222-2222-2222-222222222222"
        assert not hasattr(resp.entry, "client_secret")

    async def test_missing_client_id_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_credential(
                UpsertForgeCredentialRequest(
                    user_id=_UID, provider="gitlab", client_id="", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_client_secret_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_credential(
                UpsertForgeCredentialRequest(
                    user_id=_UID, provider="gitlab", client_id="c", client_secret="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_bad_provider_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_credential(
                UpsertForgeCredentialRequest(
                    user_id=_UID, provider="no-such-forge", client_id="c", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_user_id_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_credential(
                UpsertForgeCredentialRequest(
                    user_id="", provider="gitlab", client_id="c", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_no_cipher_fails_precondition(self, repo_mock: MagicMock) -> None:
        svc = StateServiceImpl(repo_mock, system_config_cipher=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await svc.upsert_forge_credential(
                UpsertForgeCredentialRequest(
                    user_id=_UID, provider="gitlab", client_id="c",
                    client_secret="s", base_url="https://gitlab.example",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION


@pytest.mark.asyncio
class TestGet:
    async def test_found_returns_decrypted_secret(
        self, servicer: StateServiceImpl, repo_mock: MagicMock, cipher: SystemConfigCipher,
    ) -> None:
        repo_mock.get_forge_credential.return_value = _row(
            "cid", cipher.encrypt("s3cret"),
        )
        resp = await servicer.get_forge_credential(
            GetForgeCredentialRequest(user_id=_UID, provider="gitlab"),
        )
        assert resp.found is True
        assert resp.entry.client_id == "cid"
        assert resp.entry.has_secret is True
        assert resp.entry.forge_revision == "22222222-2222-2222-2222-222222222222"
        assert resp.client_secret == "s3cret"
        # The instance travels with the pair — a client_id alone cannot be used.
        assert resp.entry.base_url == "https://gitlab.example"

    async def test_not_found(self, servicer: StateServiceImpl) -> None:
        resp = await servicer.get_forge_credential(
            GetForgeCredentialRequest(user_id=_UID, provider="gitlab"),
        )
        assert resp.found is False
        assert resp.client_secret == ""

    async def test_row_present_no_cipher_fails_precondition(
        self, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_forge_credential.return_value = _row("cid", b"x")
        svc = StateServiceImpl(repo_mock, system_config_cipher=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await svc.get_forge_credential(
                GetForgeCredentialRequest(user_id=_UID, provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION


@pytest.mark.asyncio
class TestDelete:
    async def test_delete_passthrough(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_forge_credential.return_value = True
        resp = await servicer.delete_forge_credential(
            DeleteForgeCredentialRequest(user_id=_UID, provider="gitlab"),
        )
        assert resp.deleted is True
        repo_mock.delete_forge_credential.assert_awaited_once_with(_UID, "gitlab")


@pytest.mark.asyncio
class TestUpsertInstancePairing:
    """An application and the instance that issued it are one unit (044)."""

    async def test_gitlab_upsert_without_base_url_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        """A GitLab application is issued BY an instance.

        Storing the pair alone is what made "which instance is this app from?"
        unanswerable — and let a user save an app that could never connect.
        """
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_forge_credential(
                UpsertForgeCredentialRequest(
                    user_id=_UID, provider="gitlab",
                    client_id="c", client_secret="s", base_url="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_github_upsert_needs_no_base_url(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """GitHub has no per-user instance — its App config is deployment-level."""
        repo_mock.upsert_forge_credential.return_value = _row("c", b"x", base_url=None)
        await servicer.upsert_forge_credential(
            UpsertForgeCredentialRequest(
                user_id=_UID, provider="github",
                client_id="c", client_secret="s",
            ),
        )
        assert repo_mock.upsert_forge_credential.call_args.kwargs["base_url"] is None
