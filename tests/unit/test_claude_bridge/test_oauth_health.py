"""Classifying a dead credential apart from an idle one.

Retrying is right for an idle token and futile for a dead one, and the whole
value of this module is not confusing the two: too eager, and we reintroduce the
401-after-idle failure the retry loop was built to fix; too lax, and a doomed
turn burns ~15 minutes before saying so (measured on a developer VM, 2026-07-29).
"""

from __future__ import annotations

import json
from pathlib import Path

from claude_bridge.oauth_health import (
    auth_failure_is_terminal,
    credentials_unrecoverable_reason,
    signin_failure_message,
    static_credential,
)

NOW = 1_700_000_000_000


def _creds(tmp_path: Path, oauth: object) -> Path:
    p = tmp_path / ".credentials.json"
    p.write_text(json.dumps({"claudeAiOauth": oauth} if oauth is not None else {}))
    return p


class TestCredentialsUnrecoverableReason:
    def test_expired_without_refresh_token_is_unrecoverable(
        self, tmp_path: Path,
    ) -> None:
        p = _creds(tmp_path, {"expiresAt": NOW - 139_628_000})
        reason = credentials_unrecoverable_reason(now_ms=NOW, path=p)
        # The CAUSE only: who fixes it and how is ``signin_failure_message``'s
        # job, because only the caller knows which user and which host.
        assert "139628s ago" in reason
        assert "no refresh token" in reason

    def test_empty_refresh_token_counts_as_absent(self, tmp_path: Path) -> None:
        """A failed refresh can leave the field as an empty string."""
        p = _creds(tmp_path, {"expiresAt": NOW - 1000, "refreshToken": ""})
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p)

    def test_expired_but_refreshable_is_not_our_call(self, tmp_path: Path) -> None:
        """Exactly the case the retry loop fixes — must stay retryable."""
        p = _creds(tmp_path, {"expiresAt": NOW - 1000, "refreshToken": "rt-abc"})
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p) == ""

    def test_valid_token_says_nothing(self, tmp_path: Path) -> None:
        p = _creds(tmp_path, {"expiresAt": NOW + 3_600_000})
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p) == ""

    def test_api_key_mode_says_nothing(self, tmp_path: Path) -> None:
        """No OAuth block at all — the credential in use is not ours to judge."""
        p = _creds(tmp_path, None)
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p) == ""

    def test_missing_file_says_nothing(self, tmp_path: Path) -> None:
        assert credentials_unrecoverable_reason(
            now_ms=NOW, path=tmp_path / "absent.json",
        ) == ""

    def test_unparseable_file_says_nothing(self, tmp_path: Path) -> None:
        p = tmp_path / ".credentials.json"
        p.write_text("{not json")
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p) == ""

    def test_garbage_expiry_says_nothing(self, tmp_path: Path) -> None:
        p = _creds(tmp_path, {"expiresAt": "soon"})
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p) == ""

    def test_a_signin_the_cli_cleared_is_unrecoverable(self, tmp_path: Path) -> None:
        """The shape claude 2.1.276 leaves after the server refuses its refresh
        (measured 2026-09-18, and prod's file that day): the block stays, both
        tokens are emptied, expiresAt drops to 0."""
        p = _creds(tmp_path, {"accessToken": "", "refreshToken": "", "expiresAt": 0})
        reason = credentials_unrecoverable_reason(now_ms=NOW, path=p)
        assert "no access token and no refresh token" in reason

    def test_zero_expiry_says_nothing(self, tmp_path: Path) -> None:
        """0 means "no OAuth token to reason about", not "expired in 1970"."""
        p = _creds(tmp_path, {"expiresAt": 0})
        assert credentials_unrecoverable_reason(now_ms=NOW, path=p) == ""


