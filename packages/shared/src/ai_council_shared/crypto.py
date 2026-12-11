"""Symmetric token encryption for AI Council services (shared infrastructure).

The single home for the rotating-Fernet token cipher used by any service that
reads or writes ciphertext in ``user_oauth_token`` / ``forge_credential`` /
``docsource_credential`` etc. Keyed off the deployment-wide
``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` set so ciphertext written by one service
(e.g. forge-service) decrypts in another (e.g. docsource-service) that shares
the same key list.

Design mirrors the original per-service copies (``forge_service.crypto`` /
``state_service.crypto``):

* **Fernet** (AES-128-CBC + HMAC-SHA256) — authenticated symmetric encryption.
* **MultiFernet** for key rotation — the primary (first) key encrypts new
  tokens; legacy keys stay in the list so pre-rotation ciphertext still
  decrypts.
* **Fail-loud on tamper** — an ``InvalidToken`` becomes :class:`ValueError` so
  callers surface a single expected exception.
"""
from __future__ import annotations

from collections.abc import Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class TokenCipher:
    """Encrypt / decrypt opaque token strings using rotating Fernet keys.

    ``TokenCipher(["<primary-key>", "<legacy-key-1>", ...])`` — the primary key
    encrypts new plaintext; all keys participate in decryption. At least one
    key is required.
    """

    def __init__(self, keys: Sequence[str | bytes]) -> None:
        if not keys:
            raise ValueError(
                "TokenCipher requires at least one key; "
                "set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS",
            )
        self._multi = MultiFernet([Fernet(_as_bytes(k)) for k in keys])

    def encrypt(self, plaintext: str) -> bytes:
        """Produce fresh ciphertext for ``plaintext`` (random IV each call)."""
        return self._multi.encrypt(plaintext.encode("utf-8"))

    def decrypt(self, ciphertext: bytes) -> str:
        """Decrypt with whichever configured key matches.

        Raises :class:`ValueError` (not :class:`InvalidToken`).
        """
        try:
            return self._multi.decrypt(ciphertext).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError(
                "token ciphertext failed authentication "
                "(wrong key, tampered, or truncated)",
            ) from exc


def generate_token_encryption_key() -> bytes:
    """Return a fresh Fernet-format key (44-byte URL-safe base64)."""
    return Fernet.generate_key()


def _as_bytes(key: str | bytes) -> bytes:
    return key.encode("ascii") if isinstance(key, str) else key


__all__ = ["TokenCipher", "generate_token_encryption_key"]
