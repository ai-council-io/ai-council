"""A login that succeeds on a hash of the older scheme replaces it; nothing else about a login changes.

Driven through the servicer. The repository is an autospec of the real class, so a method the
login calls must exist on it with that signature; what its statement matches in PostgreSQL is
held by `tests/integration/test_a_password_hash_is_replaced_only_if_unchanged_postgres.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, create_autospec

import pytest
from ai_council_proto.ai_council.state.v1 import AuthenticateUserRequest, AuthenticateUserResponse
from state_service import login
from state_service.models import User
from state_service.password import hash_password, needs_rehash, verify_password, wrap_older_hash
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

_PASSWORD = "correct horse battery"
_STORED_BY_THE_OLDER_SCHEME = (
    "32da33c0b401ebece79dc6941e083164$c97324618737806bed493b60150d8ff7dbad9de25a9850c37779191429dc5190"
)


def _user(password_hash: str, *, is_active: bool = True) -> User:
    return User(
        id="u1",
        email="u@example.com",
        name="u",
        password_hash=password_hash,
        role="user",
        is_active=is_active,
        settings={},
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        last_login_at=None,
    )


def _repo(user: User | None) -> MagicMock:
    repo = create_autospec(StateRepository, instance=True)
    repo.get_user_by_email.return_value = user
    repo.change_password.return_value = True
    return repo


async def _log_in(repo: MagicMock, password: str = _PASSWORD) -> AuthenticateUserResponse:
    request = AuthenticateUserRequest(email="u@example.com", password=password)
    return await StateServiceImpl(repo).authenticate_user(request)


@pytest.fixture
def decoys(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The passwords the login spent a decoy verification on."""
    spent: list[str] = []
    monkeypatch.setattr(login, "verify_against_decoy", spent.append)
    return spent


async def test_a_login_on_a_hash_of_the_older_scheme_replaces_it() -> None:
    repo = _repo(_user(_STORED_BY_THE_OLDER_SCHEME))

    response = await _log_in(repo)

    assert response.authenticated is True
    assert response.user.email == "u@example.com"
    repo.change_password.assert_awaited_once()
    call = repo.change_password.await_args
    assert call.args[0] == "u1"
    assert call.kwargs == {"only_if_current": _STORED_BY_THE_OLDER_SCHEME}
    replacement = call.args[1]
    assert verify_password(_PASSWORD, replacement)
    assert not needs_rehash(replacement)
    repo.update_last_login.assert_awaited_once_with("u1")


async def test_a_login_on_a_current_hash_writes_no_hash() -> None:
    repo = _repo(_user(hash_password(_PASSWORD)))

    response = await _log_in(repo)

    assert response.authenticated is True
    repo.change_password.assert_not_awaited()
    repo.update_last_login.assert_awaited_once_with("u1")


async def test_a_wrong_password_replaces_nothing() -> None:
    repo = _repo(_user(_STORED_BY_THE_OLDER_SCHEME))

    response = await _log_in(repo, _PASSWORD + "!")

    assert response.authenticated is False
    assert response.error_detail == "Invalid email or password"
    repo.change_password.assert_not_awaited()
    repo.update_last_login.assert_not_awaited()


async def test_a_disabled_account_is_refused_and_keeps_its_hash() -> None:
    repo = _repo(_user(_STORED_BY_THE_OLDER_SCHEME, is_active=False))

    response = await _log_in(repo)

    assert response.authenticated is False
    assert response.error_detail == "Account is disabled"
    repo.change_password.assert_not_awaited()
    repo.update_last_login.assert_not_awaited()


async def test_a_replacement_the_store_refuses_does_not_fail_the_login(caplog: pytest.LogCaptureFixture) -> None:
    repo = _repo(_user(_STORED_BY_THE_OLDER_SCHEME))
    repo.change_password.side_effect = RuntimeError("connection reset")

    response = await _log_in(repo)

    assert response.authenticated is True
    assert "connection reset" in caplog.text
    repo.update_last_login.assert_awaited_once_with("u1")


async def test_an_unknown_email_costs_a_verification_too(decoys: list[str]) -> None:
    response = await _log_in(_repo(None))

    assert response.authenticated is False
    assert response.error_detail == "Invalid email or password"
    assert decoys == [_PASSWORD]


async def test_a_wrong_password_on_a_hash_of_the_older_scheme_costs_a_verification_too(decoys: list[str]) -> None:
    await _log_in(_repo(_user(_STORED_BY_THE_OLDER_SCHEME)), _PASSWORD + "!")

    assert decoys == [_PASSWORD + "!"]


async def test_a_login_that_already_cost_a_hash_spends_no_decoy(decoys: list[str]) -> None:
    current = hash_password(_PASSWORD)

    await _log_in(_repo(_user(current)))
    await _log_in(_repo(_user(current)), _PASSWORD + "!")
    await _log_in(_repo(_user(_STORED_BY_THE_OLDER_SCHEME)))

    assert decoys == []


async def test_a_login_on_a_wrapped_hash_replaces_it_with_a_current_one() -> None:
    wrapped = wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME)
    repo = _repo(_user(wrapped))

    response = await _log_in(repo)

    assert response.authenticated is True
    call = repo.change_password.await_args
    assert call is not None
    assert call.kwargs == {"only_if_current": wrapped}
    assert verify_password(_PASSWORD, call.args[1])
    assert not needs_rehash(call.args[1])


async def test_a_wrong_password_on_a_wrapped_hash_spends_no_decoy(decoys: list[str]) -> None:
    """The wrapping already cost one hash at the current cost; a decoy on top would make the
    refusal twice as slow, and its time would tell who has not logged in since the upgrade."""
    response = await _log_in(_repo(_user(wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME))), _PASSWORD + "!")

    assert response.authenticated is False
    assert decoys == []
