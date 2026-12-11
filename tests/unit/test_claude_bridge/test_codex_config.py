"""Tests for ``~/.codex/config.toml`` generator (T7.3.e, ADR-026 §5).

Mirrors the shape of ``test_task_settings.py`` (T7.2.c for Claude):
pure-builder tests + IO-wrapper tests, separated.

The generated TOML is parsed back via stdlib ``tomllib`` so tests
assert structure rather than exact byte output — this leaves the
hand-crafted serialiser free to evolve formatting (whitespace, key
ordering) without breaking the contract.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from claude_bridge.codex_config import (
    CodexMcpServerHttp,
    CodexMcpServerStdio,
    build_codex_config_toml,
    write_codex_config_file,
)

# -------------------------------------------------------------------------
# Pure builder tests
# -------------------------------------------------------------------------


class TestBuildCodexConfigToml:
    def test_minimal_no_mcp_no_base_url(self) -> None:
        toml_text = build_codex_config_toml(
            model="gpt-5",
            mcp_servers=[],
        )
        data = tomllib.loads(toml_text)
        assert data["model"] == "gpt-5"
        # Default provider is built-in `openai` — no `[model_providers.*]`
        # section emitted, no override.
        assert data["model_provider"] == "openai"
        assert "model_providers" not in data
        assert "mcp_servers" not in data

    def test_emits_one_stdio_mcp_server(self) -> None:
        toml_text = build_codex_config_toml(
            model="gpt-5",
            mcp_servers=[
                CodexMcpServerStdio(
                    name="ai-council",
                    command="/usr/local/bin/ai-council-mcp",
                    args=("--port", "8080"),
                ),
            ],
        )
        data = tomllib.loads(toml_text)
        servers = data["mcp_servers"]
        assert "ai-council" in servers
        srv = servers["ai-council"]
        assert srv["command"] == "/usr/local/bin/ai-council-mcp"
        assert srv["args"] == ["--port", "8080"]

    def test_emits_stdio_mcp_server_with_env(self) -> None:
        toml_text = build_codex_config_toml(
            model="gpt-5",
            mcp_servers=[
                CodexMcpServerStdio(
                    name="ai-council",
                    command="ai-council-mcp",
                    args=(),
                    env={"AI_COUNCIL_TOKEN": "secret", "LOG_LEVEL": "debug"},
                ),
            ],
        )
        data = tomllib.loads(toml_text)
        srv = data["mcp_servers"]["ai-council"]
        assert srv["env"] == {"AI_COUNCIL_TOKEN": "secret", "LOG_LEVEL": "debug"}

    def test_emits_http_mcp_server(self) -> None:
        toml_text = build_codex_config_toml(
            model="gpt-5",
            mcp_servers=[
                CodexMcpServerHttp(
                    name="ai-council",
                    url="http://localhost:8090/mcp",
                ),
            ],
        )
        data = tomllib.loads(toml_text)
        srv = data["mcp_servers"]["ai-council"]
        assert srv["url"] == "http://localhost:8090/mcp"
        # HTTP servers MUST NOT carry stdio fields — keeps the schema
        # readable and matches Codex's discriminated-union expectation.
        assert "command" not in srv

    def test_emits_multiple_mcp_servers(self) -> None:
        toml_text = build_codex_config_toml(
            model="gpt-5",
            mcp_servers=[
                CodexMcpServerStdio(name="local-tool", command="/bin/foo", args=()),
                CodexMcpServerHttp(name="remote-tool", url="https://example/mcp"),
            ],
        )
        data = tomllib.loads(toml_text)
        servers = data["mcp_servers"]
        assert "local-tool" in servers
        assert "remote-tool" in servers

    def test_base_url_overrides_provider(self) -> None:
        # Codex spec note: built-in providers `openai`/`ollama`/`lmstudio`
        # are reserved — override goes through a custom provider name.
        # The builder synthesizes one named ``custom_local``.
        toml_text = build_codex_config_toml(
            model="llama-3",
            mcp_servers=[],
            base_url="http://localhost:11434/v1",
        )
        data = tomllib.loads(toml_text)
        assert data["model"] == "llama-3"
        assert data["model_provider"] == "custom_local"
        provider = data["model_providers"]["custom_local"]
        assert provider["base_url"] == "http://localhost:11434/v1"
        assert provider["wire_api"] == "responses"
        # Custom provider must declare an env_key so Codex knows where
        # to read the API key from. Default to OPENAI_API_KEY (most
        # OpenAI-compat endpoints accept it as bearer).
        assert provider["env_key"] == "OPENAI_API_KEY"

    def test_custom_env_key(self) -> None:
        toml_text = build_codex_config_toml(
            model="llama-3",
            mcp_servers=[],
            base_url="http://localhost:11434/v1",
            env_key="OLLAMA_API_KEY",
        )
        data = tomllib.loads(toml_text)
        provider = data["model_providers"]["custom_local"]
        assert provider["env_key"] == "OLLAMA_API_KEY"

    def test_string_escaping_in_values(self) -> None:
        # Backslashes and quotes must escape correctly so the round-trip
        # via tomllib doesn't corrupt strings.
        toml_text = build_codex_config_toml(
            model='gpt-5 "preview"',
            mcp_servers=[
                CodexMcpServerStdio(
                    name="weird",
                    command=r"C:\path\to\bin",
                    args=('--quote="x"',),
                ),
            ],
        )
        data = tomllib.loads(toml_text)
        assert data["model"] == 'gpt-5 "preview"'
        srv = data["mcp_servers"]["weird"]
        assert srv["command"] == r"C:\path\to\bin"
        assert srv["args"] == ['--quote="x"']

    def test_empty_model_rejected(self) -> None:
        with pytest.raises(ValueError, match="model"):
            build_codex_config_toml(model="", mcp_servers=[])

    def test_empty_base_url_rejected(self) -> None:
        # An empty string would silently produce broken TOML (`base_url = ""`)
        # that Codex rejects at runtime; reject upfront.
        with pytest.raises(ValueError, match="base_url"):
            build_codex_config_toml(
                model="gpt-5",
                mcp_servers=[],
                base_url="",
            )

    def test_empty_env_key_rejected_when_base_url_set(self) -> None:
        with pytest.raises(ValueError, match="env_key"):
            build_codex_config_toml(
                model="gpt-5",
                mcp_servers=[],
                base_url="http://localhost:11434/v1",
                env_key="",
            )

    def test_duplicate_mcp_server_names_rejected(self) -> None:
        with pytest.raises(ValueError, match="duplicate"):
            build_codex_config_toml(
                model="gpt-5",
                mcp_servers=[
                    CodexMcpServerStdio(name="x", command="/bin/a", args=()),
                    CodexMcpServerStdio(name="x", command="/bin/b", args=()),
                ],
            )

    def test_output_ends_with_newline(self) -> None:
        # POSIX-friendly + diff-friendly — matches T7.2.c convention.
        toml_text = build_codex_config_toml(model="gpt-5", mcp_servers=[])
        assert toml_text.endswith("\n")


# -------------------------------------------------------------------------
# IO wrapper tests
# -------------------------------------------------------------------------


class TestWriteCodexConfigFile:
    def test_writes_config_toml_in_config_dir(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "codex_home"
        result = write_codex_config_file(
            config_dir=config_dir,
            model="gpt-5",
            mcp_servers=[],
        )
        assert result == (config_dir / "config.toml").resolve()
        assert result.exists()

    def test_creates_config_dir_if_missing(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "deeply" / "nested" / "codex"
        write_codex_config_file(
            config_dir=config_dir,
            model="gpt-5",
            mcp_servers=[],
        )
        assert config_dir.is_dir()

    def test_overwrites_existing_file(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "codex"
        config_dir.mkdir()
        existing = config_dir / "config.toml"
        existing.write_text("model = 'stale'\n")

        write_codex_config_file(
            config_dir=config_dir,
            model="gpt-5",
            mcp_servers=[],
        )

        data = tomllib.loads(existing.read_text(encoding="utf-8"))
        assert data["model"] == "gpt-5"

    def test_content_matches_builder(self, tmp_path: Path) -> None:
        config_dir = tmp_path / "codex"
        path = write_codex_config_file(
            config_dir=config_dir,
            model="gpt-5",
            mcp_servers=[
                CodexMcpServerStdio(name="x", command="/bin/x", args=()),
            ],
        )
        expected = build_codex_config_toml(
            model="gpt-5",
            mcp_servers=[
                CodexMcpServerStdio(name="x", command="/bin/x", args=()),
            ],
        )
        assert path.read_text(encoding="utf-8") == expected

    def test_returns_absolute_path(self, tmp_path: Path) -> None:
        rel = Path("./codex_relative")
        # Use chdir context via tmp_path / monkeypatch style — simpler
        # to just pass an absolute path to the function and inspect.
        config_dir = tmp_path / rel
        path = write_codex_config_file(
            config_dir=config_dir,
            model="gpt-5",
            mcp_servers=[],
        )
        assert path.is_absolute()
