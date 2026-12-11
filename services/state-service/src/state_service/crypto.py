"""Symmetric encryption for ``system_config`` values (T1.11.a, ADR-024 / P1.11).

State-service is the storage boundary for runtime-editable Council
configuration (GitLab OAuth App credentials, GitHub App credentials, etc).
Plaintext crosses the in-cluster gRPC wire; ciphertext sits in
``system_config.value_enc``. The Fernet primitive matches the choice made
in ``forge_service.crypto`` for ``user_oauth_token`` ciphertext, and the
key list is parsed from the same env var ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS``
so a single deployment secret covers both surfaces.

A near-identical wrapper exists in ``forge_service.crypto.TokenCipher`` —
T1.11.a deliberately leaves both copies in place because moving the
primitive into ``packages/shared/`` is a refactor with cross-service
test impact and belongs in T1.11.b alongside the forge-service lazy-flow
refactor that already touches that file. The duplication is ~25 lines.
"""
from __future__ import annotations

from collections.abc import Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class SystemConfigCipher:
    """Encrypt / decrypt ``system_config`` values using rotating Fernet keys.

    Construction:

    ``SystemConfigCipher(["<primary>", "<legacy-1>", ...])``

    The primary (first) key encrypts new plaintext.  All keys participate
    in decryption so ciphertext written before a rotation keeps working
    until operators retire the legacy entry.  At least one key is
    required.
    """

    def __init__(self, keys: Sequence[str | bytes]) -> None:
        if not keys:
            raise ValueError(
                "SystemConfigCipher requires at least one key; "
                "set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS",
            )
        ferners = [Fernet(_as_bytes(k)) for k in keys]
        self._multi = MultiFernet(ferners)

    def encrypt(self, plaintext: str) -> bytes:
        """Produce ciphertext for ``plaintext`` using the primary key."""
        return self._multi.encrypt(plaintext.encode("utf-8"))

    def decrypt(self, ciphertext: bytes) -> str:
        """Decrypt ``ciphertext`` using whichever configured key matches.

        Raises :class:`ValueError` (not :class:`InvalidToken`) so callers
        can handle a single expected exception class — the servicer maps
        this to ``FAILED_PRECONDITION`` so deployment misconfig surfaces
        clearly rather than as a 500.
        """
        try:
            return self._multi.decrypt(ciphertext).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError(
                "system_config ciphertext failed authentication "
                "(wrong key, tampered, or truncated)",
            ) from exc


def _as_bytes(key: str | bytes) -> bytes:
    return key.encode("ascii") if isinstance(key, str) else key
