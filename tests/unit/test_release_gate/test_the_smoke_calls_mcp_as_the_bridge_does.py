"""The gate's legs call MCP the way the interactive bridge does, and aim at the stand BASE names.

`scripts/internal/smoke-mcp-lib.sh` is shared by leg 16d (the tool contract) and leg 16v (an entry
read over MCP counts as held). For 16v the session header is the whole point: the ledger ties an
MCP read to the hook's session only through `X-AI-Council-Session-ID` (ADR-090), so a helper that
dropped it would make the cell fail as if the product had — or, worse, pass a control for the
wrong reason. Here the real helper runs against a stub that records what arrived.
"""

from __future__ import annotations

import http.server
import json
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[3] / "scripts" / "internal" / "smoke-mcp-lib.sh"

SEEN: list[dict[str, object]] = []
STATUS = {"code": 200}


class _Mcp(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        if STATUS["code"] != 200:
            self.send_response(STATUS["code"])
            self.end_headers()
            self.wfile.write(b'{"detail":"refused"}')
            return
        answer = {"jsonrpc": "2.0", "id": 1,
                  "result": {"content": [{"type": "text", "text": "<knowledge_entry fqn=\"p::x\"/>"}]}}
        payload = f"event: message\ndata: {json.dumps(answer)}\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Silence the stub's access log."""


@pytest.fixture
def mcp() -> Iterator[str]:
    SEEN.clear()
    STATUS["code"] = 200
    server = http.server.HTTPServer(("127.0.0.1", 0), _Mcp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/mcp"
    finally:
        server.shutdown()
        server.server_close()


def _bash(script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — fixed argv
        ["bash", "-c", f"set -euo pipefail; source {LIB}; {script}"],  # noqa: S607
        capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
    )


def test_a_call_carries_the_bridge_s_session_and_prints_the_tool_s_text(mcp: str) -> None:
    done = _bash(f"smoke_mcp_call {mcp} tok-1 sess-1 get_knowledge '{{\"fqn\":\"knowledge/note/x\"}}'")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == '<knowledge_entry fqn="p::x"/>'
    (call,) = SEEN
    headers, body = call["headers"], call["body"]
    assert isinstance(headers, dict) and isinstance(body, dict)
    assert headers["x-ai-council-session-id"] == "sess-1"
    assert headers["authorization"] == "Bearer tok-1"
    assert (headers["mcp-method"], headers["mcp-name"]) == ("tools/call", "get_knowledge")
    assert body["params"]["name"] == "get_knowledge"
    assert body["params"]["arguments"] == {"fqn": "knowledge/note/x"}


def test_no_session_sends_no_session_header(mcp: str) -> None:
    """Control: the header comes from the argument, not from the helper's own invention."""
    assert _bash(f"smoke_mcp_call {mcp} tok-1 '' list_projects '{{}}'").returncode == 0
    (call,) = SEEN
    headers = call["headers"]
    assert isinstance(headers, dict) and "x-ai-council-session-id" not in headers


def test_a_refusal_is_named_and_an_unreachable_server_prints_nothing(mcp: str) -> None:
    STATUS["code"] = 401
    refused = _bash(f"smoke_mcp_call {mcp} tok-1 sess-1 get_knowledge '{{}}'")
    assert refused.returncode == 0 and refused.stdout.startswith("HTTP 401:"), refused.stdout
    gone = _bash("smoke_mcp_call http://127.0.0.1:9/mcp tok-1 sess-1 get_knowledge '{}'")
    assert gone.returncode == 0, "a leg helper must never end the gate under set -e"
    assert gone.stdout == ""


@pytest.mark.parametrize(("env", "expected"), [
    ({"SMOKE_MCP_URL": "http://mcp.example:9000/mcp/", "BASE": "http://remote:8000"},
     "http://mcp.example:9000/mcp"),
    ({"BASE": "http://localhost:8000"}, "http://localhost:8090/mcp"),
    ({"BASE": "http://127.0.0.1:8000"}, "http://localhost:8090/mcp"),
    ({"BASE": "http://council.example:8000"}, ""),
])
def test_the_endpoint_is_the_stand_base_names_or_none(env: dict[str, str], expected: str) -> None:
    done = _bash("smoke_mcp_url", env)
    assert done.returncode == 0 and done.stdout == expected
