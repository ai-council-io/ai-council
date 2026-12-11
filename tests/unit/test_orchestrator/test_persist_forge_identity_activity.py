"""Tests for ``orchestrator_service.activities.persist_forge_identity`` (Tier 1)."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.state.v1 import (
    UpdateProjectForgeIdentityResponse,
)
from orchestrator_service.activities.persist_forge_identity import (
    PersistForgeIdentityResult,
    persist_forge_identity,
)

_CREATE_STUB = (
    "orchestrator_service.activities.persist_forge_identity.create_stub"
)


def _stub_returning(resp: Any) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.update_project_forge_identity = AsyncMock(return_value=resp)
    return stub, MagicMock()


def _stub_raising(status: grpclib.const.Status) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.update_project_forge_identity = AsyncMock(
        side_effect=grpclib.GRPCError(status, "boom"),
    )
    return stub, MagicMock()


@pytest.mark.asyncio
class TestPersistForgeIdentity:
    async def test_happy_path_promotes_and_sends_full_identity(self) -> None:
        stub, channel = _stub_returning(UpdateProjectForgeIdentityResponse())
        with patch(_CREATE_STUB, return_value=(stub, channel)):
            out = await persist_forge_identity(
                "proj-1", "gitlab", "https://gl.example/x/y.git", "42",
            )
        assert out == PersistForgeIdentityResult(persisted=True)
        channel.close.assert_called_once()
        req = stub.update_project_forge_identity.await_args.args[0]
        assert req.project_id == "proj-1"
        assert req.provider == "gitlab"
        assert req.canonical_url == "https://gl.example/x/y.git"
        assert req.provider_project_id == "42"  # repo id maps onto this field

    @pytest.mark.parametrize(
        "status",
        [
            grpclib.const.Status.ALREADY_EXISTS,  # another project owns the URL
            grpclib.const.Status.NOT_FOUND,       # project deleted mid-flight
        ],
    )
    async def test_benign_grpc_errors_are_swallowed(
        self, status: grpclib.const.Status,
    ) -> None:
        stub, channel = _stub_raising(status)
        with patch(_CREATE_STUB, return_value=(stub, channel)):
            out = await persist_forge_identity(
                "proj-1", "gitlab", "https://gl.example/x/y.git", "42",
            )
        assert out == PersistForgeIdentityResult(persisted=False)
        channel.close.assert_called_once()  # channel still closed on the swallow

    async def test_other_grpc_error_propagates(self) -> None:
        stub, channel = _stub_raising(grpclib.const.Status.INTERNAL)
        with patch(_CREATE_STUB, return_value=(stub, channel)), pytest.raises(grpclib.GRPCError):
            await persist_forge_identity(
                "proj-1", "gitlab", "https://gl.example/x/y.git", "42",
            )
        channel.close.assert_called_once()

    @pytest.mark.parametrize(
        ("project_id", "provider", "canonical_url", "repo_id", "match"),
        [
            ("", "gitlab", "u", "42", "project_id"),
            ("p", "", "u", "42", "provider"),
            ("p", "gitlab", "", "42", "canonical_url"),
            ("p", "gitlab", "u", "", "provider_repo_id"),
        ],
    )
    async def test_empty_required_field_raises(
        self, project_id: str, provider: str, canonical_url: str,
        repo_id: str, match: str,
    ) -> None:
        with pytest.raises(ValueError, match=match):
            await persist_forge_identity(
                project_id, provider, canonical_url, repo_id,
            )