class TestAuthFailureIsTerminal:
    def test_the_error_seen_on_the_vm(self) -> None:
        assert auth_failure_is_terminal(
            "MentorTurnError: Failed to authenticate. "
            "API Error: 401 OAuth access token has been revoked.",
        )

    def test_the_error_claude_prints_when_the_refresh_is_refused(self) -> None:
        """claude 2.1.276, dead sign-in, recorded 2026-09-18 — the words a person
        saw on every AI Chat turn that day."""
        assert auth_failure_is_terminal(
            "Failed to authenticate: OAuth session expired and could not be refreshed",
        )

    def test_case_insensitive(self) -> None:
        assert auth_failure_is_terminal("OAUTH ACCESS TOKEN HAS BEEN REVOKED")

    def test_invalid_grant(self) -> None:
        assert auth_failure_is_terminal('{"error":"invalid_grant"}')

    def test_a_bare_401_stays_retryable(self) -> None:
        """The idle-token case: restarting claude triggers the refresh that
        fixes it. Calling this terminal would undo that fix."""
        assert not auth_failure_is_terminal("API Error: 401 Unauthorized")

    def test_unrelated_failures_stay_retryable(self) -> None:
        assert not auth_failure_is_terminal("MCP server timed out")
        assert not auth_failure_is_terminal("")
        assert not auth_failure_is_terminal("API Error: 500 Internal Server Error")


class TestSigninFailureMessage:
    CLI = "Failed to authenticate: OAuth session expired and could not be refreshed"

    def test_what_failed_then_why_then_who_does_what(self) -> None:
        msg = signin_failure_message(
            self.CLI, "Anthropic refused to refresh it (Refresh token expired)",
            service_user="council",
        )
        assert msg.startswith(self.CLI)
        assert msg.index("Root cause:") < msg.index("Next step:")
        assert "Refresh token expired" in msg
        assert "sudo -u council -H claude auth login" in msg

    def test_an_unknown_cause_still_names_the_sign_in_and_its_owner(self) -> None:
        msg = signin_failure_message(self.CLI, "", service_user="council")
        assert "Root cause:" in msg
        assert "'council'" in msg
        assert "sudo -u council -H claude auth login" in msg


class TestStaticCredential:
    """What claude signs with instead of the sign-in — a gateway needs no claude.com card."""

    def test_a_gateway_token_in_the_environment_is_named_not_shown(self, tmp_path: Path) -> None:
        found = static_credential(
            {"ANTHROPIC_AUTH_TOKEN": "gw-secret-value"}, beside=tmp_path / ".credentials.json",
        )
        assert found == "ANTHROPIC_AUTH_TOKEN"
        assert "gw-secret-value" not in found

    def test_the_settings_env_block_counts_too(self, tmp_path: Path) -> None:
        settings = tmp_path / "settings.json"
        settings.write_text(json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-x"}}))
        assert static_credential({}, beside=settings.with_name(".credentials.json")) == "ANTHROPIC_API_KEY"

    def test_an_api_key_helper_counts(self, tmp_path: Path) -> None:
        settings = tmp_path / "settings.json"
        settings.write_text(json.dumps({"apiKeyHelper": "/usr/local/bin/key"}))
        assert static_credential({}, beside=settings.with_name(".credentials.json")) == "apiKeyHelper"

    def test_a_cloud_provider_switched_off_is_not_a_credential(self, tmp_path: Path) -> None:
        env = {"CLAUDE_CODE_USE_BEDROCK": "0", "CLAUDE_CODE_USE_VERTEX": "false"}
        assert static_credential(env, beside=tmp_path / ".credentials.json") == ""

    def test_nothing_configured_means_the_sign_in(self, tmp_path: Path) -> None:
        """Control: an endpoint and a model alone leave the CLI on OAuth."""
        settings = tmp_path / "settings.json"
        settings.write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "http://gw", "ANTHROPIC_MODEL": "m"}}))
        beside = settings.with_name(".credentials.json")
        assert static_credential({"ANTHROPIC_BASE_URL": "http://gw"}, beside=beside) == ""

    def test_an_unreadable_settings_file_is_no_credential(self, tmp_path: Path) -> None:
        settings = tmp_path / "settings.json"
        settings.write_text("{not json")
        assert static_credential({}, beside=settings.with_name(".credentials.json")) == ""
