"""Deployment secrets: two reads, and only one of them carries values.

A project's deployment secrets are the files and variables a new teammate is
handed out of band — a gitignored ``.env``, a licence key. The settings UI must
be able to LIST them (so a human can manage them) and must never receive their
VALUES; the stand-provisioning path needs the opposite.

That is why there are two RPCs rather than one with an ``include_values`` flag:
a flag can be passed wrongly by a user-facing route, and the failure mode is a
licence key rendered in a browser. Two calls make the mistake unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeleteProjectDeploymentSecretRequest,
    GetProjectDeploymentBundleRequest,
    ListProjectDeploymentSecretsRequest,
    UpsertProjectDeploymentSecretRequest,
)
from state_service.crypto import SystemConfigCipher
from state_service.servicer import StateServiceImpl

PROJECT = "11111111-1111-4111-8111-111111111111"
_NOW = datetime(2026, 7, 29, tzinfo=UTC)


@dataclass
class _Row:
    project_id: str = PROJECT
    kind: str = "file"
    name: str = ".env"
    target_path: str = "infrastructure/.env"
    description: str = "Council licence + DB creds"
    value_enc: bytes = b"ENC"
    created_at: datetime = _NOW
    updated_at: datetime = _NOW


class _Cipher:
    """Stand-in for SystemConfigCipher — reversible and obvious in assertions."""

    def encrypt(self, plaintext: str) -> bytes:
        return b"enc:" + plaintext.encode()

    def decrypt(self, blob: bytes) -> str:
        return blob.removeprefix(b"enc:").decode()


@pytest.fixture
def repo() -> MagicMock:
    r = MagicMock()
    r.list_project_deployment_secrets = AsyncMock(return_value=[
        _Row(kind="file", name=".env", value_enc=b"enc:SECRET_FILE_BODY"),
        _Row(
            kind="variable", name="LICENSE_KEY", target_path="",
            description="Council licence", value_enc=b"enc:LIC-123",
        ),
    ])
    r.upsert_project_deployment_secret = AsyncMock(return_value=_Row())
    r.delete_project_deployment_secret = AsyncMock(return_value=True)
    r.get_project = AsyncMock(return_value=MagicMock(
        settings={"deployment_manifest": "run: docker compose up"},
    ))
    return r


@pytest.fixture
def servicer(repo: MagicMock) -> StateServiceImpl:
    # The servicer only calls encrypt/decrypt; a real Fernet key would make
    # the assertions unreadable without testing anything extra.
    return StateServiceImpl(
        repo, system_config_cipher=cast("SystemConfigCipher", _Cipher()),
    )


@pytest.mark.asyncio
class TestListNeverCarriesValues:
    async def test_metadata_is_returned(self, servicer: StateServiceImpl) -> None:
        resp = await servicer.list_project_deployment_secrets(
            ListProjectDeploymentSecretsRequest(project_id=PROJECT),
        )
        assert [s.name for s in resp.secrets] == [".env", "LICENSE_KEY"]
        assert resp.secrets[0].target_path == "infrastructure/.env"
        assert resp.secrets[0].description == "Council licence + DB creds"

    async def test_values_are_absent(self, servicer: StateServiceImpl) -> None:
        """The whole reason this RPC is separate."""
        resp = await servicer.list_project_deployment_secrets(
            ListProjectDeploymentSecretsRequest(project_id=PROJECT),
        )
        assert all(s.value == "" for s in resp.secrets)

    async def test_project_id_is_required(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError):
            await servicer.list_project_deployment_secrets(
                ListProjectDeploymentSecretsRequest(project_id=""),
            )


@pytest.mark.asyncio
class TestBundleCarriesValuesAndManifest:
    async def test_values_are_decrypted(self, servicer: StateServiceImpl) -> None:
        resp = await servicer.get_project_deployment_bundle(
            GetProjectDeploymentBundleRequest(project_id=PROJECT),
        )
        by_name = {s.name: s.value for s in resp.secrets}
        assert by_name[".env"] == "SECRET_FILE_BODY"
        assert by_name["LICENSE_KEY"] == "LIC-123"

    async def test_manifest_travels_with_the_bundle(
        self, servicer: StateServiceImpl,
    ) -> None:
        """One call provisions a stand: prose + payload together."""
        resp = await servicer.get_project_deployment_bundle(
            GetProjectDeploymentBundleRequest(project_id=PROJECT),
        )
        assert resp.manifest == "run: docker compose up"

    async def test_a_project_with_no_manifest_still_yields_secrets(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        """Secrets are placed unconditionally — an empty manifest is not a gate.

        Gating on the manifest would mean a licence key someone deliberately
        saved silently never arrives, with nothing on screen explaining why.
        """
        repo.get_project = AsyncMock(return_value=MagicMock(settings={}))
        resp = await servicer.get_project_deployment_bundle(
            GetProjectDeploymentBundleRequest(project_id=PROJECT),
        )
        assert resp.manifest == ""
        assert len(resp.secrets) == 2


@pytest.mark.asyncio
class TestUpsert:
    async def test_value_is_encrypted_before_storage(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        await servicer.upsert_project_deployment_secret(
            UpsertProjectDeploymentSecretRequest(
                project_id=PROJECT, kind="variable", name="LICENSE_KEY",
                value="LIC-123", description="Council licence",
            ),
        )
        kwargs = repo.upsert_project_deployment_secret.await_args.kwargs
        assert kwargs["value_enc"] == b"enc:LIC-123"
        # Plaintext never reaches the repository layer.
        assert "LIC-123" not in str(kwargs.get("description", ""))

    async def test_metadata_only_update_leaves_the_ciphertext_alone(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        """How an agent records a path it proved — without ever holding the value."""
        await servicer.upsert_project_deployment_secret(
            UpsertProjectDeploymentSecretRequest(
                project_id=PROJECT, kind="file", name=".env",
                target_path="infrastructure/.env", value_unchanged=True,
            ),
        )
        kwargs = repo.upsert_project_deployment_secret.await_args.kwargs
        assert kwargs["value_enc"] is None
        assert kwargs["target_path"] == "infrastructure/.env"

    async def test_metadata_only_update_of_a_missing_row_reports_not_found(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        repo.upsert_project_deployment_secret = AsyncMock(return_value=None)
        resp = await servicer.upsert_project_deployment_secret(
            UpsertProjectDeploymentSecretRequest(
                project_id=PROJECT, kind="file", name="ghost",
                target_path="x", value_unchanged=True,
            ),
        )
        assert resp.found is False

    async def test_an_unknown_kind_is_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError):
            await servicer.upsert_project_deployment_secret(
                UpsertProjectDeploymentSecretRequest(
                    project_id=PROJECT, kind="folder", name="x", value="y",
                ),
            )

    async def test_a_new_secret_needs_a_value(
        self, servicer: StateServiceImpl,
    ) -> None:
        """``value_unchanged`` on a create would store an empty secret that looks
        real — refuse instead."""
        with pytest.raises(grpclib.GRPCError):
            await servicer.upsert_project_deployment_secret(
                UpsertProjectDeploymentSecretRequest(
                    project_id=PROJECT, kind="variable", name="X",
                ),
            )


@pytest.mark.asyncio
class TestDelete:
    async def test_reports_whether_a_row_went(
        self, servicer: StateServiceImpl, repo: MagicMock,
    ) -> None:
        resp = await servicer.delete_project_deployment_secret(
            DeleteProjectDeploymentSecretRequest(
                project_id=PROJECT, kind="file", name=".env",
            ),
        )
        assert resp.deleted is True
        repo.delete_project_deployment_secret = AsyncMock(return_value=False)
        resp2 = await servicer.delete_project_deployment_secret(
            DeleteProjectDeploymentSecretRequest(
                project_id=PROJECT, kind="file", name="ghost",
            ),
        )
        assert resp2.deleted is False
