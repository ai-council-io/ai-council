"""Unit tests for the BatchGetUsers servicer handler (P0.3.c)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import BatchGetUsersRequest
from state_service.models import User
from state_service.servicer import StateServiceImpl


def _user(user_id: str, email: str) -> User:
    return User(
        id=user_id,
        email=email,
        name=email.split("@", 1)[0],
        password_hash="x",
        role="user",
        is_active=True,
        settings={},
        last_login_at=datetime.now(UTC),
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.batch_get_users = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestBatchGetUsers:
    async def test_empty_input_skips_repo_and_returns_empty(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.batch_get_users(BatchGetUsersRequest(ids=[]))
        assert resp.users == []
        repo_mock.batch_get_users.assert_not_awaited()

    async def test_forwards_ids_and_maps_to_proto(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.batch_get_users.return_value = [
            _user("u1", "a@example.com"),
            _user("u2", "b@example.com"),
        ]
        resp = await servicer.batch_get_users(
            BatchGetUsersRequest(ids=["u1", "u2"]),
        )
        assert {u.id: u.email for u in resp.users} == {
            "u1": "a@example.com",
            "u2": "b@example.com",
        }
        repo_mock.batch_get_users.assert_awaited_once_with(["u1", "u2"])

    async def test_drops_missing_ids(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Repo only returns found users — missing IDs are silently dropped.
        repo_mock.batch_get_users.return_value = [_user("u1", "a@example.com")]
        resp = await servicer.batch_get_users(
            BatchGetUsersRequest(ids=["u1", "u-missing"]),
        )
        assert [u.id for u in resp.users] == ["u1"]

    async def test_deduplicates_input_before_db_call(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.batch_get_users.return_value = [_user("u1", "a@example.com")]
        await servicer.batch_get_users(
            BatchGetUsersRequest(ids=["u1", "u1", "u1"]),
        )
        forwarded = repo_mock.batch_get_users.call_args[0][0]
        assert forwarded == ["u1"]
