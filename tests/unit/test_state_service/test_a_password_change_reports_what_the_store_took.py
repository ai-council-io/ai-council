"""A password change says it was made only when the store took the new hash.

A hash takes a noticeable fraction of a second, so the row can change between the read the old
password was checked against and the write. The caller's own change is written only over the hash
it was checked against; an administrator's reset replaces whatever is there. What the WHERE clause
matches in PostgreSQL is held by
`tests/integration/test_a_password_hash_is_replaced_only_if_unchanged_postgres.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

from ai_council_proto.ai_council.state.v1 import AdminSetPasswordRequest, ChangePasswordRequest
from state_service.models import User
from state_service.password import hash_password, verify_password
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

_OLD = "correct horse battery"
_NEW = "another long password"


def _repo(*, store_takes_it: bool) -> tuple[MagicMock, str]:
    stored = hash_password(_OLD)
    user = User(
        id="u1",
        email="u@example.com",
        name="u",
        password_hash=stored,
        role="user",
        is_active=True,
        settings={},
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        last_login_at=None,
    )
    repo = create_autospec(StateRepository, instance=True)
    repo.get_user.return_value = user
    repo.change_password.return_value = store_takes_it
    return repo, stored


async def test_an_own_change_is_written_only_over_the_hash_the_old_password_was_checked_against() -> None:
    repo, stored = _repo(store_takes_it=True)
    request = ChangePasswordRequest(user_id="u1", old_password=_OLD, new_password=_NEW)

    response = await StateServiceImpl(repo).change_password(request)

    assert response.success is True
    assert response.error_detail == ""
    call = repo.change_password.await_args
    assert call.args[0] == "u1"
    assert verify_password(_NEW, call.args[1])
    assert call.kwargs == {"only_if_current": stored}


async def test_an_own_change_the_store_did_not_take_is_reported_as_not_made() -> None:
    repo, _ = _repo(store_takes_it=False)
    request = ChangePasswordRequest(user_id="u1", old_password=_OLD, new_password=_NEW)

    response = await StateServiceImpl(repo).change_password(request)

    assert response.success is False
    assert "changed" in response.error_detail


async def test_a_reset_replaces_the_hash_whatever_it_was() -> None:
    repo, _ = _repo(store_takes_it=True)
    request = AdminSetPasswordRequest(user_id="u1", new_password=_NEW)

    response = await StateServiceImpl(repo).admin_set_password(request)

    assert response.success is True
    assert response.error_detail == ""
    call = repo.change_password.await_args
    assert call.args[0] == "u1"
    assert verify_password(_NEW, call.args[1])
    assert call.kwargs == {}


async def test_a_reset_the_store_did_not_take_is_reported_as_not_made() -> None:
    repo, _ = _repo(store_takes_it=False)
    request = AdminSetPasswordRequest(user_id="u1", new_password=_NEW)

    response = await StateServiceImpl(repo).admin_set_password(request)

    assert response.success is False
    assert response.error_detail == "User not found"
