"""Unit tests for ai_council_shared.crypto.TokenCipher."""
from __future__ import annotations

import pytest
from ai_council_shared.crypto import TokenCipher, generate_token_encryption_key
from cryptography.fernet import Fernet


def test_round_trip() -> None:
    cipher = TokenCipher([Fernet.generate_key().decode()])
    ct = cipher.encrypt("secret-token")
    assert isinstance(ct, bytes)
    assert cipher.decrypt(ct) == "secret-token"


def test_requires_a_key() -> None:
    with pytest.raises(ValueError, match="at least one key"):
        TokenCipher([])


def test_rotation_decrypts_legacy_ciphertext() -> None:
    old_key = Fernet.generate_key().decode()
    new_key = Fernet.generate_key().decode()
    old = TokenCipher([old_key])
    ct = old.encrypt("t")
    # New primary + old key retained → legacy ciphertext still decrypts.
    rotated = TokenCipher([new_key, old_key])
    assert rotated.decrypt(ct) == "t"


def test_tamper_raises_value_error() -> None:
    cipher = TokenCipher([Fernet.generate_key().decode()])
    with pytest.raises(ValueError, match="failed authentication"):
        cipher.decrypt(b"not-valid-ciphertext")


def test_generate_key_is_usable() -> None:
    key = generate_token_encryption_key()
    cipher = TokenCipher([key])
    assert cipher.decrypt(cipher.encrypt("x")) == "x"
