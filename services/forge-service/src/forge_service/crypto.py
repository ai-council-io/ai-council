"""Token encryption primitive for forge-service (T1.5.a, ADR-024).

The ``user_oauth_token`` table (migration 007) stores tokens as ``BYTEA``
ciphertext — the DB never sees plaintext OAuth access/refresh tokens or
git-push credentials.  This module owns the symmetric-encryption layer
sitting between the forge-service business logic and state-service.

Design:

* **Fernet** (AES-128-CBC + HMAC-SHA256 + URL-safe base64 encoding, RFC 2x
  simplified) — authenticated symmetric encryption with sensible
  defaults.  The alternative (AES-GCM) buys marginally better cipher
  properties but a significantly more complex key/IV-management surface;
  Fernet is the simpler primitive for a short-lived-token use case.
* **MultiFernet** for **key rotation** — the primary key encrypts new
  tokens; legacy keys remain in the list so ciphertext produced before a
  rotation still decrypts.  Operators can then re-encrypt during normal
  refresh cycles and eventually drop the legacy key.  Rotation matters
  for OAuth tokens because a leaked key means every stored refresh
  token is compromised; we want an in-place response path.
* **Fail-loud on tamper**: an ``InvalidToken`` from the cryptography
  library becomes :class:`ValueError` — callers (T1.5.c production
  TokenProvider) must surface to the user rather than silently return a
  bad token.

Key format: Fernet keys are 32 URL-safe base64-encoded bytes (44 chars).
Generate with :func:`generate_token_encryption_key` and store in the
env var ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` (comma-separated for
rotation).  The forge-service config (T1.5.a Settings) parses the list.
"""
from __future__ import annotations

from collections.abc import Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class TokenCipher:
    """Encrypt / decrypt opaque token strings using rotating Fernet keys.

    Construction:

    ``TokenCipher(["<primary-key>", "<legacy-key-1>", ...])``

    The primary (first) key encrypts new plaintext.  All keys participate
    in decryption, so ciphertext from before a rotation keeps working
    until operators drop the legacy entry.  At least one key is required.
    """

    def __init__(self, keys: Sequence[str | bytes]) -> None:
        if not keys:
            raise ValueError(
                "TokenCipher requires at least one key; "
                "set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS",
            )
        ferners = [Fernet(_as_bytes(k)) for k in keys]
        self._multi = MultiFernet(ferners)

    def encrypt(self, plaintext: str) -> bytes:
        """Produce ciphertext for ``plaintext`` using the primary key.

        Each call returns fresh ciphertext (Fernet embeds a random IV);
        callers must not rely on deterministic encryption for equality
        checks.
        """
        return self._multi.encrypt(plaintext.encode("utf-8"))

    def decrypt(self, ciphertext: bytes) -> str:
        """Decrypt ``ciphertext`` using whichever configured key matches.

        Raises :class:`ValueError` (not :class:`InvalidToken`) so callers
        can handle a single expected exception.
        """
        try:
            return self._multi.decrypt(ciphertext).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError(
                "token ciphertext failed authentication "
                "(wrong key, tampered, or truncated)",
            ) from exc


def generate_token_encryption_key() -> bytes:
    """Return a fresh Fernet-format key (44-byte URL-safe base64).

    Intended for operator use (``python -c "from forge_service.crypto
    import generate_token_encryption_key; print(generate_token_encryption_key().decode())"``)
    rather than runtime key management — callers must persist the
    returned value and seed :class:`TokenCipher` from it.
    """
    return Fernet.generate_key()


def _as_bytes(key: str | bytes) -> bytes:
    return key.encode("ascii") if isinstance(key, str) else key
