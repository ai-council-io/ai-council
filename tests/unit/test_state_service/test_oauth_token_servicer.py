"""Unit tests for user_oauth_token servicer handlers (T1.5.b, ADR-024)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    DeleteUserOAuthTokenRequest,
    GetUserOAuthTokenRequest,
    UpsertUserOAuthTokenRequest,
)
from state_service.models import UserOAuthToken
from state_service.servicer import StateServiceImpl


def _token(
    user_id: str = "u-1",
    provider: str = "gitlab",
    access: bytes = b"enc-access",
    refresh: bytes | None = b"enc-refresh",
    scopes: tuple[str, ...] = ("read_api",),
) -> UserOAuthToken:
    now = datetime.now(UTC)
    return UserOAuthToken(
        user_id=user_id,
        provider=provider,
        access_token_enc=access,
        refresh_token_enc=refresh,
        expires_at=now,
        scopes=list(scopes),
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.get_user_oauth_token = AsyncMock(return_value=None)
    repo.upsert_user_oauth_token = AsyncMock(return_value=_token())
    repo.delete_user_oauth_token = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestGetUserOAuthToken:
    async def test_returns_found_false_when_no_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_user_oauth_token.return_value = None
        resp = await servicer.get_user_o_auth_token(
            GetUserOAuthTokenRequest(user_id="u-1", provider="gitlab"),
        )
        assert resp.found is False
        # Token submessage is default/empty — caller distinguishes via found flag.
        assert resp.token.user_id == ""

    async def test_maps_row_to_proto_when_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_user_oauth_token.return_value = _token(
            user_id="u-1", provider="gitlab",
            access=b"A", refresh=b"R", scopes=("api",),
        )
        resp = await servicer.get_user_o_auth_token(
            GetUserOAuthTokenRequest(user_id="u-1", provider="gitlab"),
        )
        assert resp.found is True
        assert resp.token.user_id == "u-1"
        assert resp.token.provider == "gitlab"
        assert resp.token.access_token_enc == b"A"
        assert resp.token.refresh_token_enc == b"R"
        assert resp.token.scopes == ["api"]

    async def test_missing_refresh_token_serialises_as_empty_bytes(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """None at the DB layer → b"" on the wire (proto bytes default)."""
        repo_mock.get_user_oauth_token.return_value = _token(refresh=None)
        resp = await servicer.get_user_o_auth_token(
            GetUserOAuthTokenRequest(user_id="u-1", provider="gitlab"),
        )
        assert resp.token.refresh_token_enc == b""

    async def test_missing_user_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_user_o_auth_token(
                GetUserOAuthTokenRequest(user_id="", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.get_user_oauth_token.assert_not_awaited()

    async def test_missing_provider_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_user_o_auth_token(
                GetUserOAuthTokenRequest(user_id="u-1", provider=""),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestUpsertUserOAuthToken:
    async def test_forwards_all_fields_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.upsert_user_oauth_token.return_value = _token()
        await servicer.upsert_user_o_auth_token(
            UpsertUserOAuthTokenRequest(
                user_id="u-1",
                provider="github",
                access_token_enc=b"new-access",
                refresh_token_enc=b"new-refresh",
                expires_at=Timestamp(seconds=1_760_000_000),
                scopes=["contents:rw", "pull_requests:w"],
            ),
        )
        kwargs = repo_mock.upsert_user_oauth_token.await_args.kwargs
        assert kwargs["user_id"] == "u-1"
        assert kwargs["provider"] == "github"
        token = kwargs["token"]
        assert token.access_token_enc == b"new-access"
        assert token.refresh_token_enc == b"new-refresh"
        assert list(token.scopes) == ["contents:rw", "pull_requests:w"]
        assert token.expires_at.timestamp() == 1_760_000_000
        # No account named: the stored one is kept (``None`` at the seam, not "").
        assert token.account_username is None

    async def test_a_named_account_reaches_the_repository(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.upsert_user_o_auth_token(
            UpsertUserOAuthTokenRequest(
                user_id="u-1", provider="gitlab", access_token_enc=b"A",
                forge_binding="a" * 64, expected_forge_revision="11111111-1111-1111-1111-111111111111",
                account_username="jdoe",
            ),
        )
        assert repo_mock.upsert_user_oauth_token.await_args.kwargs["token"].account_username == "jdoe"

    async def test_empty_refresh_bytes_become_none_at_repo_seam(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Protobuf bytes default b"" → repository sees None (no refresh token)."""
        repo_mock.upsert_user_oauth_token.return_value = _token()
        await servicer.upsert_user_o_auth_token(
            UpsertUserOAuthTokenRequest(
                user_id="u-1",
                provider="github",
                access_token_enc=b"A",
                refresh_token_enc=b"",  # GitHub-App flow, no refresh
            ),
        )
        assert repo_mock.upsert_user_oauth_token.await_args.kwargs["token"].refresh_token_enc is None

    async def test_missing_access_token_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.upsert_user_o_auth_token(
                UpsertUserOAuthTokenRequest(
                    user_id="u-1", provider="gitlab",
                    access_token_enc=b"",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.upsert_user_oauth_token.assert_not_awaited()

    async def test_zero_expires_at_sent_as_none(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Unset Timestamp → None at repo layer (tokens without advertised expiry)."""
        repo_mock.upsert_user_oauth_token.return_value = _token()
        await servicer.upsert_user_o_auth_token(
            UpsertUserOAuthTokenRequest(
                user_id="u-1", provider="gitlab", access_token_enc=b"A",
                forge_binding="a" * 64, expected_forge_revision="11111111-1111-1111-1111-111111111111",
            ),
        )
        assert repo_mock.upsert_user_oauth_token.await_args.kwargs["token"].expires_at is None


@pytest.mark.asyncio
class TestDeleteUserOAuthToken:
    async def test_returns_repo_bool_verbatim(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_user_oauth_token.return_value = True
        resp = await servicer.delete_user_o_auth_token(
            DeleteUserOAuthTokenRequest(user_id="u-1", provider="gitlab"),
        )
        assert resp.deleted is True

    async def test_returns_false_when_no_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_user_oauth_token.return_value = False
        resp = await servicer.delete_user_o_auth_token(
            DeleteUserOAuthTokenRequest(user_id="u-1", provider="gitlab"),
        )
        assert resp.deleted is False

    async def test_missing_user_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.delete_user_o_auth_token(
                DeleteUserOAuthTokenRequest(user_id="", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
