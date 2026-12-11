"""Tests for ``orchestrator_service.activities.forge_credentials`` (T2.5.d)."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgePushCredential,
    GetPushCredentialResponse,
)
from grpclib.exceptions import StreamTerminatedError
from orchestrator_service.activities.forge_credentials import (
    ForgeCredentialResult,
    get_forge_push_credential,
)


def _stub_returning(resp: GetPushCredentialResponse) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.get_push_credential = AsyncMock(return_value=resp)
    channel = MagicMock()
    return stub, channel


def _stub_raising(exc: Exception) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.get_push_credential = AsyncMock(side_effect=exc)
    channel = MagicMock()
    return stub, channel


@pytest.mark.asyncio
class TestGetForgePushCredential:
    async def test_happy_path_returns_username_and_token(self) -> None:
        resp = GetPushCredentialResponse(
            credential=ForgePushCredential(
                username="oauth2",
                token="glpat-xxx",
                expires_at=Timestamp(seconds=1700000000),
            ),
        )
        stub, channel = _stub_returning(resp)
        with patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(stub, channel),
        ):
            out = await get_forge_push_credential("user-1", "gitlab", "acme/foo")
        assert out == ForgeCredentialResult(username="oauth2", token="glpat-xxx")
        channel.close.assert_called_once()

    async def test_grpc_error_returns_error_field(self) -> None:
        stub, channel = _stub_raising(
            grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "user not connected",
            ),
        )
        with patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(stub, channel),
        ):
            out = await get_forge_push_credential("user-1", "gitlab", "acme/foo")
        assert out.username == ""
        assert out.token == ""
        assert "FAILED_PRECONDITION" in out.error
        channel.close.assert_called_once()

    @pytest.mark.parametrize(
        "exc",
        [
            ConnectionRefusedError(111, "Connection refused"),
            OSError(-3, "Temporary failure in name resolution"),
            StreamTerminatedError("stream cut"),
        ],
    )
    async def test_unreachable_forge_returns_error_not_raises(
        self, exc: Exception,
    ) -> None:
        """The module contract is "never raises" — transport counts too.

        A raised transport error escaped as a bare "Temporary failure in name
        resolution" onto the analysis page, which reads as if the USER's forge
        were down rather than ours (2026-07-24).
        """
        stub, channel = _stub_raising(exc)
        with patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(stub, channel),
        ):
            out = await get_forge_push_credential("user-1", "gitlab", "acme/foo")
        assert out.username == ""
        assert "unreachable" in out.error
        # The error must say WHOSE endpoint failed, or the reader guesses.
        assert "forge GetPushCredential" in out.error
        channel.close.assert_called_once()

    async def test_empty_user_id_short_circuits(self) -> None:
        # No RPC fired — legacy rows without owner_id can't mint creds.
        out = await get_forge_push_credential("", "gitlab", "acme/foo")
        assert out.username == ""
        assert out.token == ""
        assert "missing identity" in out.error

    async def test_empty_provider_short_circuits(self) -> None:
        out = await get_forge_push_credential("user-1", "", "acme/foo")
        assert "missing identity" in out.error

    async def test_empty_provider_repo_id_short_circuits(self) -> None:
        out = await get_forge_push_credential("user-1", "gitlab", "")
        assert "missing identity" in out.error

    async def test_empty_credential_returns_error(self) -> None:
        # forge-service shouldn't return blank credentials, but defend.
        resp = GetPushCredentialResponse(
            credential=ForgePushCredential(
                username="", token="",
                expires_at=Timestamp(seconds=0),
            ),
        )
        stub, channel = _stub_returning(resp)
        with patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(stub, channel),
        ):
            out = await get_forge_push_credential("user-1", "gitlab", "acme/foo")
        assert "empty credential" in out.error
