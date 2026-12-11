"""Boot-time migration of global GitLab creds → per-user forge_credential (M2).

The one-time move runs in ``state_service.main._migrate_global_gitlab_creds``
because it needs the cipher (to decrypt the stored ``client_id``). It must be
idempotent and safe to run on every boot.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from cryptography.fernet import Fernet
from state_service.crypto import SystemConfigCipher
from state_service.main import _migrate_global_gitlab_creds

_ADMIN = "41a10e93-d6d8-45eb-98a8-2d635d2f7bde"


@pytest.fixture
def cipher() -> SystemConfigCipher:
    return SystemConfigCipher([Fernet.generate_key().decode()])


def _sysconfig_row(value_enc: bytes, updated_by: str | None) -> MagicMock:
    row = MagicMock()
    row.value_enc = value_enc
    row.updated_by = updated_by
    return row


def _repo_with_global_creds(cipher: SystemConfigCipher, updated_by: str | None) -> MagicMock:
    repo = MagicMock()
    rows = {
        "forge.gitlab.client_id": _sysconfig_row(cipher.encrypt("cid-123"), updated_by),
        "forge.gitlab.client_secret": _sysconfig_row(cipher.encrypt("secret"), updated_by),
    }
    repo.get_system_config = AsyncMock(side_effect=lambda k: rows.get(k))
    repo.get_forge_credential = AsyncMock(return_value=None)
    # Owner user still exists by default — the FK guard added in L2 only skips
    # migration when the referenced user is gone.
    repo.get_user = AsyncMock(return_value=MagicMock())
    repo.upsert_forge_credential = AsyncMock()
    repo.delete_system_config = AsyncMock(return_value=True)
    return repo


@pytest.mark.asyncio
class TestMigrateGlobalGitlabCreds:
    async def test_moves_creds_to_owner_and_removes_globals(
        self, cipher: SystemConfigCipher,
    ) -> None:
        repo = _repo_with_global_creds(cipher, _ADMIN)
        await _migrate_global_gitlab_creds(repo, cipher)

        # Upserted onto the admin's per-user row: decrypted client_id + secret
        # ciphertext copied verbatim.
        kwargs = repo.upsert_forge_credential.call_args.kwargs
        assert kwargs["user_id"] == _ADMIN
        assert kwargs["provider"] == "gitlab"
        assert kwargs["client_id"] == "cid-123"
        assert cipher.decrypt(kwargs["client_secret_enc"]) == "secret"
        # Both global rows removed; base_url untouched (never queried for delete).
        deleted = {c.args[0] for c in repo.delete_system_config.call_args_list}
        assert deleted == {"forge.gitlab.client_id", "forge.gitlab.client_secret"}

    async def test_idempotent_when_already_migrated(
        self, cipher: SystemConfigCipher,
    ) -> None:
        repo = _repo_with_global_creds(cipher, _ADMIN)
        repo.get_forge_credential = AsyncMock(return_value=MagicMock())  # already there
        await _migrate_global_gitlab_creds(repo, cipher)
        repo.upsert_forge_credential.assert_not_called()
        # Still cleans up stray global rows.
        assert repo.delete_system_config.await_count == 2

    async def test_missing_owner_user_is_noop(
        self, cipher: SystemConfigCipher,
    ) -> None:
        # updated_by points at a user that no longer exists: the FK on
        # forge_credential.user_id would make upsert raise IntegrityError every
        # boot. Guard must skip the upsert AND leave the global rows in place
        # (nothing safe to delete), with no exception.
        repo = _repo_with_global_creds(cipher, _ADMIN)
        repo.get_user = AsyncMock(return_value=None)
        await _migrate_global_gitlab_creds(repo, cipher)
        repo.upsert_forge_credential.assert_not_called()
        repo.delete_system_config.assert_not_called()

    async def test_null_updated_by_is_noop(self, cipher: SystemConfigCipher) -> None:
        repo = _repo_with_global_creds(cipher, None)
        await _migrate_global_gitlab_creds(repo, cipher)
        repo.upsert_forge_credential.assert_not_called()
        repo.delete_system_config.assert_not_called()

    async def test_no_global_rows_is_noop(self, cipher: SystemConfigCipher) -> None:
        repo = MagicMock()
        repo.get_system_config = AsyncMock(return_value=None)
        repo.upsert_forge_credential = AsyncMock()
        repo.delete_system_config = AsyncMock()
        await _migrate_global_gitlab_creds(repo, cipher)
        repo.upsert_forge_credential.assert_not_called()
        repo.delete_system_config.assert_not_called()

    async def test_no_cipher_is_noop(self) -> None:
        repo = MagicMock()
        repo.get_system_config = AsyncMock()
        await _migrate_global_gitlab_creds(repo, None)
        repo.get_system_config.assert_not_called()
