"""A password is stored as a scrypt hash; a hash of the older scheme still verifies and asks to be replaced.

The older scheme — one pass of SHA-256 over salt + password — is what every account created
before this change holds. `_STORED_BY_THE_OLDER_SCHEME` is a value that scheme's own code
produced, so the test does not rest on a re-implementation of it.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from typing import Any

import pytest
from sqlalchemy import String
from state_service.models import User
from state_service.password import (
    hash_password,
    in_a_hashing_thread,
    needs_rehash,
    verify_against_decoy,
    verify_password,
)

_PASSWORD = "correct horse battery"
_STORED_BY_THE_OLDER_SCHEME = (
    "32da33c0b401ebece79dc6941e083164$c97324618737806bed493b60150d8ff7dbad9de25a9850c37779191429dc5190"
)
_64_MIB = 64 * 1024 * 1024
_SALT = "00" * 16
_KEY = "00" * 32


def _scrypt_hash(password: str, *, n: int, r: int, p: int) -> str:
    """A stored value at a cost of the test's choosing, computed without the product's code."""
    salt = bytes(range(16))
    key = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=_64_MIB, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${key.hex()}"


def test_a_new_hash_is_scrypt_at_the_cost_it_names() -> None:
    scheme, n, r, p, salt, key = hash_password(_PASSWORD).split("$")

    assert (scheme, int(n), int(r), int(p)) == ("scrypt", 2**15, 8, 3)
    assert len(bytes.fromhex(salt)) == 16
    # Control: the label is not taken on trust — the same inputs through hashlib give the same key.
    recomputed = hashlib.scrypt(
        _PASSWORD.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=3, maxmem=_64_MIB, dklen=32
    )
    assert recomputed.hex() == key


def test_the_right_password_verifies_and_a_wrong_one_does_not() -> None:
    stored = hash_password(_PASSWORD)

    assert verify_password(_PASSWORD, stored)
    assert not verify_password(_PASSWORD + "!", stored)
    assert not verify_password("", stored)


def test_two_hashes_of_one_password_differ() -> None:
    assert hash_password(_PASSWORD) != hash_password(_PASSWORD)


def test_a_password_outside_ascii_round_trips() -> None:
    assert verify_password("пароль-密码-🔑", hash_password("пароль-密码-🔑"))


def test_a_hash_stored_by_the_older_scheme_still_verifies() -> None:
    assert verify_password(_PASSWORD, _STORED_BY_THE_OLDER_SCHEME)
    assert not verify_password(_PASSWORD + "!", _STORED_BY_THE_OLDER_SCHEME)


def test_only_a_hash_at_the_current_cost_is_left_alone() -> None:
    assert not needs_rehash(hash_password(_PASSWORD))
    assert needs_rehash(_STORED_BY_THE_OLDER_SCHEME)
    cheaper = _scrypt_hash(_PASSWORD, n=2**14, r=8, p=1)
    # Control: the cheaper hash is a real one — it verifies at its own cost — and still asks to be replaced.
    assert verify_password(_PASSWORD, cheaper)
    assert not verify_password(_PASSWORD + "!", cheaper)
    assert needs_rehash(cheaper)


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "old-hash",
        "a$b$c",
        "соль$хеш",
        "scrypt$32768$8$3$zz$zz",
        f"scrypt$x$8$3${_SALT}${_KEY}",
        f"scrypt$-32768$8$3${_SALT}${_KEY}",
        f"scrypt${10**30}$8$3${_SALT}${_KEY}",
        f"scrypt$1000$8$3${_SALT}${_KEY}",
        f"scrypt$32768$0$3${_SALT}${_KEY}",
        f"scrypt$32768$8$0${_SALT}${_KEY}",
        f"scrypt${2**24}$8$1${_SALT}${_KEY}",
        f"scrypt$32768$8$3${_SALT}",
        f"scrypt$32768$8$3$0${_KEY}",
        f"scrypt$1024$8$1${_SALT}$00",
    ],
    ids=[
        "empty",
        "no separator",
        "three fields",
        "not ASCII",
        "not hex",
        "cost not a number",
        "a negative cost",
        "a cost of thirty digits",
        "a cost that is no power of two",
        "zero block size",
        "zero parallelism",
        "a cost past the memory limit",
        "a field short",
        "a salt of odd length",
        "a key of one byte",
    ],
)
def test_a_stored_value_that_is_not_a_hash_verifies_nothing(stored: str) -> None:
    assert not verify_password(_PASSWORD, stored)
    assert not verify_password("", stored)


def test_a_new_hash_fits_the_column_that_stores_it() -> None:
    column_type = User.__table__.c.password_hash.type

    assert isinstance(column_type, String)
    assert column_type.length is not None
    assert len(hash_password("x" * 500)) <= column_type.length


def test_the_decoy_spends_a_hash_of_the_password_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    hashed: list[tuple[bytes, int]] = []
    real = hashlib.scrypt

    def scrypt(password: bytes, **kwargs: Any) -> bytes:
        hashed.append((password, kwargs["n"]))
        return real(password, **kwargs)

    monkeypatch.setattr(hashlib, "scrypt", scrypt)

    verify_against_decoy("whatever was typed")

    assert hashed == [(b"whatever was typed", 2**15)]


async def test_work_in_a_hashing_thread_leaves_the_event_loop_free() -> None:
    loop_thread = threading.get_ident()

    worked_in = await in_a_hashing_thread(threading.get_ident)

    assert worked_in != loop_thread
    assert await in_a_hashing_thread(verify_password, _PASSWORD, _STORED_BY_THE_OLDER_SCHEME) is True


async def test_hashes_run_side_by_side_but_only_so_many_at_once() -> None:
    lock = threading.Lock()
    running: list[int] = []
    peaks: list[int] = []

    def work() -> None:
        with lock:
            running.append(1)
            peaks.append(len(running))
        time.sleep(0.05)
        with lock:
            running.pop()

    await asyncio.gather(*(in_a_hashing_thread(work) for _ in range(12)))

    assert max(peaks) == 4
