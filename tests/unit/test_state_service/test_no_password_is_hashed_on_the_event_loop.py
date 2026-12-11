"""No RPC and no start-up step hashes a password on the event loop.

One scrypt hash holds a core for a noticeable fraction of a second; run on the loop it would
stall every other request state-service is serving. Each case drives the real code and records
the thread every scrypt call ran on.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import MagicMock, create_autospec

import pytest
from ai_council_proto.ai_council.state.v1 import (
    AdminSetPasswordRequest,
    AuthenticateUserRequest,
    ChangePasswordRequest,
    CreateUserRequest,
)
from state_service import main, password_rewrap
from state_service.models import User
from state_service.password import hash_password
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

_PASSWORD = "correct horse battery"

Step = Callable[[StateRepository], Awaitable[None]]


def _repo(*, known: bool) -> StateRepository:
    user = User(
        id="u1",
        email="u@example.com",
        name="u",
        password_hash=hash_password(_PASSWORD),
        role="user",
        is_active=True,
        settings={},
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        last_login_at=None,
    )
    repo = create_autospec(StateRepository, instance=True)
    repo.get_user_by_email.return_value = user if known else None
    repo.get_user.return_value = user
    repo.create_user.return_value = user
    repo.has_any_users.return_value = False
    return repo


async def _create_user(repo: StateRepository) -> None:
    request = CreateUserRequest(email="new@example.com", name="new", password=_PASSWORD, role="user")
    await StateServiceImpl(repo).create_user(request)


async def _log_in(repo: StateRepository) -> None:
    await StateServiceImpl(repo).authenticate_user(AuthenticateUserRequest(email="u@example.com", password=_PASSWORD))


async def _change_own_password(repo: StateRepository) -> None:
    request = ChangePasswordRequest(user_id="u1", old_password=_PASSWORD, new_password="another long one")
    assert (await StateServiceImpl(repo).change_password(request)).success is True


async def _reset_a_password(repo: StateRepository) -> None:
    request = AdminSetPasswordRequest(user_id="u1", new_password="another long one")
    assert (await StateServiceImpl(repo).admin_set_password(request)).success is True


async def _seed_the_first_admin(repo: StateRepository) -> None:
    await main._seed_admin_user(repo)


async def _wrap_an_older_hash(repo: StateRepository) -> None:
    older = "32da33c0b401ebece79dc6941e083164$c97324618737806bed493b60150d8ff7dbad9de25a9850c37779191429dc5190"
    stub = cast("MagicMock", repo)
    stub.older_scheme_password_hashes.side_effect = [[("u1", older)], []]
    stub.change_password.return_value = True
    assert (await password_rewrap.wrap_older_password_hashes(repo)).wrapped == 1


@pytest.mark.parametrize(
    ("step", "known", "hashes"),
    [
        (_create_user, False, 1),
        (_log_in, True, 1),
        (_log_in, False, 1),
        (_change_own_password, True, 2),
        (_reset_a_password, True, 1),
        (_seed_the_first_admin, False, 1),
        (_wrap_an_older_hash, True, 1),
    ],
    ids=[
        "create user",
        "log in",
        "log in, unknown e-mail",
        "change own password",
        "reset a password",
        "seed the admin",
        "wrap an older hash",
    ],
)
async def test_every_hash_runs_on_a_hashing_thread(
    step: Step, known: bool, hashes: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(known=known)
    ran_on: list[str] = []
    real = hashlib.scrypt

    def scrypt(*args: Any, **kwargs: Any) -> bytes:
        ran_on.append(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(hashlib, "scrypt", scrypt)

    await step(repo)

    # Control: the step did hash — an empty record would pass the check below without checking anything.
    assert len(ran_on) == hashes
    assert all(name.startswith("password-hash") for name in ran_on), ran_on
