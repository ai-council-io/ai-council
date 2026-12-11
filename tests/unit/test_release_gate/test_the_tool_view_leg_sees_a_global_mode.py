"""The tool-view leg (16ze) sees a mode that leaks between sessions, and reddens exactly what broke.

The leg opens two MCP sessions on a running server, switches one to `review`, and asks both what
they see (ADR-192). Here it runs — the real file, `source`d under the smoke's own
`set -euo pipefail` — twice over:

* against THE REAL SERVER over real HTTP: the actual `mcp_server.server` started under uvicorn in a
  subprocess, profile `dev`, telemetry off. That is the control, and it is also the one place a
  unit run reaches the streamable HTTP transport: the in-process test
  (`test_one_session_mode_never_reaches_another.py`) speaks to the server over memory streams, so
  only this run shows that the list-changed notification rides the SSE answer to the POST.
* against a stub broken one way at a time, each scenario asserting that its marker fails AND that
  its neighbours do not — red from an adjacent guard reads identically:

      the mode applied to every session (the production defect)   FAIL tool-view[isolated]
      the switch ignored — nothing narrowed, nothing to isolate    FAIL tool-view[isolated]
      listChanged declared false                                   FAIL tool-view[notified]
      no notification in the answer to the switch                  FAIL tool-view[notified]
      the refusal says "Unknown tool"                              FAIL tool-view[refusal-named]
      nothing listening                                            FAIL tool-view[isolated]; rest NOT judged
      a remote gate with no SMOKE_MCP_URL                          a declared skip
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "tool-view-leg.sh"

_READS = ["get_knowledge", "list_knowledge", "switch_mode"]
_WRITES = ["store_knowledge", "update_knowledge"]


@dataclass
class _ViewStub:
    """An MCP endpoint whose mode handling a test breaks one way at a time."""

    scope: str = "session"  # "session" | "global" | "ignored"
    declares_list_changed: bool = True
    notifies: bool = True
    names_the_mode: bool = True
    narrowed: set[str] = field(default_factory=set)  # session ids in review
    global_review: bool = False
    deleted: list[str] = field(default_factory=list)
    sessions: int = 0

    def in_review(self, sid: str) -> bool:
        if self.scope == "global":
            return self.global_review
        return sid in self.narrowed

    def listing(self, sid: str) -> list[dict[str, Any]]:
        names = _READS if self.in_review(sid) else _READS + _WRITES
        return [{"name": name, "inputSchema": {"type": "object"}} for name in names]

    def switch(self, sid: str, modes: list[str]) -> None:
        review = "review" in modes
        if self.scope == "ignored":
            return
        if self.scope == "global":
            self.global_review = review
        elif review:
            self.narrowed.add(sid)
        else:
            self.narrowed.discard(sid)


def _handler(stub: _ViewStub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, messages: list[dict[str, Any]], sid: str) -> None:
            data = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in messages).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Mcp-Session-Id", sid)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self) -> None:
            stub.deleted.append(self.headers.get("Mcp-Session-Id") or "")
            self.send_response(200)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            method = str(body.get("method", ""))
            sid = self.headers.get("Mcp-Session-Id") or ""
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            reply: list[dict[str, Any]] = []
            if method == "initialize":
                stub.sessions += 1
                sid = f"stub-{stub.sessions}"
                result: dict[str, Any] = {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {"tools": {"listChanged": stub.declares_list_changed}},
                    "serverInfo": {"name": "stub", "version": "0"},
                }
            elif method == "tools/list":
                result = {"tools": stub.listing(sid)}
            else:
                params = body.get("params") or {}
                tool = params.get("name")
                if tool == "switch_mode":
                    stub.switch(sid, list((params.get("arguments") or {}).get("modes") or []))
                    if stub.notifies:
                        reply.append({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
                    result = {"content": [{"type": "text", "text": "Changed THIS session only"}]}
                elif stub.in_review(sid):
                    text = (
                        f"'{tool}' is hidden in THIS session by mode 'review'; call switch_mode(modes=[])"
                        if stub.names_the_mode else f"Unknown tool: {tool}"
                    )
                    result = {"content": [{"type": "text", "text": text}], "isError": True}
                else:
                    result = {"content": [{"type": "text", "text": "stored"}]}
            reply.append({"jsonrpc": "2.0", "id": body.get("id"), "result": result})
            self._send(reply, sid)

    return Handler


@pytest.fixture
def stub() -> Iterator[tuple[_ViewStub, str]]:
    state = _ViewStub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}/mcp"
    server.shutdown()
    server.server_close()


def _run(*, url: str | None, base: str = "http://localhost:8000") -> str:
    """Source the real leg under the smoke's own shell options; return what it printed."""
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE={base}
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        source {LEG}
        tool_view_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {key: value for key, value in os.environ.items() if key != "SMOKE_MCP_URL"}
    if url is not None:
        environment["SMOKE_MCP_URL"] = url
    done = subprocess.run(
        ["bash", "-c", driver], capture_output=True, text=True, env=environment,
        check=False, timeout=120,
    )
    assert done.returncode == 0, f"the leg ended the gate:\n{done.stdout}\n{done.stderr}"
    return done.stdout


