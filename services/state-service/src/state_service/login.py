"""A login by e-mail and password: whose it is or why it is refused, and the upkeep of the stored hash.

Every answer costs about one hash at the current cost — an unknown e-mail and a wrong password
on a hash of the older scheme included — so the time a refusal takes tells neither which
accounts exist nor which still hold an older hash or its wrapping. A login that succeeds on a
hash due for replacement replaces it.

What this does not do: even out a hash stored at another scrypt cost, or touch the hash of a
disabled account.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from state_service.password import (
    hash_password,
    in_a_hashing_thread,
    needs_rehash,
    verified_at_current_cost,
    verify_against_decoy,
    verify_password,
)

if TYPE_CHECKING:
    from state_service.models import User
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)

_WRONG = "Invalid email or password"
_DISABLED = "Account is disabled"


@dataclass(frozen=True)
class LoginResult:
    """The account that logged in, or the sentence its caller is refused with."""

    user: User | None = None
    refusal: str = ""


def _password_is_theirs(password: str, stored: str | None) -> bool:
    if stored is not None and verify_password(password, stored):
        return True
    if stored is None or not verified_at_current_cost(stored):
        verify_against_decoy(password)
    return False


async def _replace_hash(repo: StateRepository, user: User, password: str) -> None:
    # The login has already succeeded; a replacement that failed is tried again by the next one.
    try:
        replacement = await in_a_hashing_thread(hash_password, password)
        await repo.change_password(user.id, replacement, only_if_current=user.password_hash)
    except Exception:
        logger.exception("Replacing the password hash of user %s failed; the login goes on", user.id)


async def log_in(repo: StateRepository, email: str, password: str) -> LoginResult:
    user = await repo.get_user_by_email(email)
    stored = user.password_hash if user is not None else None
    theirs = await in_a_hashing_thread(_password_is_theirs, password, stored)
    if user is None or not theirs:
        return LoginResult(refusal=_WRONG)
    if not user.is_active:
        return LoginResult(refusal=_DISABLED)
    if needs_rehash(user.password_hash):
        await _replace_hash(repo, user, password)
    await repo.update_last_login(user.id)
    return LoginResult(user=user)
