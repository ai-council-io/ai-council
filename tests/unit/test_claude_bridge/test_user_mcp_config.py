"""Tests for per-dialog-user MCP config rendering (RBAC scoping fix).

The bug: the host bridge spawned claude against the ambient ~/.claude.json
ai-council server carrying a shared ``aic_`` admin key, so every user's AI Chat
was attributed to the admin and the gateway's RBAC exposed ALL projects. The fix
renders a per-session config whose ai-council server carries a token minted for
the DIALOG USER (id + role + active company). These tests pin that behaviour.

The config dials the bridge's own endpoint (``mcp_server_url``) and nothing else:
the host's registration belongs to the interactive client and is never read.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit

import jwt
import pytest
import yaml
from ai_council_shared.auth import AuthInfo
from ai_council_shared.mcp_config import SESSION_ID_HEADER
from claude_bridge.config import BridgeSettings
from claude_bridge.user_mcp_config import (
    cleanup_user_mcp_config,
    config_path_for,
    mint_user_mcp_token,
    render_user_mcp_config,
    write_user_mcp_config,
)

ROOT = Path(__file__).resolve().parents[3]
_SECRET = "test-secret-that-is-long-enough-1234567890"

#: The stdio registration install-hooks writes since ADR-090. Hand-written here, so it
#: proves nothing about the installer; the gate that does is
#: test_the_chat_dials_its_own_endpoint_whatever_the_installer_registered.py.
_STDIO_REGISTRATION = {
    "type": "stdio",
    "command": "/home/u/.claude/hooks/ai-council-bin/council-hooks",
    "args": ["mcp-bridge"],
    "env": {
        "AI_COUNCIL_MCP_URL": "https://council.example/mcp",
        "AI_COUNCIL_MCP_TOKEN": "Bearer aic_shared_admin_key",
    },
}


def _settings(tmp_path: Path, **overrides: object) -> BridgeSettings:
    base: dict[str, object] = {
        "jwt_secret": _SECRET,
        "mcp_config_root": str(tmp_path / "mcp"),
    }
    base.update(overrides)
    return BridgeSettings(**base)  # type: ignore[arg-type]


def _ambient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: dict) -> None:
    cfg_dir = tmp_path / "home"
    cfg_dir.mkdir()
    (cfg_dir / ".claude.json").write_text(json.dumps({"mcpServers": {"ai-council": server}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg_dir))


def _published_mcp_port() -> int:
    """The host port compose publishes for mcp-server — on every install shape built from it."""
    compose = yaml.safe_load(
        (ROOT / "infrastructure" / "docker-compose.yml").read_text(encoding="utf-8"),
    )
    ports = compose["services"]["mcp-server"]["ports"]
    assert len(ports) == 1, f"mcp-server publishes {ports!r}; this test reads exactly one port"
    # "HOST:CONTAINER" or "IP:HOST:CONTAINER" — the host port is second from the end.
    return int(str(ports[0]).split(":")[-2])


class TestCouncilMcp:
    def test_council_mcp_is_on_by_default(self, tmp_path: Path) -> None:
        assert _settings(tmp_path).council_mcp is True

    def test_the_default_endpoint_is_the_port_compose_publishes_for_mcp_server(self) -> None:
        """The bridge runs on the Council host; its default must reach mcp-server there.

        Derived from the compose file rather than restated: a port moved in compose and
        not here would leave every chat on a default install dialling nothing.
        """
        default = urlsplit(BridgeSettings.model_fields["mcp_server_url"].default)
        assert default.hostname in ("localhost", "127.0.0.1"), default
        assert default.port == _published_mcp_port(), default
        assert default.path == "/mcp", default


class TestMintUserToken:
    def test_regular_user_token_carries_role_and_company(self, tmp_path: Path) -> None:
        # The crux of the fix: a non-admin user's MCP token is scoped to THEIR
        # id + role + active company, so the gateway RBAC hides other tenants.
        auth = AuthInfo(
            user_id="u-42", email="u@x.test", role="user", company_id="co-7",
        )
        token = mint_user_mcp_token(auth, _settings(tmp_path))
        claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
        assert claims["sub"] == "u-42"
        assert claims["role"] == "user"
        assert claims["company_id"] == "co-7"
        assert claims["type"] == "session"

    def test_admin_token_preserves_admin_role(self, tmp_path: Path) -> None:
        # An admin chatting SHOULD keep the admin bypass — the bug was every
        # user getting admin, not admins losing it.
        auth = AuthInfo(user_id="root", email="a@x", role="admin", company_id="")
        claims = jwt.decode(
            mint_user_mcp_token(auth, _settings(tmp_path)), _SECRET, algorithms=["HS256"],
        )
        assert claims["role"] == "admin"

    def test_token_ttl_honours_setting(self, tmp_path: Path) -> None:
        auth = AuthInfo(user_id="u", email="e", role="user", company_id="c")
        token = mint_user_mcp_token(auth, _settings(tmp_path, mcp_token_ttl_seconds=42))
        claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
        assert claims["exp"] - claims["iat"] == 42


def _dialled(settings: BridgeSettings) -> str:
    path = write_user_mcp_config(AuthInfo(user_id="u-1", email="e"), settings, "ws-1")
    return json.loads(Path(path).read_text())["mcpServers"]["ai-council"]["url"]


class TestEndpoint:
    """The config dials ``mcp_server_url``; a registration in ~/.claude.json is not read."""

    def test_the_config_dials_the_bridge_s_own_endpoint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
        s = _settings(tmp_path, mcp_server_url="http://localhost:9999/mcp")
        assert _dialled(s) == "http://localhost:9999/mcp"

    def test_an_http_registration_naming_another_address_is_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 2026-10-01: the registration named the PUBLIC address, and every chat MCP
        # call went out of the host through hairpin NAT and back.
        _ambient(tmp_path, monkeypatch, {"type": "http", "url": "https://council.example/mcp"})
        s = _settings(tmp_path, mcp_server_url="http://localhost:8090/mcp")
        assert _dialled(s) == "http://localhost:8090/mcp"

    def test_a_stdio_registration_naming_another_address_is_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _ambient(tmp_path, monkeypatch, _STDIO_REGISTRATION)
        s = _settings(tmp_path, mcp_server_url="http://localhost:8090/mcp")
        assert _dialled(s) == "http://localhost:8090/mcp"


class TestRenderConfig:
    def test_rendered_server_is_the_http_form(self) -> None:
        doc = render_user_mcp_config("http://gw/mcp", "tok-123", run_kind="chat")
        entry = doc["mcpServers"]["ai-council"]
        assert entry["type"] == "http"
        assert entry["url"] == "http://gw/mcp"
        assert entry["headers"]["Authorization"] == "Bearer tok-123"
        assert entry["headers"]["X-AI-Council-Run-Kind"] == "chat"


class TestWriteAndCleanup:
    def test_write_produces_valid_per_user_config(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
        s = _settings(tmp_path, mcp_server_url="http://gw/mcp")
        auth = AuthInfo(user_id="u-1", email="e", role="user", company_id="co-1")

        path = write_user_mcp_config(auth, s, "ws-1")

        assert path == str(config_path_for(s, "u-1", "ws-1"))
        doc = json.loads(Path(path).read_text())
        header = doc["mcpServers"]["ai-council"]["headers"]["Authorization"]
        token = header.removeprefix("Bearer ")
        claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
        assert claims["sub"] == "u-1"
        assert claims["company_id"] == "co-1"

    def test_a_stdio_registration_still_yields_a_launchable_http_config(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """What the chat is spawned with on a host whose hooks registered the stdio bridge.

        Not the bridge: the chat names its own session in a header it sets itself, so it
        talks to the server directly, at the bridge's own endpoint. And never the shared
        admin key the registration hands the bridge in its environment.
        """
        _ambient(tmp_path, monkeypatch, _STDIO_REGISTRATION)
        s = _settings(tmp_path, mcp_server_url="http://localhost:8090/mcp")
        auth = AuthInfo(user_id="u-1", email="e", role="user", company_id="co-1")

        path = write_user_mcp_config(auth, s, "ws-1")

        entry = json.loads(Path(path).read_text())["mcpServers"]["ai-council"]
        assert entry["type"] == "http", entry
        assert "command" not in entry, entry
        assert entry["url"] == "http://localhost:8090/mcp"
        assert entry["headers"][SESSION_ID_HEADER] == "ws-1"
        assert "aic_shared_admin_key" not in json.dumps(entry)

    def test_written_file_is_not_world_readable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
        s = _settings(tmp_path)
        path = write_user_mcp_config(AuthInfo(user_id="u", email="e"), s, "ws")
        mode = stat.S_IMODE(os.stat(path).st_mode)
        assert mode & 0o077 == 0  # no group/other bits — it holds a bearer token

    def test_rewrite_refreshes_token_at_same_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Re-minting before each turn must overwrite the same file (stable path).
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
        s = _settings(tmp_path)
        auth = AuthInfo(user_id="u", email="e", role="user", company_id="c")
        p1 = write_user_mcp_config(auth, s, "ws")
        p2 = write_user_mcp_config(auth, s, "ws")
        assert p1 == p2

    def test_cleanup_removes_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
        s = _settings(tmp_path)
        path = write_user_mcp_config(AuthInfo(user_id="u", email="e"), s, "ws")
        assert Path(path).exists()
        cleanup_user_mcp_config(s, "u", "ws")
        assert not Path(path).exists()

    def test_cleanup_missing_file_is_noop(self, tmp_path: Path) -> None:
        # Must not raise when there's nothing to remove.
        cleanup_user_mcp_config(_settings(tmp_path), "nobody", "ws")

    def test_write_returns_empty_on_io_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A write failure degrades to no-MCP for the turn rather than crashing.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
        s = _settings(tmp_path)

        def _boom(*_a: object, **_k: object) -> int:
            raise OSError("disk full")

        monkeypatch.setattr(os, "open", _boom)
        assert write_user_mcp_config(AuthInfo(user_id="u", email="e"), s, "ws") == ""
