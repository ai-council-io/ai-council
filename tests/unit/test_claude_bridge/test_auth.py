"""Tests for JWT authentication."""

from __future__ import annotations

import time

import jwt
import pytest
from claude_bridge.auth import validate_jwt

# At least 32 bytes, HS256's minimum key length (RFC 7518 §3.2): a shorter one makes
# PyJWT warn, and pyproject.toml turns that warning into a failure.
JWT_SECRET = "test-secret-key-for-unit-tests-hs256"
JWT_ALGORITHM = "HS256"


def _make_token(payload: dict, secret: str = JWT_SECRET) -> str:
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


class TestValidateJwt:
    """Test JWT token validation."""

    def test_valid_token(self) -> None:
        token = _make_token({
            "sub": "user-123",
            "email": "test@example.com",
            "exp": time.time() + 600,
            "iat": time.time(),
        })
        result = validate_jwt(token, JWT_SECRET)
        assert result.user_id == "user-123"
        assert result.email == "test@example.com"

    def test_expired_token_raises(self) -> None:
        token = _make_token({
            "sub": "user-123",
            "email": "test@example.com",
            "exp": time.time() - 60,
            "iat": time.time() - 660,
        })
        with pytest.raises(ValueError, match="expired"):
            validate_jwt(token, JWT_SECRET)

    def test_invalid_secret_raises(self) -> None:
        token = _make_token({
            "sub": "user-123",
            "email": "test@example.com",
            "exp": time.time() + 600,
        })
        with pytest.raises(ValueError, match="Invalid token"):
            validate_jwt(token, "a-different-secret-of-hs256-length")

    def test_malformed_token_raises(self) -> None:
        with pytest.raises(ValueError, match="Invalid token"):
            validate_jwt("not.a.jwt.token", JWT_SECRET)

    def test_missing_sub_raises(self) -> None:
        token = _make_token({
            "email": "test@example.com",
            "exp": time.time() + 600,
        })
        with pytest.raises(ValueError, match="Missing 'sub'"):
            validate_jwt(token, JWT_SECRET)

    def test_empty_token_raises(self) -> None:
        with pytest.raises(ValueError, match="Invalid token"):
            validate_jwt("", JWT_SECRET)


class TestJwtTypeDiscriminator:
    """T3.1: JWT payload gains ``type`` (session|vm_agent) + ``vm_id``."""

    def test_missing_type_defaults_to_session(self) -> None:
        """Legacy tokens without ``type`` keep validating as session."""
        token = _make_token({
            "sub": "user-123",
            "email": "u@example.com",
            "exp": time.time() + 600,
        })
        result = validate_jwt(token, JWT_SECRET)
        assert result.jwt_type == "session"
        assert result.vm_id == ""

    def test_explicit_session_type(self) -> None:
        token = _make_token({
            "sub": "user-1",
            "type": "session",
            "exp": time.time() + 600,
        })
        result = validate_jwt(token, JWT_SECRET)
        assert result.jwt_type == "session"

    def test_vm_agent_token_with_vm_id(self) -> None:
        token = _make_token({
            "sub": "vm-service-account",
            "type": "vm_agent",
            "vm_id": "vm-42",
            "exp": time.time() + 600,
        })
        result = validate_jwt(token, JWT_SECRET)
        assert result.jwt_type == "vm_agent"
        assert result.vm_id == "vm-42"
        # user_id stays populated — per-VM gate is a separate concern.
        assert result.user_id == "vm-service-account"

    def test_vm_agent_without_vm_id_rejected(self) -> None:
        token = _make_token({
            "sub": "sa-1",
            "type": "vm_agent",
            "exp": time.time() + 600,
        })
        with pytest.raises(ValueError, match="vm_agent token missing 'vm_id'"):
            validate_jwt(token, JWT_SECRET)

    def test_unknown_type_rejected(self) -> None:
        token = _make_token({
            "sub": "user-1",
            "type": "service_account",  # not in the vocabulary
            "exp": time.time() + 600,
        })
        with pytest.raises(ValueError, match="Unknown token type"):
            validate_jwt(token, JWT_SECRET)
