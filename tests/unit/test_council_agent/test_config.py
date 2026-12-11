"""Unit tests for council-agent config module (T3.5.a).

Config is env-driven via ``AI_COUNCIL_AGENT_*`` vars.  The daemon refuses
to boot when the JWT token is missing, because every subsequent code
path ends in "dial Council with Authorization: Bearer <token>"; a
daemon that boots without one would fail later in a less-obvious place.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError


class TestSettingsDefaults:
    """Defaults are the friendliest-possible dev values.

    Production deploys override via ``/etc/council-agent/config.env``
    or the systemd unit's ``Environment=`` lines.
    """

    def test_defaults_with_required_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "test-token")
        from council_agent.config import Settings

        settings = Settings()  # pyright: ignore[reportCallIssue]

        assert settings.jwt_token.get_secret_value() == "test-token"
        assert settings.council_host == "localhost:50100"
        # Agent version defaults to the package version so Council can
        # see the build identifier in AgentHello.
        assert settings.agent_version  # non-empty
        # VM name defaults to the host's fqdn-ish name; allow any
        # non-empty string because CI boxes produce wildly different
        # values.
        assert settings.vm_name
        assert settings.log_level == "INFO"
        # 10s default matches the "every ~10s heartbeat" shape in the
        # proto doc; 60s gap flips VM to offline (T3.5.b).
        assert settings.heartbeat_interval_seconds == pytest.approx(10.0)
        assert settings.reconnect_max_backoff_seconds == pytest.approx(60.0)
        assert settings.reconnect_initial_backoff_seconds == pytest.approx(1.0)


class TestSettingsEnvOverride:
    """Env vars override defaults with ``AI_COUNCIL_AGENT_`` prefix.

    Matches the project convention (CLAUDE.md): every service uses
    ``AI_COUNCIL_`` as the base prefix, with per-service namespacing
    handled by the tail of the variable name.
    """

    def test_every_field_overridable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "prod-token")
        monkeypatch.setenv("AI_COUNCIL_AGENT_COUNCIL_HOST", "council.example.com:50100")
        monkeypatch.setenv("AI_COUNCIL_AGENT_VM_NAME", "bob-laptop")
        monkeypatch.setenv("AI_COUNCIL_AGENT_AGENT_VERSION", "0.1.0-beta")
        monkeypatch.setenv("AI_COUNCIL_AGENT_LOG_LEVEL", "DEBUG")
        monkeypatch.setenv("AI_COUNCIL_AGENT_HEARTBEAT_INTERVAL_SECONDS", "5.5")
        monkeypatch.setenv("AI_COUNCIL_AGENT_RECONNECT_MAX_BACKOFF_SECONDS", "120.0")
        monkeypatch.setenv("AI_COUNCIL_AGENT_RECONNECT_INITIAL_BACKOFF_SECONDS", "0.5")

        from council_agent.config import Settings

        settings = Settings()  # pyright: ignore[reportCallIssue]

        assert settings.jwt_token.get_secret_value() == "prod-token"
        assert settings.council_host == "council.example.com:50100"
        assert settings.vm_name == "bob-laptop"
        assert settings.agent_version == "0.1.0-beta"
        assert settings.log_level == "DEBUG"
        assert settings.heartbeat_interval_seconds == pytest.approx(5.5)
        assert settings.reconnect_max_backoff_seconds == pytest.approx(120.0)
        assert settings.reconnect_initial_backoff_seconds == pytest.approx(0.5)


class TestJwtTokenRequired:
    """Missing JWT token fails fast at construction time.

    Rationale: the reverse-connect stream (T3.5.b) opens with
    ``Authorization: Bearer <token>`` metadata; a daemon without a
    token cannot do anything useful.  Surface the misconfiguration at
    boot (systemd will log + refuse to start) rather than mid-stream.
    """

    def test_missing_jwt_token_rejects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("AI_COUNCIL_AGENT_JWT_TOKEN", raising=False)
        from council_agent.config import Settings

        with pytest.raises(ValidationError) as excinfo:
            Settings()  # pyright: ignore[reportCallIssue]

        # The ValidationError should name the jwt_token field so the
        # operator sees WHICH env var to set, not a generic pydantic
        # complaint.
        assert "jwt_token" in str(excinfo.value).lower()

    def test_empty_jwt_token_rejects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "")
        from council_agent.config import Settings

        with pytest.raises(ValidationError) as excinfo:
            Settings()  # pyright: ignore[reportCallIssue]

        assert "jwt_token" in str(excinfo.value).lower()


class TestHostValidation:
    """Council host must be ``<host>:<port>`` with a parseable port.

    The transport layer (T3.5.b) will split on ``rsplit(":", 1)`` to
    build the gRPC channel, same pattern as other services; invalid
    formats should be surfaced early.
    """

    def test_council_host_without_port_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "t")
        monkeypatch.setenv("AI_COUNCIL_AGENT_COUNCIL_HOST", "no-port-here")
        from council_agent.config import Settings

        with pytest.raises(ValidationError) as excinfo:
            Settings()  # pyright: ignore[reportCallIssue]

        assert "council_host" in str(excinfo.value).lower()

    def test_council_host_non_numeric_port_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "t")
        monkeypatch.setenv("AI_COUNCIL_AGENT_COUNCIL_HOST", "council.example.com:abc")
        from council_agent.config import Settings

        with pytest.raises(ValidationError) as excinfo:
            Settings()  # pyright: ignore[reportCallIssue]

        assert "council_host" in str(excinfo.value).lower()

    def test_council_host_parses_ipv4_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "t")
        monkeypatch.setenv("AI_COUNCIL_AGENT_COUNCIL_HOST", "127.0.0.1:50100")
        from council_agent.config import Settings

        settings = Settings()  # pyright: ignore[reportCallIssue]

        host, port = settings.council_address
        assert host == "127.0.0.1"
        assert port == 50100


class TestMainExitCodes:
    """``main()`` return value must be propagated by ``__main__.py``.

    Regression guard: an earlier draft of ``__main__.py`` called
    ``main()`` without ``sys.exit`` wrapping, which swallowed the
    non-zero exit code on config failure.  systemd relies on the
    non-zero exit to surface misconfigurations on start.
    """

    @pytest.fixture(autouse=True)
    def _a_home_of_its_own(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """`main` is the real thing: it reconciles the agent's configs and keeps its hook package, all
        under `$HOME`. On a developer's machine that home links into this repository, and a run with the
        real one wrote this file's token into a tracked config."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("AI_COUNCIL_AGENT_MCP_CONFIG_PATH", str(tmp_path / "mcp.json"))
        monkeypatch.setenv("AI_COUNCIL_AGENT_COUNCIL_ORIGIN", "http://127.0.0.1:1")

    def test_missing_token_returns_nonzero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("AI_COUNCIL_AGENT_JWT_TOKEN", raising=False)
        from council_agent.main import main

        assert main() == 2

    def test_valid_config_returns_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Exit 0 when the stream loop shuts down cleanly.

        Stubbed at ``StreamClient.run`` so the test doesn't actually
        dial Council — that end-to-end path is covered by the stream
        client tests (``test_client.py``).
        """
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "t")
        from council_agent import client as client_module
        from council_agent.main import main

        async def _fast_run(self, *, stop_event):  # noqa: ANN001, ARG001
            return None

        monkeypatch.setattr(client_module.StreamClient, "run", _fast_run)

        assert main() == 0

    def test_rejected_returns_three(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Fatal rejection (revoked JWT) surfaces as exit code 3."""
        monkeypatch.setenv("AI_COUNCIL_AGENT_JWT_TOKEN", "t")
        from council_agent import client as client_module
        from council_agent.main import main

        async def _reject(self, *, stop_event):  # noqa: ANN001, ARG001
            raise client_module.StreamRejectedError("revoked")

        monkeypatch.setattr(client_module.StreamClient, "run", _reject)

        assert main() == 3
