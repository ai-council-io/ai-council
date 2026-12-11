"""Tests for ``~/.gemini/settings.json`` generator (T7.4.e, ADR-026 §5).

Mirrors the shape of ``test_codex_config.py`` (T7.3.e for Codex).
Pure-builder tests assert dict structure; IO-wrapper tests use
``tmp_path`` to write + read back via stdlib ``json``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from claude_bridge.gemini_settings import (
    GeminiMcpServerHttp,
    GeminiMcpServerStdio,
    build_gemini_settings_json,
    write_gemini_settings_file,
)

# -------------------------------------------------------------------------
# Pure builder tests
# -------------------------------------------------------------------------


class TestBuildGeminiSettingsJson:
    def test_minimal_no_mcp(self) -> None:
        data = build_gemini_settings_json(model="gemini-2.5-pro", mcp_servers=[])
        assert data["model"] == "gemini-2.5-pro"
        # Empty mcpServers should still appear so callers can see the
        # generator wrote a valid (if empty) MCP block — uniform shape.
        assert data["mcpServers"] == {}

    def test_emits_one_stdio_mcp_server(self) -> None:
        data = build_gemini_settings_json(
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerStdio(
                    name="ai-council",
                    command="/usr/local/bin/ai-council-mcp",
                    args=("--port", "8080"),
                ),
            ],
        )
        srv = data["mcpServers"]["ai-council"]
        assert srv["command"] == "/usr/local/bin/ai-council-mcp"
        assert srv["args"] == ["--port", "8080"]

    def test_stdio_with_env_and_cwd(self) -> None:
        data = build_gemini_settings_json(
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerStdio(
                    name="ai-council",
                    command="ai-council-mcp",
                    args=(),
                    env={"AI_COUNCIL_TOKEN": "secret"},
                    cwd="/opt/mcp",
                ),
            ],
        )
        srv = data["mcpServers"]["ai-council"]
        assert srv["env"] == {"AI_COUNCIL_TOKEN": "secret"}
        assert srv["cwd"] == "/opt/mcp"

    def test_stdio_omits_optional_fields_when_unset(self) -> None:
        # Keep the JSON terse — don't emit `env: {}` or `cwd: ""` keys
        # when caller didn't supply them. Cleaner diffs, less ambiguity.
        data = build_gemini_settings_json(
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerStdio(name="x", command="/bin/x", args=()),
            ],
        )
        srv = data["mcpServers"]["x"]
        assert "env" not in srv
        assert "cwd" not in srv

    def test_emits_http_mcp_server(self) -> None:
        # gemini-cli's settings.json uses `httpUrl` for HTTP MCP servers
        # (precedence: httpUrl > url > command per official docs).
        data = build_gemini_settings_json(
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerHttp(
                    name="ai-council",
                    url="http://localhost:8090/mcp",
                ),
            ],
        )
        srv = data["mcpServers"]["ai-council"]
        assert srv["httpUrl"] == "http://localhost:8090/mcp"
        # Stdio fields must NOT leak in.
        assert "command" not in srv
        assert "args" not in srv

    def test_http_with_headers(self) -> None:
        data = build_gemini_settings_json(
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerHttp(
                    name="ai-council",
                    url="http://localhost:8090/mcp",
                    headers={"Authorization": "Bearer $TOKEN"},
                ),
            ],
        )
        srv = data["mcpServers"]["ai-council"]
        assert srv["headers"] == {"Authorization": "Bearer $TOKEN"}

    def test_emits_multiple_mcp_servers(self) -> None:
        data = build_gemini_settings_json(
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerStdio(name="local", command="/bin/foo", args=()),
                GeminiMcpServerHttp(name="remote", url="https://example/mcp"),
            ],
        )
        servers = data["mcpServers"]
        assert "local" in servers
        assert "remote" in servers

    def test_empty_model_rejected(self) -> None:
        with pytest.raises(ValueError, match="model"):
            build_gemini_settings_json(model="", mcp_servers=[])

    def test_duplicate_mcp_server_names_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate"):
            build_gemini_settings_json(
                model="gemini-2.5-pro",
                mcp_servers=[
                    GeminiMcpServerStdio(name="x", command="/bin/a", args=()),
                    GeminiMcpServerStdio(name="x", command="/bin/b", args=()),
                ],
            )

    def test_underscore_in_server_name_rejected(self) -> None:
        # Per gemini-cli docs: server aliases with underscores trigger
        # silent security-policy parsing failures (the engine splits on
        # the first underscore after `mcp_` prefix). Surface the issue
        # at config-generation time, loudly.
        with pytest.raises(ValueError, match="underscore"):
            build_gemini_settings_json(
                model="gemini-2.5-pro",
                mcp_servers=[
                    GeminiMcpServerStdio(name="ai_council", command="/bin/x", args=()),
                ],
            )

    def test_underscore_rejected_for_http_too(self) -> None:
        with pytest.raises(ValueError, match="underscore"):
            build_gemini_settings_json(
                model="gemini-2.5-pro",
                mcp_servers=[
                    GeminiMcpServerHttp(name="ai_council", url="http://x"),
                ],
            )

    def test_empty_url_rejected(self) -> None:
        with pytest.raises(ValueError, match="url"):
            build_gemini_settings_json(
                model="gemini-2.5-pro",
                mcp_servers=[GeminiMcpServerHttp(name="ai-council", url="")],
            )

    def test_empty_command_rejected(self) -> None:
        with pytest.raises(ValueError, match="command"):
            build_gemini_settings_json(
                model="gemini-2.5-pro",
                mcp_servers=[
                    GeminiMcpServerStdio(name="ai-council", command="", args=()),
                ],
            )


# -------------------------------------------------------------------------
# IO wrapper tests
# -------------------------------------------------------------------------


class TestWriteGeminiSettingsFile:
    def test_writes_settings_json_in_config_dir(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "gemini_home"
        result = write_gemini_settings_file(
            config_dir=config_dir,
            model="gemini-2.5-pro",
            mcp_servers=[],
        )
        assert result == (config_dir / "settings.json").resolve()
        assert result.exists()

    def test_creates_config_dir_if_missing(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "deeply" / "nested" / "gemini"
        write_gemini_settings_file(
            config_dir=config_dir,
            model="gemini-2.5-pro",
            mcp_servers=[],
        )
        assert config_dir.is_dir()

    def test_overwrites_existing_file(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "gemini"
        config_dir.mkdir()
        existing = config_dir / "settings.json"
        existing.write_text('{"model": "stale"}\n')

        write_gemini_settings_file(
            config_dir=config_dir,
            model="gemini-2.5-pro",
            mcp_servers=[],
        )

        data = json.loads(existing.read_text(encoding="utf-8"))
        assert data["model"] == "gemini-2.5-pro"

    def test_content_is_valid_json_with_trailing_newline(
        self, tmp_path: Path,
    ) -> None:
        config_dir = tmp_path / "gemini"
        path = write_gemini_settings_file(
            config_dir=config_dir,
            model="gemini-2.5-pro",
            mcp_servers=[
                GeminiMcpServerStdio(name="x", command="/bin/x", args=()),
            ],
        )
        text = path.read_text(encoding="utf-8")
        assert text.endswith("\n")
        # Round-trip via stdlib json.
        parsed = json.loads(text)
        assert parsed["mcpServers"]["x"]["command"] == "/bin/x"

    def test_returns_absolute_path(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "rel"
        path = write_gemini_settings_file(
            config_dir=config_dir,
            model="gemini-2.5-pro",
            mcp_servers=[],
        )
        assert path.is_absolute()
