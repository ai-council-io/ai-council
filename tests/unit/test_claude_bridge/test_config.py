"""Tests for bridge configuration."""

from __future__ import annotations

import os
from unittest.mock import patch

from claude_bridge.config import BridgeSettings


class TestBridgeSettings:
    """Test configuration loading from env vars."""

    def test_defaults(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = BridgeSettings()
        assert settings.host == "0.0.0.0"
        assert settings.port == 9100
        assert settings.claude_binary == "claude"
        assert not hasattr(settings, "claude_model"), (
            "the chat model is a project setting (Settings → AI chat), not an "
            "installation one; a field here would give it a second, silent default"
        )
        assert settings.max_concurrent_sessions == 100
        assert settings.max_sessions_per_user == 20
        assert settings.max_message_length == 100_000
        assert settings.session_idle_timeout_minutes == 30
        assert settings.claude_permission_mode == "default"
        assert settings.auth_timeout_seconds == 2.0
        assert settings.max_connections_per_ip == 100

    def test_env_override(self) -> None:
        env = {
            "AI_COUNCIL_BRIDGE_PORT": "9200",
            "AI_COUNCIL_BRIDGE_MAX_CONCURRENT_SESSIONS": "10",
            "AI_COUNCIL_BRIDGE_JWT_SECRET": "my-secret",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = BridgeSettings()
        assert settings.port == 9200
        assert settings.max_concurrent_sessions == 10
        assert settings.jwt_secret == "my-secret"

    def test_the_removed_chat_model_variable_is_ignored(self) -> None:
        # ADR-207: the variable no longer names anything, so an installation that still
        # exports it must start — and must NOT acquire a model from it, because the
        # project's choice is what runs.
        env = {"AI_COUNCIL_BRIDGE_CLAUDE_MODEL": "opus"}
        with patch.dict(os.environ, env, clear=True):
            settings = BridgeSettings()
        assert not hasattr(settings, "claude_model")

    def test_council_mcp_default_dials_the_local_mcp_server(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = BridgeSettings()
        assert settings.council_mcp is True
        assert settings.mcp_server_url == "http://localhost:8090/mcp"

    def test_a_stale_explicit_config_path_variable_is_ignored(self) -> None:
        # The setting is gone (the bridge never reads a config file for its endpoint);
        # an installation that still exports the variable must start, not refuse.
        env = {"AI_COUNCIL_BRIDGE_MCP_CONFIG_PATH": "/etc/somewhere.json"}
        with patch.dict(os.environ, env, clear=True):
            settings = BridgeSettings()
        assert not hasattr(settings, "mcp_config_path")

    def test_api_gateway_url_default(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            settings = BridgeSettings()
        assert settings.api_gateway_url == "http://localhost:8000"
