"""Unit tests for the state-service Fernet wrapper (T1.11.a, ADR-024 / P1.11)."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from state_service.crypto import SystemConfigCipher


class TestSystemConfigCipher:
    def test_round_trip(self) -> None:
        key = Fernet.generate_key().decode()
        cipher = SystemConfigCipher([key])
        ciphertext = cipher.encrypt("hello, world")
        assert isinstance(ciphertext, bytes)
        assert ciphertext != b"hello, world"
        assert cipher.decrypt(ciphertext) == "hello, world"

    def test_empty_key_list_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one key"):
            SystemConfigCipher([])

    def test_legacy_key_decrypts_old_ciphertext(self) -> None:
        """Rotation: ciphertext from primary-key time decrypts after rotation."""
        old_key = Fernet.generate_key().decode()
        new_key = Fernet.generate_key().decode()
        old_cipher = SystemConfigCipher([old_key])
        ciphertext = old_cipher.encrypt("legacy-secret")
        # New cipher: primary=new_key, fallback=old_key
        rotated = SystemConfigCipher([new_key, old_key])
        assert rotated.decrypt(ciphertext) == "legacy-secret"

    def test_tamper_raises_value_error(self) -> None:
        key = Fernet.generate_key().decode()
        cipher = SystemConfigCipher([key])
        ciphertext = cipher.encrypt("payload")
        # Flip a byte near the start to invalidate HMAC.
        tampered = b"X" + ciphertext[1:]
        with pytest.raises(ValueError, match="failed authentication"):
            cipher.decrypt(tampered)

    def test_unicode_payload(self) -> None:
        """PEM keys are ASCII but other config could be UTF-8 in future."""
        key = Fernet.generate_key().decode()
        cipher = SystemConfigCipher([key])
        payload = "имя=значение, 🔑"
        assert cipher.decrypt(cipher.encrypt(payload)) == payload
