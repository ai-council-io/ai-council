"""Unit tests for OAuth state nonce servicer handlers (T1.5.e.ii, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ConsumeOAuthStateRequest,
    CreateOAuthStateRequest,
)
from state_service.models import OAuthState
from state_service.servicer import StateServiceImpl


def _row(
    *,
    state: str = "s-123",
    user_id: str = "u-1",
    provider: str = "gitlab",
    pkce_verifier: str | None = "v",
    consumed: bool = False,
) -> OAuthState:
    now = datetime.now(UTC)
    return OAuthState(
        state=state,
        user_id=user_id,
        provider=provider,
        pkce_verifier=pkce_verifier,
        created_at=now,
        consumed_at=now if consumed else None,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.create_oauth_state = AsyncMock(return_value=_row())
    repo.consume_oauth_state = AsyncMock(return_value=None)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestCreateOAuthState:
    async def test_forwards_all_fields_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.create_oauth_state.return_value = _row(
            state="s-abc", pkce_verifier="verifier-xy",
        )
        resp = await servicer.create_o_auth_state(
            CreateOAuthStateRequest(
                state="s-abc",
                user_id="u-1",
                provider="gitlab",
                pkce_verifier="verifier-xy",
            ),
        )
        kwargs = repo_mock.create_oauth_state.await_args.kwargs
        assert kwargs == {
            "state": "s-abc",
            "user_id": "u-1",
            "provider": "gitlab",
            "pkce_verifier": "verifier-xy",
        }
        assert resp.state_row.state == "s-abc"
        assert resp.state_row.pkce_verifier == "verifier-xy"

    async def test_empty_pkce_verifier_becomes_none_at_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """GitHub App flow omits PKCE — proto default "" → DB NULL."""
        repo_mock.create_oauth_state.return_value = _row(pkce_verifier=None)
        await servicer.create_o_auth_state(
            CreateOAuthStateRequest(
                state="s", user_id="u", provider="github", pkce_verifier="",
            ),
        )
        assert repo_mock.create_oauth_state.await_args.kwargs[
            "pkce_verifier"
        ] is None

    async def test_missing_state_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.create_o_auth_state(
                CreateOAuthStateRequest(
                    state="", user_id="u", provider="gitlab",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.create_oauth_state.assert_not_awaited()

    async def test_missing_user_id_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.create_o_auth_state(
                CreateOAuthStateRequest(
                    state="s", user_id="", provider="gitlab",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_provider_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.create_o_auth_state(
                CreateOAuthStateRequest(
                    state="s", user_id="u", provider="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestConsumeOAuthState:
    async def test_returns_found_true_on_fresh_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.consume_oauth_state.return_value = _row(
            state="s-1", user_id="u-1", provider="gitlab",
            pkce_verifier="v", consumed=True,
        )
        resp = await servicer.consume_o_auth_state(
            ConsumeOAuthStateRequest(state="s-1"),
        )
        assert resp.found is True
        assert resp.state_row.state == "s-1"
        assert resp.state_row.user_id == "u-1"
        assert resp.state_row.pkce_verifier == "v"

    async def test_returns_found_false_on_unknown_or_replay(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Unknown state OR already-consumed → both surface as found=false."""
        repo_mock.consume_oauth_state.return_value = None
        resp = await servicer.consume_o_auth_state(
            ConsumeOAuthStateRequest(state="s-never-seen"),
        )
        assert resp.found is False
        # Default/empty state_row — caller distinguishes via found flag.
        assert resp.state_row.state == ""

    async def test_null_pkce_verifier_serialises_as_empty(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.consume_oauth_state.return_value = _row(pkce_verifier=None)
        resp = await servicer.consume_o_auth_state(
            ConsumeOAuthStateRequest(state="s"),
        )
        assert resp.state_row.pkce_verifier == ""

    async def test_missing_state_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.consume_o_auth_state(
                ConsumeOAuthStateRequest(state=""),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.consume_oauth_state.assert_not_awaited()
