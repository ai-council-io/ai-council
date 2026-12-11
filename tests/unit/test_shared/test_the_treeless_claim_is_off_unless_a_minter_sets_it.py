"""`treeless` is off for everyone unless a holder of the signing secret says so.

The claim exempts its holder from the branch refusal that protects a permanent,
never-revised anchor. That exemption is right for an ADR-055 host job — it has no
working tree and no hooks, so the refusal prescribes a remedy it cannot perform —
and wrong for everybody else, whose entries would silently land on the project's
default branches instead of their own line of development.

So the direction that matters most here is the NEGATIVE one: an ordinary token,
and a token that predates the claim, must both read as a caller WITH a tree.

## What these tests do not claim

They prove the claim cannot be forged by someone who lacks the signing secret.
They prove nothing about a process that HAS it: on this deployment the secret is
readable by the stack's host user (`infrastructure/.env`, mode 664), and the host
jobs run as that user, so against them the claim is a declaration of intent and
the permission mode in `agent_job_worker.agent_runner` is the control. That
boundary is written where the claim is read, in `AuthInfo`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from ai_council_shared.auth import mint_session_token, validate_jwt

# At least 32 bytes, HS256's minimum key length (RFC 7518 §3.2): a shorter one makes
# PyJWT warn, and pyproject.toml turns that warning into a failure.
_SECRET = "test-signing-secret-of-hs256-length"


def test_an_ordinary_token_is_not_treeless() -> None:
    """The default, and the case that must never drift.

    Every browser login and every re-mint for a person goes through this path
    without naming the claim. If this ever reads True, the branch refusal has been
    switched off for the whole installed base at once.
    """
    token = mint_session_token("user-1", _SECRET)
    assert validate_jwt(token, _SECRET).treeless is False


def test_a_minter_that_asks_for_it_gets_it() -> None:
    """The positive control: the test above passes on a reader hard-wired to False."""
    token = mint_session_token("job-1", _SECRET, treeless=True)
    assert validate_jwt(token, _SECRET).treeless is True


def test_a_token_predating_the_claim_is_not_treeless() -> None:
    """Absence reads as False, not as unknown.

    Tokens minted before this claim existed carry no such key. Reading a missing
    key as anything but "has a tree" would hand the exemption to every token in
    flight on the day of the deploy.
    """
    payload = {
        "sub": "user-2",
        "type": "session",
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(minutes=10),
    }
    token = jwt.encode(payload, _SECRET, algorithm="HS256")
    assert validate_jwt(token, _SECRET).treeless is False


@pytest.mark.parametrize("value", ["false", "true", "", 0, 1, [], ["x"], {}, None])
def test_only_the_boolean_true_counts_as_treeless(value: object) -> None:
    """Read by identity, not by truthiness.

    `bool(payload.get("treeless"))` reads the STRING `"false"` as True — a JSON
    value the two in-stack minters never produce, but which anyone hand-building a
    token does produce by accident. `is True` costs one line and removes the
    question rather than arguing about who could reach it.
    """
    payload = {
        "sub": "user-3",
        "type": "session",
        "treeless": value,
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(minutes=10),
    }
    token = jwt.encode(payload, _SECRET, algorithm="HS256")
    assert validate_jwt(token, _SECRET).treeless is False, value


def test_the_claim_cannot_be_forged_without_the_signing_secret() -> None:
    """A caller who does not hold the secret cannot assert it at all.

    This is the half of the boundary that IS a control: a browser session or an
    MCP client reaching the gateway over the network has no way to produce a
    token this validator accepts, claim or no claim.
    """
    forged = mint_session_token("user-4", "some-other-secret-of-hs256-length", treeless=True)
    with pytest.raises(ValueError, match="Invalid token"):
        validate_jwt(forged, _SECRET)
