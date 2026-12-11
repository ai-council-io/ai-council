"""The chat's MCP config dials the bridge's own endpoint, whatever the installer registered.

The ``ai-council`` registration in ``~/.claude.json`` is written by ``install-hooks.sh`` for
the INTERACTIVE developer client, and it names the address that client can reach — on a
Council host usually the public one, through the reverse proxy. The chat bridge used to read
it as data, twice with the same result: no Council tools in AI Chat.

* 2026-09-13: the installer switched to the stdio form (ADR-090); the bridge copied its
  ``type`` and spawned every chat with a stdio server that had no command.
* 2026-10-01: the bridge took its URL — ``https://council.example.com/mcp`` — so every chat
  MCP call left the Council host and came back through hairpin NAT and the external proxy.
  When that hairpin degraded (TLS 5 s), the CLI's ``tools/list`` timed out at 30 s and the
  chat had no tools, while host jobs dialling ``localhost:8090`` connected in 0.15 s.

So the bridge no longer reads the registration at all. The registration is still produced
by the REAL installer here, once for each form it can write, because the property is "no
form of it reaches the chat's config" — a registration typed by the test's author would
prove that only for the forms the author knew.

Two known answers keep this from passing vacuously: each case first asserts that the
installer registered the form it is named after, and that the registration names an
address different from the bridge's own — otherwise "the config does not carry the
registered address" would hold for a bridge that still read it.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from ai_council_shared.auth import AuthInfo
from ai_council_shared.mcp_config import SERVER_NAME, SESSION_ID_HEADER
from claude_bridge.config import BridgeSettings
from claude_bridge.user_mcp_config import write_user_mcp_config

from tests.council_hooks_program import link_checkout

_SECRET = "test-secret-that-is-long-enough-1234567890"
#: The bridge's own endpoint in this test — an address no registration names.
_BRIDGE_ENDPOINT = "http://127.0.0.1:9/the-bridge-s-own-endpoint"

#: Every transport the installer can register. ``stdio`` is its default, reached with the
#: variable unset — which is how production gets it.
_TRANSPORTS = ("stdio", "http")


@pytest.fixture(scope="module")
def fake_mcp() -> Iterator[str]:
    """Answers the installer's bridge probe, so the stdio form really gets registered."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's contract
            self.rfile.read(int(self.headers.get("content-length") or 0))
            body = json.dumps(
                {"jsonrpc": "2.0", "id": 0, "result": {"protocolVersion": "2025-11-25"}},
            ).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/mcp"
    server.shutdown()


def _registered_address(entry: dict[str, object]) -> str:
    """The address a registration names, in either form the installer writes."""
    if entry.get("type") == "stdio":
        env = entry.get("env")
        return str(env.get("AI_COUNCIL_MCP_URL", "")) if isinstance(env, dict) else ""
    return str(entry.get("url", ""))


@pytest.fixture(scope="module", params=_TRANSPORTS)
def installed(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    fake_mcp: str,
) -> tuple[str, Path]:
    """``(transport, HOME)`` after the real installer ran in link mode into a throwaway HOME."""
    transport: str = request.param
    base = tmp_path_factory.mktemp(f"install-{transport}")
    # A copy, because link mode writes slash-command links into its own checkout; the stand-in
    # `cargo` gives it this tree's hook program, which serves the stdio bridge.
    checkout, cargo_bin = link_checkout(base)
    home = base / "home"
    home.mkdir()

    env = {
        k: v for k, v in os.environ.items()
        if k not in ("AI_COUNCIL_MCP_TRANSPORT", "AI_COUNCIL_API_TOKEN", "CLAUDE_CONFIG_DIR")
    }
    env.update(HOME=str(home), AI_COUNCIL_MCP_URL=fake_mcp, PATH=f"{cargo_bin}:{env.get('PATH', '')}")
    if transport != "stdio":
        env["AI_COUNCIL_MCP_TRANSPORT"] = transport

    result = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(checkout / "scripts" / "install-hooks.sh")],  # noqa: S607
        capture_output=True, text=True, check=False, cwd=str(checkout), env=env, timeout=300,
    )
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"

    entry = json.loads((home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"][SERVER_NAME]
    assert entry.get("type") == transport, (
        f"asked the installer for the {transport} form and it registered {entry.get('type')!r}; "
        f"this case would be testing a different registration than it is named after.\n"
        f"{result.stderr}"
    )
    assert _registered_address(entry) == fake_mcp, (
        f"the {transport} registration names {_registered_address(entry)!r}, not the address "
        f"the installer was given; this case could not tell a bridge that reads it from one "
        f"that does not"
    )
    return transport, home


def _render(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    # The bridge runs as the user the hooks were installed for, and ~/.claude.json is theirs.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    settings = BridgeSettings(
        jwt_secret=_SECRET,
        mcp_config_root=str(tmp_path / "mcp"),
        mcp_server_url=_BRIDGE_ENDPOINT,
    )
    auth = AuthInfo(user_id="u-1", email="u@example.test", role="user", company_id="co-1")
    path = write_user_mcp_config(auth, settings, "ws-gate")
    assert path, "the bridge wrote no MCP config at all"
    return json.loads(Path(path).read_text(encoding="utf-8"))["mcpServers"][SERVER_NAME]


def test_the_chat_dials_the_bridge_s_endpoint_on_every_registration_the_installer_writes(
    installed: tuple[str, Path],
    fake_mcp: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, home = installed

    server = _render(home, tmp_path, monkeypatch)

    assert server.get("url") == _BRIDGE_ENDPOINT, (
        f"on the {transport} registration the chat would dial {server.get('url')!r}; the "
        f"registration names {fake_mcp}, and the bridge's own endpoint is {_BRIDGE_ENDPOINT}. "
        "A registration belongs to the interactive client and names the address IT can "
        "reach — for a chat on the Council host that is the long way round."
    )
    assert server.get("type") == "http" and "command" not in server, (
        f"on the {transport} registration the chat would be spawned with {server!r}. "
        "The CLI starts a stdio server only from a command, and --strict-mcp-config "
        "leaves nothing else: the assistant would have no Council tools."
    )
    headers = server["headers"]
    assert isinstance(headers, dict)
    assert str(headers["Authorization"]).startswith("Bearer ")
    assert headers[SESSION_ID_HEADER] == "ws-gate"


def test_the_chat_dials_the_bridge_s_endpoint_on_a_host_with_no_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: a host nobody installed hooks on gets the same config."""
    home = tmp_path / "home"
    home.mkdir()

    server = _render(home, tmp_path, monkeypatch)

    assert server.get("url") == _BRIDGE_ENDPOINT
    assert server.get("type") == "http"
