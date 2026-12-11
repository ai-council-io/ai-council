"""The upgrade pass: every hash of the older scheme still in ``users`` is wrapped in scrypt (ADR-231).

A hash of the older scheme is one pass of SHA-256, and an account nobody logs into keeps it for
good; wrapping needs no password, so the pass makes such a row slow to attack before its owner
comes back. It runs once state-service has started and never holds the start up.

A page of accounts at a time, and one wrapping at a time in the hashing pool: of its threads the
pass holds one, and logins keep the rest. A wrapping is written only while the row still holds
the value it was made from, so a password set meanwhile is not undone. Nothing marks progress: a
restart selects whatever is still of the older scheme.

What this does not do: wrap a value of any other shape (``password.OLDER_SCHEME``), or replace a
wrapping by a plain scrypt hash — the owner's next login does that (``login``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from state_service.password import in_a_hashing_thread, wrap_older_hash

if TYPE_CHECKING:
    from state_service.repository import StateRepository

_PAGE = 100


@dataclass(frozen=True)
class WrapPass:
    """What one pass did: rows it wrapped, and rows that no longer held the value it had read —
    a password set meanwhile, or an account gone — and were left as they were."""

    wrapped: int
    not_as_read: int


async def wrap_older_password_hashes(repo: StateRepository, *, batch: int = _PAGE) -> WrapPass:
    wrapped = not_as_read = 0
    after: str | None = None
    while rows := await repo.older_scheme_password_hashes(after, batch):
        for user_id, stored in rows:
            wrapping = await in_a_hashing_thread(wrap_older_hash, stored)
            if await repo.change_password(user_id, wrapping, only_if_current=stored):
                wrapped += 1
            else:
                not_as_read += 1
        after = rows[-1][0]
    return WrapPass(wrapped=wrapped, not_as_read=not_as_read)
