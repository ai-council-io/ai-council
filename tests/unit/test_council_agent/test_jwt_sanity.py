"""Unit tests for council-agent JWT sanity-check (T3.5.d).

The agent never validates JWT signatures (it lacks Council's
``jwt_secret``).  What it CAN do is shape-check the token at boot
and refuse to run with one that obviously won't be accepted by the
Council-side stream receiver (T3.6.b).

Sanity rules enforced:
  * Three base64url segments separated by ``.``
  * Middle segment decodes to UTF-8 JSON
  * Payload has ``type == "vm_agent"`` (not session, not missing)
  * Payload has a non-empty ``vm_id`` claim (Council's stream
    receiver will gate on this anyway, but failing early gives
    operators a readable error instead of "stream rejected").

These checks are deliberately cheap + stdlib-only (no PyJWT dep).
"""
from __future__ import annotations

import base64
import json

import pytest


def _b64url(payload: bytes) -> str:
    """Minimal base64url-encoded, no padding — same shape as JWT segments."""
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def _make_jwt(payload: dict, header: dict | None = None, signature: bytes = b"sig") -> str:
    """Build a fake-but-syntactically-valid JWT for tests.

    Signature bytes are never inspected — we only shape-check.
    """
    hdr_json = json.dumps(header or {"alg": "HS256", "typ": "JWT"}).encode()
    payload_json = json.dumps(payload).encode()
    return f"{_b64url(hdr_json)}.{_b64url(payload_json)}.{_b64url(signature)}"


class TestParseClaimsHappyPath:
    def test_valid_vm_agent_token_returns_claims(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"type": "vm_agent", "vm_id": "vm-1", "sub": "user-42"})
        claims = parse_vm_agent_jwt_claims(token)

        assert claims["type"] == "vm_agent"
        assert claims["vm_id"] == "vm-1"
        assert claims["sub"] == "user-42"

    def test_payload_without_padding_parses(self) -> None:
        """Real JWT segments strip ``=`` padding — make sure we handle that."""
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        # Payload that decodes to a length requiring padding; ``_make_jwt``
        # already strips padding, so use a shape that would produce it.
        payload = {"type": "vm_agent", "vm_id": "x"}
        token = _make_jwt(payload)
        # Extra sanity — the middle segment should not end with '='.
        middle = token.split(".")[1]
        assert "=" not in middle

        parse_vm_agent_jwt_claims(token)  # must not raise


class TestShapeErrors:
    """Segment-count / base64 / JSON failures produce clear errors."""

    def test_plain_string_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        with pytest.raises(ValueError, match="three segments"):
            parse_vm_agent_jwt_claims("not-a-jwt")

    def test_two_segments_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        with pytest.raises(ValueError, match="three segments"):
            parse_vm_agent_jwt_claims("header.payload")

    def test_four_segments_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        with pytest.raises(ValueError, match="three segments"):
            parse_vm_agent_jwt_claims("a.b.c.d")

    def test_bad_base64_in_payload_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        # Garbage middle segment — "@@@" is not valid base64url.
        # Python's urlsafe_b64decode is permissive with non-alphabet
        # chars, so the failure may surface as either a base64 error
        # or a downstream JSON/UTF-8 error.  Either is a rejection —
        # what matters is that the garbage doesn't silently pass.
        with pytest.raises(ValueError, match=r"base64|JSON|UTF-8"):
            parse_vm_agent_jwt_claims("a.@@@.b")

    def test_non_json_payload_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        # "hello" base64url-encoded decodes to the string "hello" which
        # is not valid JSON for the payload object.
        token = f"a.{_b64url(b'hello')}.c"
        with pytest.raises(ValueError, match="JSON"):
            parse_vm_agent_jwt_claims(token)

    def test_payload_not_object_rejected(self) -> None:
        """JSON array / string at the top level is syntactically valid JSON
        but not a claims object — reject so downstream ``.get`` doesn't NPE.
        """
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = f"a.{_b64url(b'[1,2,3]')}.c"
        with pytest.raises(ValueError, match="object"):
            parse_vm_agent_jwt_claims(token)


class TestClaimErrors:
    """``type`` / ``vm_id`` claim contract."""

    def test_missing_type_claim_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"vm_id": "vm-1"})
        with pytest.raises(ValueError, match="type"):
            parse_vm_agent_jwt_claims(token)

    def test_session_type_rejected(self) -> None:
        """Pasting a session token by mistake is the common misconfig."""
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"type": "session", "sub": "user-1"})
        with pytest.raises(ValueError, match="vm_agent"):
            parse_vm_agent_jwt_claims(token)

    def test_unknown_type_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"type": "api_key", "vm_id": "vm-1"})
        with pytest.raises(ValueError, match="vm_agent"):
            parse_vm_agent_jwt_claims(token)

    def test_missing_vm_id_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"type": "vm_agent"})
        with pytest.raises(ValueError, match="vm_id"):
            parse_vm_agent_jwt_claims(token)

    def test_empty_vm_id_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"type": "vm_agent", "vm_id": ""})
        with pytest.raises(ValueError, match="vm_id"):
            parse_vm_agent_jwt_claims(token)

    def test_whitespace_only_vm_id_rejected(self) -> None:
        from council_agent.jwt_sanity import parse_vm_agent_jwt_claims

        token = _make_jwt({"type": "vm_agent", "vm_id": "   "})
        with pytest.raises(ValueError, match="vm_id"):
            parse_vm_agent_jwt_claims(token)


class TestSettingsIntegration:
    """The sanity-check fires from the Settings validator.

    A misconfigured token must cause Settings() to raise at boot so
    systemd surfaces the error instead of the agent looping on
    stream-rejected.
    """

    def test_session_token_rejected_by_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from council_agent.config import Settings
        from pydantic import ValidationError

        # Session-type token — shape-valid JWT but wrong type claim.
        session_token = _make_jwt({"type": "session", "sub": "user-1"})
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", session_token)

        with pytest.raises(ValidationError) as excinfo:
            Settings()  # pyright: ignore[reportCallIssue]

        msg = str(excinfo.value).lower()
        assert "vm_agent" in msg or "type" in msg

    def test_valid_vm_agent_token_accepted_by_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from council_agent.config import Settings

        token = _make_jwt({"type": "vm_agent", "vm_id": "vm-1"})
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", token)

        settings = Settings()  # pyright: ignore[reportCallIssue]

        # Token round-trips through the SecretStr unchanged.
        assert settings.jwt_token.get_secret_value() == token

    def test_sanity_check_skips_opaque_placeholder_in_ci(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Backward compat: earlier tests pass ``"t"`` / ``"test-token"`` as
        the jwt_token env var.  Forcing JWT shape on ALL values would
        break the existing test surface (TestSettingsDefaults,
        TestSettingsEnvOverride in test_config.py).

        Resolution: the sanity-check is OPTIONAL at construction time
        and only fires when the token looks like a JWT (has 2+ dots).
        For opaque non-JWT strings we assume the operator is doing
        something exotic (custom stream receiver, dev smoke-check) and
        only check emptiness.  Council-side T3.6.b rejects non-JWTs at
        stream open anyway — fail-fast is opt-in, not opt-out.
        """
        from council_agent.config import Settings

        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "opaque-dev-token")
        # Must not raise — opaque tokens short-circuit the sanity path.
        Settings()  # pyright: ignore[reportCallIssue]
