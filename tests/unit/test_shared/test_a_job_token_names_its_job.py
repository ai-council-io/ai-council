"""A token minted for an in-stack host job says WHICH job it is.

A host job — ticket distillation, document ingest — acts as the owner of the source it works
for: its token is the owner's session token plus `treeless`. So everything the job did was, to
the gateway, done by that person. On System Health → Agent impediments every report a
distillation job filed was signed "41A10E93-D6D8-45EB-98A8-2D635D2F7BDE" — the local admin's user
id — and nothing on the page said a machine had written it (local stand, 2026-09-16 … 09-28).

The `job` claim carries the name, signed like `treeless` and set only by the in-stack minters. It
identifies; it authorises nothing. A login token has none, so every existing token reads as ""
— the side that changes nothing.
"""

from __future__ import annotations

import jwt
from ai_council_shared.auth import mint_session_token, validate_jwt

_SECRET = "a-deployment-signing-secret-of-enough-length"


def test_the_job_a_token_was_minted_for_reads_back() -> None:
    token = mint_session_token("owner-1", _SECRET, job="ticket_distill", treeless=True)
    assert validate_jwt(token, _SECRET).job == "ticket_distill"


def test_a_token_without_the_claim_names_no_job() -> None:
    """The control: a person's login token, and every token minted before the claim existed."""
    token = mint_session_token("owner-1", _SECRET)
    assert validate_jwt(token, _SECRET).job == ""


def test_a_claim_that_is_not_a_name_is_no_job() -> None:
    """Only text names a job. `treeless` taught the same lesson: `bool("false")` is True."""
    token = jwt.encode({"sub": "owner-1", "type": "session", "job": True}, _SECRET, algorithm="HS256")
    assert validate_jwt(token, _SECRET).job == ""