_REAL_SERVER = """
import sys, uvicorn
import mcp_server.server as s
s._init_mode_manager()
app = s.mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


@pytest.fixture(scope="module")
def real_server() -> Iterator[str]:
    port = free_port()
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "dev",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        "AI_COUNCIL_API_TOKEN": "",
    }
    process = subprocess.Popen(
        [sys.executable, "-c", _REAL_SERVER, str(port)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/live", timeout=2):  # noqa: S310
                    break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    output = process.stdout.read() if process.stdout else ""
                    pytest.fail(f"the real mcp-server did not come up:\n{output[-3000:]}")
                time.sleep(0.2)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()


def test_the_real_server_over_http_passes_every_marker(real_server: str) -> None:
    """The control — and the only unit run over the real streamable HTTP transport."""
    out = _run(url=real_server)
    assert "PASS  tool-view[isolated]" in out, out
    assert "PASS  tool-view[notified]" in out, out
    assert "PASS  tool-view[refusal-named]" in out, out
    assert "TOTALS pass=3 fail=0" in out, out
    assert "cleanup: reset, closed, closed" in out, out


def test_the_stub_as_the_server_behaves_passes(stub: tuple[_ViewStub, str]) -> None:
    """The stub's own control: every red below must come from the one thing each breaks."""
    state, url = stub
    out = _run(url=url)
    assert "TOTALS pass=3 fail=0" in out, out
    assert state.narrowed == set(), "the leg reset the switching session"
    assert len(state.deleted) == 2, "the leg closed both sessions"


def test_a_mode_applied_to_every_session_fails_isolation_only(stub: tuple[_ViewStub, str]) -> None:
    state, url = stub
    state.scope = "global"
    out = _run(url=url)
    assert "FAIL  tool-view[isolated]: session B lost 2 tool(s)" in out, out
    assert "PASS  tool-view[notified]" in out, out
    assert "PASS  tool-view[refusal-named]" in out, out
    assert state.global_review is False, "the reset gave everyone their tools back"


def test_a_switch_that_narrows_nothing_cannot_pass_isolation(stub: tuple[_ViewStub, str]) -> None:
    """Without this, a server that ignored switch_mode would pass `isolated` — B kept its tools."""
    state, url = stub
    state.scope = "ignored"
    out = _run(url=url)
    assert "FAIL  tool-view[isolated]: the switching session still lists store_knowledge" in out, out
    assert "tool-view[refusal-named] not judged" in out, out
    assert "TOTALS pass=1 fail=1" in out, out


def test_a_server_that_declares_no_list_changes_fails_notified(stub: tuple[_ViewStub, str]) -> None:
    state, url = stub
    state.declares_list_changed = False
    out = _run(url=url)
    assert "FAIL  tool-view[notified]: initialize declares tools.listChanged=false" in out, out
    assert "PASS  tool-view[isolated]" in out, out
    assert "PASS  tool-view[refusal-named]" in out, out


def test_a_switch_answered_without_the_notification_fails_notified(stub: tuple[_ViewStub, str]) -> None:
    state, url = stub
    state.notifies = False
    out = _run(url=url)
    assert "FAIL  tool-view[notified]: the answer to switch_mode carried no notifications" in out, out
    assert "PASS  tool-view[isolated]" in out, out


def test_an_unknown_tool_refusal_fails_refusal_named(stub: tuple[_ViewStub, str]) -> None:
    state, url = stub
    state.names_the_mode = False
    out = _run(url=url)
    assert "FAIL  tool-view[refusal-named]: refusal does not name the mode" in out, out
    assert "PASS  tool-view[isolated]" in out, out
    assert "PASS  tool-view[notified]" in out, out


def test_nothing_listening_fails_once_and_judges_nothing_else() -> None:
    out = _run(url=f"http://127.0.0.1:{free_port()}/mcp")
    assert "FAIL  tool-view[isolated]: the two-session dialogue" in out, out
    assert "NOT judged" in out, out
    assert "TOTALS pass=0 fail=1" in out, out


def test_a_remote_gate_without_an_mcp_url_declares_its_skip() -> None:
    out = _run(url=None, base="https://council.example.com")
    assert "WARN  tool view leg skipped" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
