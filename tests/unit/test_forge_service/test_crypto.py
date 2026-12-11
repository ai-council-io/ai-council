"""TokenCipher encryption/rotation tests (T1.5.a, ADR-024)."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from forge_service.crypto import TokenCipher, generate_token_encryption_key


def _key() -> str:
    return Fernet.generate_key().decode("ascii")


def test_round_trip_on_typical_token() -> None:
    cipher = TokenCipher([_key()])
    ciphertext = cipher.encrypt("ghp_1234567890abcdef")
    assert cipher.decrypt(ciphertext) == "ghp_1234567890abcdef"


def test_round_trip_on_unicode() -> None:
    """GitHub/GitLab usernames carry non-ASCII in edge cases; must round-trip cleanly."""
    cipher = TokenCipher([_key()])
    text = "пароль-Ω-emoji-🔑"
    assert cipher.decrypt(cipher.encrypt(text)) == text


def test_round_trip_on_empty_string() -> None:
    cipher = TokenCipher([_key()])
    assert cipher.decrypt(cipher.encrypt("")) == ""


def test_encryption_is_non_deterministic() -> None:
    """Each call must embed a fresh IV so ciphertext never leaks token equality."""
    cipher = TokenCipher([_key()])
    a = cipher.encrypt("same-plaintext")
    b = cipher.encrypt("same-plaintext")
    assert a != b


def test_empty_key_list_rejected_at_construction() -> None:
    with pytest.raises(ValueError, match="at least one key"):
        TokenCipher([])


def test_accepts_both_str_and_bytes_keys() -> None:
    key_str = _key()
    key_bytes = key_str.encode("ascii")
    str_cipher = TokenCipher([key_str])
    bytes_cipher = TokenCipher([key_bytes])

    # Both must decrypt each other's ciphertext — it's the same key.
    ct = str_cipher.encrypt("x")
    assert bytes_cipher.decrypt(ct) == "x"


def test_wrong_key_raises_value_error() -> None:
    a = TokenCipher([_key()])
    b = TokenCipher([_key()])
    ct = a.encrypt("secret")
    with pytest.raises(ValueError, match="failed authentication"):
        b.decrypt(ct)


def test_tampered_ciphertext_raises_value_error() -> None:
    cipher = TokenCipher([_key()])
    ct = bytearray(cipher.encrypt("secret"))
    # Flip a middle byte — Fernet's HMAC catches it.
    ct[len(ct) // 2] ^= 0x01
    with pytest.raises(ValueError, match="failed authentication"):
        cipher.decrypt(bytes(ct))


def test_truncated_ciphertext_raises_value_error() -> None:
    cipher = TokenCipher([_key()])
    ct = cipher.encrypt("secret")
    with pytest.raises(ValueError, match="failed authentication"):
        cipher.decrypt(ct[:-4])


def test_rotation_new_key_still_decrypts_legacy_ciphertext() -> None:
    """MultiFernet contract — rotating to a new primary must keep decrypting old."""
    old_key = _key()
    new_key = _key()

    legacy = TokenCipher([old_key])
    ciphertext = legacy.encrypt("persisted-token")

    rotated = TokenCipher([new_key, old_key])
    assert rotated.decrypt(ciphertext) == "persisted-token"


def test_rotation_new_primary_used_for_new_ciphertext() -> None:
    """After rotation the old key alone must NOT decrypt newly-encrypted data."""
    old_key = _key()
    new_key = _key()

    rotated = TokenCipher([new_key, old_key])
    new_ciphertext = rotated.encrypt("post-rotation")

    old_only = TokenCipher([old_key])
    with pytest.raises(ValueError):
        old_only.decrypt(new_ciphertext)


def test_generate_key_is_valid_fernet_key() -> None:
    key = generate_token_encryption_key()
    assert isinstance(key, bytes)
    # Must construct a working TokenCipher without error.
    cipher = TokenCipher([key])
    assert cipher.decrypt(cipher.encrypt("x")) == "x"


def test_config_parses_env_var_as_json_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """pydantic-settings default for list[str] expects JSON — operator doc this."""
    key1 = _key()
    key2 = _key()
    monkeypatch.setenv(
        "AI_COUNCIL_TOKEN_ENCRYPTION_KEYS",
        f'["{key1}", "{key2}"]',
    )
    from forge_service.config import Settings

    s = Settings()
    assert s.token_encryption_keys == [key1, key2]

    # Seed a cipher from the parsed keys — it must work.
    cipher = TokenCipher(s.token_encryption_keys)
    assert cipher.decrypt(cipher.encrypt("probe")) == "probe"


def test_config_default_is_empty_list() -> None:
    """Default off until operator provisions keys — production providers (T1.5.c/d)
    must fail loud at construction if they try to use TokenCipher without keys."""
    # Defensive: ensure env var is unset so Settings() uses the in-code default.
    import os

    from forge_service.config import Settings
    os.environ.pop("AI_COUNCIL_TOKEN_ENCRYPTION_KEYS", None)

    s = Settings()
    assert s.token_encryption_keys == []
