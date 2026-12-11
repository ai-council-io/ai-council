"""Unit tests for the per-user docsource_credential servicer (ADR-055).

Mirrors ``test_forge_credential_servicer`` — a MagicMock repo + a real
``SystemConfigCipher`` so encrypt-on-write / decrypt-on-read is exercised end
to end. Invariant under test: the client_secret is encrypted at rest and NEVER
surfaced in the metadata projection; only the decrypted-secret Get path returns
it (for internal docsource-service callers). Provider is fixed to
``google_drive``.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeleteDocSourceCredentialRequest,
    GetDocSourceCredentialRequest,
    UpsertDocSourceCredentialRequest,
)
from cryptography.fernet import Fernet
from state_service.crypto import SystemConfigCipher
from state_service.servicer import StateServiceImpl

_UID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def cipher() -> SystemConfigCipher:
    return SystemConfigCipher([Fernet.generate_key().decode()])


def _row(client_id: str, secret_enc: bytes) -> MagicMock:
    row = MagicMock()
    row.user_id = _UID
    row.provider = "google_drive"
    row.client_id = client_id
    row.client_secret_enc = secret_enc
    row.updated_at = datetime(2026, 7, 15, tzinfo=UTC)
    return row


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.get_docsource_credential = AsyncMock(return_value=None)
    repo.upsert_docsource_credential = AsyncMock()
    repo.delete_docsource_credential = AsyncMock(return_value=False)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock, cipher: SystemConfigCipher) -> StateServiceImpl:
    return StateServiceImpl(repo_mock, system_config_cipher=cipher)


@pytest.mark.asyncio
class TestUpsert:
    async def test_encrypts_secret_and_returns_metadata_only(
        self, servicer: StateServiceImpl, repo_mock: MagicMock, cipher: SystemConfigCipher,
    ) -> None:
        repo_mock.upsert_docsource_credential.return_value = _row("cid", b"ciphertext")
        resp = await servicer.upsert_doc_source_credential(
            UpsertDocSourceCredentialRequest(
                user_id=_UID, provider="google_drive",
                client_id="cid", client_secret="s3cret",
            ),
        )
        kwargs = repo_mock.upsert_docsource_credential.call_args.kwargs
        assert kwargs["client_id"] == "cid"
        assert cipher.decrypt(kwargs["client_secret_enc"]) == "s3cret"
        assert resp.entry.client_id == "cid"
        assert resp.entry.has_secret is True
        assert not hasattr(resp.entry, "client_secret")

    async def test_missing_client_id_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_doc_source_credential(
                UpsertDocSourceCredentialRequest(
                    user_id=_UID, provider="google_drive", client_id="", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_client_secret_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_doc_source_credential(
                UpsertDocSourceCredentialRequest(
                    user_id=_UID, provider="google_drive", client_id="c", client_secret="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_bad_provider_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_doc_source_credential(
                UpsertDocSourceCredentialRequest(
                    user_id=_UID, provider="dropbox", client_id="c", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_user_id_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_doc_source_credential(
                UpsertDocSourceCredentialRequest(
                    user_id="", provider="google_drive", client_id="c", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_no_cipher_fails_precondition(self, repo_mock: MagicMock) -> None:
        svc = StateServiceImpl(repo_mock, system_config_cipher=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await svc.upsert_doc_source_credential(
                UpsertDocSourceCredentialRequest(
                    user_id=_UID, provider="google_drive", client_id="c", client_secret="s",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION


@pytest.mark.asyncio
class TestGet:
    async def test_found_returns_decrypted_secret(
        self, servicer: StateServiceImpl, repo_mock: MagicMock, cipher: SystemConfigCipher,
    ) -> None:
        repo_mock.get_docsource_credential.return_value = _row(
            "cid", cipher.encrypt("s3cret"),
        )
        resp = await servicer.get_doc_source_credential(
            GetDocSourceCredentialRequest(user_id=_UID, provider="google_drive"),
        )
        assert resp.found is True
        assert resp.entry.client_id == "cid"
        assert resp.entry.has_secret is True
        assert resp.client_secret == "s3cret"

    async def test_not_found(self, servicer: StateServiceImpl) -> None:
        resp = await servicer.get_doc_source_credential(
            GetDocSourceCredentialRequest(user_id=_UID, provider="google_drive"),
        )
        assert resp.found is False
        assert resp.client_secret == ""

    async def test_row_present_no_cipher_fails_precondition(
        self, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_docsource_credential.return_value = _row("cid", b"x")
        svc = StateServiceImpl(repo_mock, system_config_cipher=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await svc.get_doc_source_credential(
                GetDocSourceCredentialRequest(user_id=_UID, provider="google_drive"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION


@pytest.mark.asyncio
class TestDelete:
    async def test_delete_passthrough(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_docsource_credential.return_value = True
        resp = await servicer.delete_doc_source_credential(
            DeleteDocSourceCredentialRequest(user_id=_UID, provider="google_drive"),
        )
        assert resp.deleted is True
        repo_mock.delete_docsource_credential.assert_awaited_once_with(_UID, "google_drive")
