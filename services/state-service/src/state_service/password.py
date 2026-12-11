"""How a password is stored and checked: scrypt, in a string that names its own cost.

Stored as ``scrypt$<n>$<r>$<p>$<salt hex>$<key hex>``. A value of the older scheme —
``<salt>$<sha256 hex>``, one pass of SHA-256 — still verifies; so does its wrapping,
``scrypt-sha256$<n>$<r>$<p>$<salt hex>$<key hex>``: scrypt over the older SHA-256 hex digest,
with the older value's own salt for both layers, made without the password by
``wrap_older_hash`` (the upgrade pass, ``password_rewrap``). ``needs_rehash`` says either is due
for replacement, and ``login`` replaces it when its owner logs in. Standard library only.

What this does not do: wrap a value of any other shape, or raise the cost of a scrypt hash
nobody logs in with.

A hash is slow and holds tens of megabytes on purpose, so it never runs on the event loop:
callers go through ``in_a_hashing_thread``.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar, TypeVarTuple

_N, _R, _P = 2**15, 8, 3
_SALT_BYTES = 16
_KEY_BYTES = 32
# hashlib refuses a cost that needs more than this before it allocates anything.
_MAX_MEMORY = 64 * 1024 * 1024
_HASHING_THREADS = 4

_CURRENT = f"scrypt${_N}${_R}${_P}$"
_WRAPPED_AT_CURRENT_COST = f"scrypt-sha256${_N}${_R}${_P}$"
# Nine digits fit the C unsigned long hashlib converts each number to; a longer one is a TypeError there.
_COST = r"\$([0-9]{1,9})\$([0-9]{1,9})\$([0-9]{1,9})\$"
_STORED = re.compile(r"scrypt" + _COST + r"([0-9a-f]+)\$([0-9a-f]+)")
_WRAPPED = re.compile(r"scrypt-sha256" + _COST + r"([0-9a-f]{32})\$([0-9a-f]+)")
#: What ``hash_password`` stored before scrypt: ``secrets.token_hex(16)``, then the SHA-256 hex digest
#: of salt + password. Read by Python (``re.fullmatch``) and by PostgreSQL (``~``) alike.
OLDER_SCHEME = r"^[0-9a-f]{32}\$[0-9a-f]{64}$"
_DECOY = _CURRENT + "00" * _SALT_BYTES + "$" + "00" * _KEY_BYTES
_HASHERS = ThreadPoolExecutor(max_workers=_HASHING_THREADS, thread_name_prefix="password-hash")

T = TypeVar("T")
Ts = TypeVarTuple("Ts")


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=_MAX_MEMORY, dklen=_KEY_BYTES)


def hash_password(password: str) -> str:
    """The value to store for ``password``: a fresh salt and its scrypt key at the current cost."""
    salt = secrets.token_bytes(_SALT_BYTES)
    return f"{_CURRENT}{salt.hex()}${_derive(password, salt, _N, _R, _P).hex()}"


def _older_digest(salt: str, password: str) -> str:
    return hashlib.sha256((salt + password).encode()).hexdigest()


def _matches_scrypt(secret: str, stored: re.Match[str]) -> bool:
    n, r, p = (int(stored[field]) for field in (1, 2, 3))
    try:
        salt, key = bytes.fromhex(stored[4]), bytes.fromhex(stored[5])
        derived = _derive(secret, salt, n, r, p)
    except ValueError:
        return False
    return secrets.compare_digest(derived, key)


def _matches_older_scheme(password: str, stored: str) -> bool:
    salt, separator, digest = stored.partition("$")
    if not separator:
        return False
    return secrets.compare_digest(_older_digest(salt, password).encode(), digest.encode())


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` is the one ``stored`` was made from, at the cost ``stored`` names."""
    current_scheme = _STORED.fullmatch(stored)
    if current_scheme:
        return _matches_scrypt(password, current_scheme)
    wrapped = _WRAPPED.fullmatch(stored)
    if wrapped:
        return _matches_scrypt(_older_digest(wrapped[4], password), wrapped)
    return _matches_older_scheme(password, stored)


def wrap_older_hash(stored: str) -> str:
    """``stored``, a value of the older scheme, with scrypt at the current cost over its digest.

    Needs no password: the wrapping verifies the password the older value was made from.
    """
    if not re.fullmatch(OLDER_SCHEME, stored):
        raise ValueError("not a value of the older scheme")
    salt, _, digest = stored.partition("$")
    return f"{_WRAPPED_AT_CURRENT_COST}{salt}${_derive(digest, bytes.fromhex(salt), _N, _R, _P).hex()}"


def needs_rehash(stored: str) -> bool:
    """Whether ``stored`` was made by anything but scrypt at the current cost."""
    return not stored.startswith(_CURRENT)


def verified_at_current_cost(stored: str) -> bool:
    """Whether verifying ``stored`` costs one hash at the current cost — a scrypt hash or a wrapping."""
    return stored.startswith((_CURRENT, _WRAPPED_AT_CURRENT_COST))


def verify_against_decoy(password: str) -> None:
    """Spend one verification at the current cost on a stored value no password matches."""
    verify_password(password, _DECOY)


async def in_a_hashing_thread(work: Callable[[*Ts], T], *args: *Ts) -> T:
    """Run ``work`` off the event loop; ``_HASHING_THREADS`` run at once and the rest wait their turn."""
    return await asyncio.get_running_loop().run_in_executor(_HASHERS, work, *args)
