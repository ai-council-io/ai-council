"""Tests for the shared JWT helpers (``ai_council_shared.auth``).

``validate_jwt`` is exercised broadly via the claude-bridge suite; here we pin
the *minting* side (:func:`mint_session_token`), which exists so a trusted
backend (the claude-bridge) can issue a fresh, short-lived session token for an
already-authenticated identity instead of borrowing the browser's expiring
access token for server-side persistence (the "rock-solid tokens" work).
"""
from __future__ import annotations

import time

import jwt
import pytest
from ai_council_shared.auth import mint_session_token, validate_jwt

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"


def test_minted_token_roundtrips_through_validate_jwt() -> None:
    token = mint_session_token("user-123", _SECRET, email="dev@example.com")
    info = validate_jwt(token, _SECRET)
    assert info.user_id == "user-123"
    assert info.email == "dev@example.com"
    assert info.jwt_type == "session"
    assert info.vm_id == ""


def test_validate_jwt_captures_role_and_company() -> None:
    # ADR-041 login claims must survive validation so a backend can faithfully
    # re-mint a token for this identity (the per-user MCP token fix).
    token = mint_session_token(
        "u", _SECRET, role="admin", company_id="co-9",
    )
    info = validate_jwt(token, _SECRET)
    assert info.role == "admin"
    assert info.company_id == "co-9"


def test_validate_jwt_defaults_role_and_company_when_absent() -> None:
    # A pre-ADR-041 token (no role/company claims) must default safely: role
    # ``user`` (never silent elevation), company_id empty.
    token = jwt.encode({"sub": "u", "type": "session"}, _SECRET, algorithm="HS256")
    info = validate_jwt(token, _SECRET)
    assert info.role == "user"
    assert info.company_id == ""


def test_minted_token_is_session_type_and_not_expired() -> None:
    token = mint_session_token("u", _SECRET, ttl_seconds=600)
    claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
    assert claims["sub"] == "u"
    assert claims["type"] == "session"
    now = int(time.time())
    assert claims["exp"] > now + 300  # comfortably in the future
    assert claims["iat"] <= now + 5


def test_ttl_is_honoured() -> None:
    token = mint_session_token("u", _SECRET, ttl_seconds=120)
    claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
    assert 110 <= (claims["exp"] - claims["iat"]) <= 130


def test_optional_claims_round_trip() -> None:
    token = mint_session_token(
        "u", _SECRET, role="admin", company_id="co-1", draft_mode=True,
    )
    claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
    assert claims["role"] == "admin"
    assert claims["company_id"] == "co-1"
    assert claims["draft_mode"] is True


def test_wrong_secret_rejected() -> None:
    token = mint_session_token("u", _SECRET)
    with pytest.raises(ValueError, match="Invalid token"):
        validate_jwt(token, "a-different-secret-also-32-bytes-long-x")


def test_an_agent_token_carries_its_ledger_id_and_a_session_does_not() -> None:
    """RN-5.2: whoever authenticates an agent asks the ledger about THIS token by its jti."""
    exp = int(time.time()) + 600
    agent = jwt.encode(
        {"sub": "u", "type": "vm_agent", "vm_id": "vm-1", "jti": "jti-7", "exp": exp}, _SECRET,
    )
    session = jwt.encode({"sub": "u", "type": "session", "jti": "jti-8", "exp": exp}, _SECRET)

    assert validate_jwt(agent, _SECRET).token_jti == "jti-7"
    assert validate_jwt(session, _SECRET).token_jti == ""
