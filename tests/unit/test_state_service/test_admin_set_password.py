"""Unit tests for the admin password-reset RPC (ADR-041).

``AdminSetPassword`` resets another user's password without the old-password
check — authorization is enforced at the gateway. state-service only validates
the new secret + the target's existence, then rehashes.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import AdminSetPasswordRequest
from state_service.models import User
from state_service.password import verify_password
from state_service.servicer import StateServiceImpl


def _user() -> User:
    return User(
        id="u1",
        email="u@example.com",
        name="u",
        password_hash="old-hash",
        role="user",
        is_active=True,
        settings={},
        last_login_at=datetime.now(UTC),
    )


def _repo(*, user: User | None = None) -> MagicMock:
    repo = MagicMock()
    repo.get_user = AsyncMock(return_value=user)
    repo.change_password = AsyncMock(return_value=True)
    return repo


@pytest.mark.asyncio
class TestAdminSetPassword:
    async def test_resets_without_old_password(self) -> None:
        repo = _repo(user=_user())
        servicer = StateServiceImpl(repo)
        resp = await servicer.admin_set_password(
            AdminSetPasswordRequest(user_id="u1", new_password="brand-new-secret"),
        )
        assert resp.success is True
        repo.change_password.assert_awaited_once()
        # The stored value is a fresh salted hash of the new password.
        stored = repo.change_password.await_args.args[1]
        assert verify_password("brand-new-secret", stored)

    async def test_short_password_rejected(self) -> None:
        repo = _repo(user=_user())
        servicer = StateServiceImpl(repo)
        resp = await servicer.admin_set_password(
            AdminSetPasswordRequest(user_id="u1", new_password="short"),
        )
        assert resp.success is False
        assert "at least" in resp.error_detail
        repo.change_password.assert_not_awaited()

    async def test_unknown_user(self) -> None:
        repo = _repo(user=None)
        servicer = StateServiceImpl(repo)
        resp = await servicer.admin_set_password(
            AdminSetPasswordRequest(user_id="ghost", new_password="brand-new-secret"),
        )
        assert resp.success is False
        assert resp.error_detail == "User not found"
        repo.change_password.assert_not_awaited()
