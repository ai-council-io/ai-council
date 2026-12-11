"""Unit tests for system_config servicer + key-allowlist guard (T1.11.a)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeleteSystemConfigRequest,
    GetSystemConfigRequest,
    ListSystemConfigKeysRequest,
    SetSystemConfigRequest,
)
from cryptography.fernet import Fernet
from state_service.crypto import SystemConfigCipher
from state_service.servicer import StateServiceImpl
from state_service.system_config_rpcs import NON_SECRET_SYSTEM_CONFIG_KEYS, SUPPORTED_SYSTEM_CONFIG_KEYS


@pytest.fixture
def cipher() -> SystemConfigCipher:
    return SystemConfigCipher([Fernet.generate_key().decode()])


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.get_system_config = AsyncMock(return_value=None)
    repo.set_system_config = AsyncMock()
    repo.delete_system_config = AsyncMock(return_value=False)
    repo.list_system_config_metadata = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def servicer(
    repo_mock: MagicMock,
    cipher: SystemConfigCipher,
) -> StateServiceImpl:
    return StateServiceImpl(repo_mock, system_config_cipher=cipher)


class TestSupportedKeysAllowlist:
    """The allowlist is the public contract — guard against drift."""

    def test_allowlist_matches_design_doc(self) -> None:
        expected = frozenset({
            "forge.github.app_id",
            "forge.github.app_private_key_pem",
            # External analysis-source connections (ADR-040 phase 4).
            "analysis_source.sonarqube",
        })
        assert expected == SUPPORTED_SYSTEM_CONFIG_KEYS

    @pytest.mark.parametrize(
        "key",
        [
            "forge.gitlab.client_id",
            "forge.gitlab.client_secret",
            "forge.gitlab.base_url",
        ],
    )
    def test_gitlab_config_is_not_deployment_config(self, key: str) -> None:
        """Nothing about GitLab is deployment-wide any more.

        Migration 038 moved the client_id/secret pair onto ``forge_credential``
        and 044 moved the instance ``base_url`` onto the same row, because an
        application is issued BY an instance and the two are one unit.
        ``ForgeCredentialResolver`` reads all three through
        ``GetForgeCredential``, so accepting a write here would store a value
        no reader ever consults — exactly what the removed admin page offered
        to do. Worse for ``base_url``: a deployment-wide value let one admin
        silently invalidate every user's application.
        """
        assert key not in SUPPORTED_SYSTEM_CONFIG_KEYS

    @pytest.mark.asyncio
    async def test_the_github_app_slug_is_not_config(
        self, servicer: StateServiceImpl,
    ) -> None:
        """GitHub names the App's slug itself (`GET /app`), so nobody stores one.

        Measured 2026-09-28: the settings page asked for an "app slug", a word GitHub's App
        page does not show; the admin pasted the App's client secret into it, and the key
        is non-secret — its value was displayed on the page in clear. A key nothing reads
        is refused like any other unknown key, and migration 069 removes the stored rows.
        """
        assert "forge.github.app_slug" not in SUPPORTED_SYSTEM_CONFIG_KEYS
        assert "forge.github.app_slug" not in NON_SECRET_SYSTEM_CONFIG_KEYS
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_system_config(SetSystemConfigRequest(
                key="forge.github.app_slug", value="ai-council", actor_id="admin-id",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestGetSystemConfig:
    async def test_unknown_key_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_system_config(
                GetSystemConfigRequest(key="random.unsupported"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_key_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_system_config(GetSystemConfigRequest(key=""))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_returns_not_found_when_no_row(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_system_config.return_value = None
        resp = await servicer.get_system_config(
            GetSystemConfigRequest(key="forge.github.app_id"),
        )
        assert resp.found is False
        assert resp.value == ""

    async def test_returns_decrypted_plaintext(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        cipher: SystemConfigCipher,
    ) -> None:
        ciphertext = cipher.encrypt("super-secret-id")
        row = MagicMock()
        row.key = "forge.github.app_id"
        row.value_enc = ciphertext
        row.updated_at = datetime(2026, 4, 25, 10, 0, tzinfo=UTC)
        row.updated_by = "actor-uuid"
        repo_mock.get_system_config.return_value = row

        resp = await servicer.get_system_config(
            GetSystemConfigRequest(key="forge.github.app_id"),
        )

        assert resp.found is True
        assert resp.value == "super-secret-id"
        assert resp.entry.key == "forge.github.app_id"
        assert resp.entry.updated_by == "actor-uuid"
        assert resp.entry.updated_at.seconds == int(
            datetime(2026, 4, 25, 10, 0, tzinfo=UTC).timestamp(),
        )

    async def test_failed_decrypt_returns_failed_precondition(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        # Ciphertext encrypted with a different key — current cipher cannot
        # read it. Surface the deployment misconfig rather than 500ing.
        other_cipher = SystemConfigCipher([Fernet.generate_key().decode()])
        bad_ct = other_cipher.encrypt("secret")
        row = MagicMock()
        row.value_enc = bad_ct
        row.updated_at = datetime(2026, 4, 25, tzinfo=UTC)
        row.updated_by = ""
        row.key = "forge.github.app_id"
        repo_mock.get_system_config.return_value = row

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_system_config(
                GetSystemConfigRequest(key="forge.github.app_id"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_no_cipher_configured_returns_failed_precondition_when_row_present(
        self,
        repo_mock: MagicMock,
    ) -> None:
        servicer_no_cipher = StateServiceImpl(repo_mock, system_config_cipher=None)
        row = MagicMock()
        row.value_enc = b"x"
        repo_mock.get_system_config.return_value = row

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer_no_cipher.get_system_config(
                GetSystemConfigRequest(key="forge.github.app_id"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_no_cipher_configured_with_no_row_returns_not_found(
        self,
        repo_mock: MagicMock,
    ) -> None:
        """Caller probing 'is GitLab configured?' must see clean not-found
        even if encryption keys haven't been configured yet — that's the
        normal startup state, not an error."""
        servicer_no_cipher = StateServiceImpl(repo_mock, system_config_cipher=None)
        repo_mock.get_system_config.return_value = None
        resp = await servicer_no_cipher.get_system_config(
            GetSystemConfigRequest(key="forge.github.app_id"),
        )
        assert resp.found is False


@pytest.mark.asyncio
class TestSetSystemConfig:
    async def test_unknown_key_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_system_config(SetSystemConfigRequest(
                key="bogus.key",
                value="x",
                actor_id="admin-id",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_value_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_system_config(SetSystemConfigRequest(
                key="forge.github.app_id",
                value="",
                actor_id="admin-id",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_oversized_value_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_system_config(SetSystemConfigRequest(
                key="forge.github.app_private_key_pem",
                value="x" * (16 * 1024 + 1),
                actor_id="admin-id",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_no_cipher_configured_rejected(
        self,
        repo_mock: MagicMock,
    ) -> None:
        servicer_no_cipher = StateServiceImpl(repo_mock, system_config_cipher=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer_no_cipher.set_system_config(SetSystemConfigRequest(
                key="forge.github.app_id",
                value="x",
                actor_id="admin-id",
            ))
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_happy_path_encrypts_and_writes(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        cipher: SystemConfigCipher,
    ) -> None:
        # Stub return: returned row has expected metadata.
        returned = MagicMock()
        returned.key = "forge.github.app_id"
        returned.updated_at = datetime(2026, 4, 25, tzinfo=UTC)
        returned.updated_by = "admin-id"
        repo_mock.set_system_config.return_value = returned

        resp = await servicer.set_system_config(SetSystemConfigRequest(
            key="forge.github.app_id",
            value="hello",
            actor_id="admin-id",
        ))

        # Repo called with ciphertext (not plaintext).
        kwargs = repo_mock.set_system_config.call_args.kwargs
        assert kwargs["key"] == "forge.github.app_id"
        assert kwargs["actor_id"] == "admin-id"
        ct = kwargs["value_enc"]
        assert isinstance(ct, bytes)
        assert ct != b"hello"
        # Cipher consistency: round-trip succeeds.
        assert cipher.decrypt(ct) == "hello"

        assert resp.entry.key == "forge.github.app_id"
        assert resp.entry.updated_by == "admin-id"

    async def test_empty_actor_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        """SetSystemConfig requires a non-empty actor_id — admin endpoints
        always pass user_id; an empty actor signals a bypass attempt."""
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_system_config(SetSystemConfigRequest(
                key="forge.github.app_id",
                value="x",
                actor_id="",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestDeleteSystemConfig:
    async def test_unknown_key_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.delete_system_config(DeleteSystemConfigRequest(
                key="not.an.allowed.key",
                actor_id="admin-id",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_returns_deleted_false_when_absent(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_system_config.return_value = False
        resp = await servicer.delete_system_config(DeleteSystemConfigRequest(
            key="forge.github.app_id",
            actor_id="admin-id",
        ))
        assert resp.deleted is False

    async def test_returns_deleted_true(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_system_config.return_value = True
        resp = await servicer.delete_system_config(DeleteSystemConfigRequest(
            key="forge.github.app_id",
            actor_id="admin-id",
        ))
        assert resp.deleted is True

    async def test_empty_actor_rejected(
        self,
        servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.delete_system_config(DeleteSystemConfigRequest(
                key="forge.github.app_id",
                actor_id="",
            ))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestListSystemConfigKeys:
    async def test_empty_returns_empty(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_system_config_metadata.return_value = []
        resp = await servicer.list_system_config_keys(ListSystemConfigKeysRequest())
        assert list(resp.entries) == []

    def _row(self, key: str, cipher: SystemConfigCipher, plaintext: str) -> MagicMock:
        r = MagicMock(spec=["key", "updated_at", "updated_by", "value_enc"])
        r.key = key
        r.updated_at = datetime(2026, 4, 25, tzinfo=UTC)
        r.updated_by = "admin-id"
        r.value_enc = cipher.encrypt(plaintext)
        return r

    async def test_non_secret_values_are_returned(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        cipher: SystemConfigCipher,
    ) -> None:
        """Addresses and public identifiers come back with their plaintext.

        Without this the admin UI can only render an empty box beside a
        "configured" badge, which reads as "unset" and leaves no way to check
        what the deployment actually points at.
        """
        repo_mock.list_system_config_metadata.return_value = [
            self._row("forge.github.app_id", cipher, "https://gl.example.com"),
            self._row("forge.github.app_id", cipher, "123456"),
        ]

        resp = await servicer.list_system_config_keys(ListSystemConfigKeysRequest())

        assert [(e.key, e.value) for e in resp.entries] == [
            ("forge.github.app_id", "https://gl.example.com"),
            ("forge.github.app_id", "123456"),
        ]
        assert all(e.updated_by == "admin-id" for e in resp.entries)

    async def test_secret_values_are_never_returned(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        cipher: SystemConfigCipher,
    ) -> None:
        """The classification is opt-in, so anything not listed stays hidden.

        ``analysis_source.sonarqube`` holds a token and is deliberately absent
        from NON_SECRET_SYSTEM_CONFIG_KEYS; a key that is supported but
        unclassified must behave the same way — fail closed.
        """
        repo_mock.list_system_config_metadata.return_value = [
            self._row("forge.github.app_private_key_pem", cipher, "-----BEGIN..."),
            self._row("analysis_source.sonarqube", cipher, '{"token":"squ_abc"}'),
        ]

        resp = await servicer.list_system_config_keys(ListSystemConfigKeysRequest())

        assert all(e.value == "" for e in resp.entries)
        assert all(e.updated_by == "admin-id" for e in resp.entries)

    async def test_every_non_secret_key_is_also_supported(self) -> None:
        """A key can only be declassified if it exists — guards a typo that
        would silently never match a stored row."""
        assert NON_SECRET_SYSTEM_CONFIG_KEYS <= SUPPORTED_SYSTEM_CONFIG_KEYS

    async def test_undecryptable_non_secret_lists_without_a_value(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
    ) -> None:
        """One unreadable row must not blank the whole admin page.

        After an encryption-key rotation a row can be undecryptable; listing
        which keys exist still has to work, so the row reports as configured
        with no value — the same shape a secret has.
        """
        other = SystemConfigCipher([Fernet.generate_key().decode()])
        repo_mock.list_system_config_metadata.return_value = [
            self._row("forge.github.app_id", other, "https://gl.example.com"),
        ]

        resp = await servicer.list_system_config_keys(ListSystemConfigKeysRequest())

        assert [e.key for e in resp.entries] == ["forge.github.app_id"]
        assert resp.entries[0].value == ""
