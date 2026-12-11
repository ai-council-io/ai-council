"""JWT sanity-check for council-agent boot (T3.5.d).

The agent never has Council's signing secret — it cannot and must
not validate JWT signatures.  What it CAN do at startup is verify
the token's **shape** and **claims** to catch obvious misconfig
(pasting a session token by mistake, truncated paste, unescaped
newline in systemd env, etc.) BEFORE dialling Council.

Without this, the failure mode is "agent starts, dials Council,
gets hello_ack.accepted=False, exits with code 3 after a round-
trip" — which works but produces a less useful error message for
operators than "your token's ``type`` claim says 'session', not
'vm_agent'".

Intentionally stdlib-only: no PyJWT dep so council-agent's install-
time closure stays minimal on VM targets.
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any

EXPECTED_TYPE = "vm_agent"


def parse_vm_agent_jwt_claims(token: str) -> dict[str, Any]:
    """Shape-check ``token`` as a ``type=vm_agent`` JWT.

    Returns the parsed payload dict when the token is well-formed
    and carries the expected claims; raises ``ValueError`` with a
    single human-readable sentence otherwise.

    The three JWT segments are inspected:

    1. ``header.payload.signature`` — exactly two ``.`` separators.
    2. Payload segment is base64url (no-padding permissible) + UTF-8
       JSON + top-level object.
    3. Payload has ``type == "vm_agent"`` and non-blank ``vm_id``.
    """
    segments = token.split(".")
    if len(segments) != 3:  # noqa: PLR2004 — JWT spec constant
        raise ValueError(
            f"JWT must have three segments separated by '.'; got {len(segments)}",
        )

    payload = _decode_payload(segments[1])

    type_claim = payload.get("type")
    if type_claim is None:
        raise ValueError("JWT payload missing 'type' claim")
    if type_claim != EXPECTED_TYPE:
        raise ValueError(
            f"JWT payload 'type' must be 'vm_agent'; got {type_claim!r}",
        )

    vm_id = payload.get("vm_id", "")
    if not isinstance(vm_id, str) or not vm_id.strip():
        raise ValueError("JWT payload 'vm_id' claim must be a non-empty string")

    return payload


def _decode_payload(segment: str) -> dict[str, Any]:
    """Base64url-decode ``segment``, parse UTF-8 JSON, require object."""
    # JWT strips ``=`` padding; ``urlsafe_b64decode`` requires it.  Pad
    # out to a multiple of 4.
    padded = segment + "=" * (-len(segment) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise ValueError(f"JWT payload is not valid base64url: {exc}") from exc

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"JWT payload is not valid UTF-8: {exc}") from exc

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JWT payload is not valid JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError(
            f"JWT payload must decode to a JSON object; got {type(parsed).__name__}",
        )
    return parsed


def looks_like_jwt(token: str) -> bool:
    """Cheap pre-check: does ``token`` have JWT's 3-segment shape?

    Used by the config validator to decide whether to run the full
    sanity-check.  Opaque non-JWT tokens (dev placeholders) short-
    circuit — Council-side T3.6.b will reject them at stream open
    anyway.  Fail-fast here is opt-in, not mandatory.
    """
    return token.count(".") == 2  # noqa: PLR2004 — JWT spec constant
