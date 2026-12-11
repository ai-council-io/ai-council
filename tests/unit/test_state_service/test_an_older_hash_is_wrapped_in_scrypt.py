"""A hash of the older scheme is wrapped in scrypt without its password; the wrapped value verifies it.

The older scheme — one pass of SHA-256 over salt + password — stays on every account nobody has
logged into since scrypt arrived (ADR-231). Wrapping puts scrypt over that SHA-256 value, so the
stored row stops being a fast hash before its owner comes back. `_STORED_BY_THE_OLDER_SCHEME` is a
value the older scheme's own code produced, and the wrapped key is recomputed here with hashlib
alone, so neither half rests on the product's code.
"""

from __future__ import annotations

import hashlib
import re

import pytest
from sqlalchemy import String
from state_service.models import User
from state_service.password import (
    OLDER_SCHEME,
    hash_password,
    needs_rehash,
    verified_at_current_cost,
    verify_password,
    wrap_older_hash,
)

_PASSWORD = "correct horse battery"
_SALT = "32da33c0b401ebece79dc6941e083164"
_STORED_BY_THE_OLDER_SCHEME = f"{_SALT}$c97324618737806bed493b60150d8ff7dbad9de25a9850c37779191429dc5190"
_64_MIB = 64 * 1024 * 1024


def _wrapped_by_hand(password: str, *, n: int = 2**15, r: int = 8, p: int = 3) -> str:
    digest = hashlib.sha256((_SALT + password).encode()).hexdigest()
    key = hashlib.scrypt(digest.encode(), salt=bytes.fromhex(_SALT), n=n, r=r, p=p, maxmem=_64_MIB, dklen=32)
    return f"scrypt-sha256${n}${r}${p}${_SALT}${key.hex()}"


def test_the_wrapped_value_is_scrypt_over_the_older_digest_with_the_same_salt() -> None:
    assert wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME) == _wrapped_by_hand(_PASSWORD)


def test_the_wrapped_value_verifies_the_password_the_older_hash_was_made_from() -> None:
    wrapped = wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME)

    assert verify_password(_PASSWORD, wrapped) is True
    assert verify_password(_PASSWORD + "!", wrapped) is False


def test_the_wrapped_value_fits_the_column() -> None:
    column = User.__table__.c.password_hash.type
    assert isinstance(column, String)
    assert column.length is not None

    assert len(wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME)) <= column.length


def test_the_wrapped_value_is_due_for_replacement_and_costs_one_current_hash() -> None:
    wrapped = wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME)

    assert needs_rehash(wrapped) is True
    assert verified_at_current_cost(wrapped) is True


def test_only_a_current_hash_and_a_current_wrapping_cost_one_current_hash() -> None:
    assert verified_at_current_cost(hash_password(_PASSWORD)) is True
    assert verified_at_current_cost(_STORED_BY_THE_OLDER_SCHEME) is False
    assert verified_at_current_cost(_wrapped_by_hand(_PASSWORD, n=2**14)) is False
    assert verified_at_current_cost("") is False


def test_a_wrapping_at_another_cost_verifies_at_the_cost_it_names() -> None:
    cheaper = _wrapped_by_hand(_PASSWORD, n=2**14, r=8, p=1)

    assert verify_password(_PASSWORD, cheaper) is True
    assert verify_password(_PASSWORD + "!", cheaper) is False


@pytest.mark.parametrize(
    "stored",
    [
        hash_password(_PASSWORD),
        "",
        "no-separator",
        "short$c97324618737806bed493b60150d8ff7dbad9de25a9850c37779191429dc5190",
        f"{_SALT}$C97324618737806BED493B60150D8FF7DBAD9DE25A9850C37779191429DC5190",
        f"{_SALT}$c97324618737806bed493b60150d8ff7dbad9de25a9850c37779191429dc519",
    ],
    ids=["current", "empty", "no-separator", "short-salt", "upper-case", "short-digest"],
)
def test_a_value_of_any_other_shape_is_not_wrapped(stored: str) -> None:
    with pytest.raises(ValueError, match="older scheme"):
        wrap_older_hash(stored)


@pytest.mark.parametrize(
    "stored",
    [
        _wrapped_by_hand(_PASSWORD)[:-2] + "00",
        _wrapped_by_hand(_PASSWORD).replace("scrypt-sha256$32768$", "scrypt-sha256$32767$"),
        _wrapped_by_hand(_PASSWORD).replace("$8$3$", "$0$3$"),
        _wrapped_by_hand(_PASSWORD).replace("$8$3$", "$8$3999999999$"),
        _wrapped_by_hand(_PASSWORD).replace(_SALT, "zz" + _SALT[2:]),
    ],
    ids=["other-key", "n-not-a-power-of-two", "r-zero", "p-too-long", "salt-not-hex"],
)
def test_a_damaged_wrapping_verifies_nothing_and_raises_nothing(stored: str) -> None:
    assert verify_password(_PASSWORD, stored) is False


def test_the_older_scheme_pattern_is_one_postgres_reads_too() -> None:
    """The pass selects its rows with this pattern in SQL (`~`) and wraps them with it in Python."""
    assert OLDER_SCHEME.startswith("^")
    assert OLDER_SCHEME.endswith("$")
    assert re.fullmatch(OLDER_SCHEME, _STORED_BY_THE_OLDER_SCHEME)
    assert not re.fullmatch(OLDER_SCHEME, wrap_older_hash(_STORED_BY_THE_OLDER_SCHEME))
    assert not re.fullmatch(OLDER_SCHEME, hash_password(_PASSWORD))
