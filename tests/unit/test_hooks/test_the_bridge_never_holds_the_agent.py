"""Council never holds a person's agent: while its server is down, the MCP bridge answers the client
itself within seconds, says why, and tells the client when Council's tools are back (HK-7.44).

Measured 2026-12-08 before the change (``knowledge/note/2bc662e84c644065be454e9e658b0d86``): against a
server that accepts connections and never answers, DeepSeek Harness waited 126 s and Qwen Code 37 s
for its first model request — the bridge held ``initialize`` for its 600 s silence limit, and each
client waited out its own MCP start-up limit. A refused port and a 503 were answered at once, with an
error.

Every test drives the REAL bridge (``council-hooks mcp-bridge``) as a subprocess and plays the client
line by line, against a server of this file that is silent, refuses, answers 503, or comes back.

What it does not cover: a call already sent to a server that then falls silent — it waits its silence
limit, as a long tool call must (``test_a_long_tool_call_is_not_cut_by_the_short_limit`` holds the
other side of that line).
"""
from __future__ import annotations

import json
import queue
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.free_port import free_port
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.test_mcp_bridge import bridge_command

#: The bridge's limit for anything but a tool call, shortened so the tests take seconds.
SHORT_S = "1"
#: How long a test waits for an answer the bridge must give within its short limit: the limit, the
#: knock that follows it and a margin for a loaded machine — far below the old 600 s.
PROMPT_S = 6.0
TOOLS_CHANGED = "notifications/tools/list_changed"
STAND_IN_TOOL = "council_unreachable"


def _initialize(message_id: int = 0) -> str:
    params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "probe", "version": "1"}}
    return json.dumps({"jsonrpc": "2.0", "id": message_id, "method": "initialize", "params": params})


def _request(message_id: int, method: str, params: dict | None = None) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": message_id, "method": method, "params": params or {}})


INITIALIZED = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})


class _Client:
    """The agent's side of the bridge: write a line, read what comes back, each with its arrival time."""

    def __init__(self, url: str, home: Path) -> None:
        env = {**hook_isolation_env(), "PATH": "/usr/bin:/bin", "HOME": str(home), "AI_COUNCIL_MCP_URL": url,
               "AI_COUNCIL_MCP_TOKEN": "aic_test", "AI_COUNCIL_MCP_BRIDGE_HANDSHAKE_S": SHORT_S,
               "AI_COUNCIL_SESSION_MARKER_DIR": str(home / "markers")}
        home.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(  # noqa: S603 — the bridge under test
            bridge_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, text=True)
        self.lines: queue.Queue[dict] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            if line.strip():
                self.lines.put(json.loads(line))

    def send(self, line: str) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def wait_for(self, wanted: Callable[[dict], bool], within: float) -> dict:
        deadline = time.monotonic() + within
        while (left := deadline - time.monotonic()) > 0:
            try:
                message = self.lines.get(timeout=left)
            except queue.Empty:
                break
            if wanted(message):
                return message
        raise AssertionError(f"nothing the test waited for came from the bridge within {within} s")

    def answer(self, message_id: int, within: float = PROMPT_S) -> dict:
        return self.wait_for(lambda message: message.get("id") == message_id, within)

    def close(self) -> str:
        assert self.proc.stdin and self.proc.stderr
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        return self.proc.stderr.read()


class _Council:
    """A Council that answers 503 while ``down``, and as mcp-server does once it is up."""

    def __init__(self) -> None:
        self.down = True
        self.methods: list[str] = []
        self.call_takes = 0.0

    def handler(self) -> type[BaseHTTPRequestHandler]:
        council = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
                message = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                if council.down:
                    self.send_response(503)
                    self.send_header("content-length", "0")
                    self.end_headers()
                    return
                council.methods.append(str(message.get("method")))
                if "id" not in message:
                    self.send_response(202)
                    self.end_headers()
                    return
                if message.get("method") == "tools/call":
                    time.sleep(council.call_takes)
                result: dict[str, Any] = {"ok": True}
                if message.get("method") == "tools/list":
                    result = {"tools": [{"name": "list_projects", "inputSchema": {"type": "object"}}]}
                body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("mcp-session-id", "s-1")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's own name
                return

        return Handler


@pytest.fixture
def council() -> Iterator[tuple[_Council, str]]:
    state = _Council()
    server = ThreadingHTTPServer(("127.0.0.1", 0), state.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield state, f"http://127.0.0.1:{server.server_port}/mcp"
    server.shutdown()
    server.server_close()


@pytest.fixture
def silent_url() -> Iterator[str]:
    """A port that accepts every connection and never says a word — a server whose process is up and
    whose answers are not (graph-service restarting behind it, 2026-12-08)."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(64)
    held: list[socket.socket] = []

    def accept() -> None:
        while True:
            try:
                held.append(listener.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept, daemon=True).start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
    listener.close()
    for connection in held:
        connection.close()


def _closed_url() -> str:
    """A port nobody listens on, from below the ephemeral range (``free_port``)."""
    return f"http://127.0.0.1:{free_port()}/mcp"


def _starts_without_council(client: _Client, url: str) -> None:
    """The client's start-up — initialize, initialized, tools/list — is answered within seconds, by a
    server that says it is Council, may change its tools, and lists one tool naming the cause."""
    started = time.monotonic()
    client.send(_initialize(0))
    handshake = client.answer(0)
    assert "result" in handshake, handshake
    assert handshake["result"]["serverInfo"]["name"] == "ai-council"
    assert handshake["result"]["capabilities"]["tools"]["listChanged"] is True
    client.send(INITIALIZED)
    client.send(_request(1, "tools/list"))
    tools = client.answer(1)["result"]["tools"]
    assert [tool["name"] for tool in tools] == [STAND_IN_TOOL], tools
    assert url in tools[0]["description"], "the cause names the address that did not answer"
    assert time.monotonic() - started < PROMPT_S, "the start-up took longer than the bridge's short limit allows"


def test_a_server_that_accepts_and_never_answers_does_not_hold_the_start(silent_url: str, tmp_path: Path) -> None:
    client = _Client(silent_url, tmp_path / "home")
    try:
        _starts_without_council(client, silent_url)
    finally:
        client.close()


def test_a_bridge_started_next_does_not_wait_again(silent_url: str, tmp_path: Path) -> None:
    """DeepSeek Harness asks ``server/discover`` through one bridge process and ``initialize`` through a
    second (measured 2026-12-08): each new bridge waiting its own short limit doubled the start. A
    bridge started while the machine remembers Council away answers at once, and still knocks."""
    first = _Client(silent_url, tmp_path / "home")
    try:
        _starts_without_council(first, silent_url)
    finally:
        first.close()
    second = _Client(silent_url, tmp_path / "home")
    try:
        started = time.monotonic()
        second.send(_initialize(0))
        assert "result" in second.answer(0)
        assert time.monotonic() - started < float(SHORT_S) / 2, "the second bridge waited for Council again"
    finally:
        second.close()


@pytest.mark.parametrize("state", ["closed", "503"])
def test_a_refused_or_unavailable_server_is_answered_for(
    state: str, council: tuple[_Council, str], tmp_path: Path,
) -> None:
    url = _closed_url() if state == "closed" else council[1]
    client = _Client(url, tmp_path / "home")
    try:
        _starts_without_council(client, url)
        client.send(_request(2, "tools/call", {"name": "list_projects", "arguments": {}}))
        called = client.answer(2)
        assert called["result"]["isError"] is True, called
        assert "not reachable" in called["result"]["content"][0]["text"]
    finally:
        client.close()


def test_council_s_tools_come_back_when_it_answers_again(council: tuple[_Council, str], tmp_path: Path) -> None:
    state, url = council
    client = _Client(url, tmp_path / "home")
    try:
        _starts_without_council(client, url)
        state.down = False
        client.wait_for(lambda message: message.get("method") == TOOLS_CHANGED, PROMPT_S)
        client.send(_request(3, "tools/list"))
        tools = client.answer(3)["result"]["tools"]
        assert [tool["name"] for tool in tools] == ["list_projects"], tools
        assert state.methods[0] == "initialize", (
            f"the server never shook hands with this client before its first request: {state.methods}")
    finally:
        client.close()


def test_a_long_tool_call_is_not_cut_by_the_short_limit(council: tuple[_Council, str], tmp_path: Path) -> None:
    """Control: only a tool call may run long, and the short limit must not touch it."""
    state, url = council
    state.down = False
    state.call_takes = float(SHORT_S) * 2.5
    client = _Client(url, tmp_path / "home")
    try:
        client.send(_initialize(0))
        client.answer(0)
        client.send(INITIALIZED)
        client.send(_request(1, "tools/call", {"name": "list_projects", "arguments": {}}))
        called = client.answer(1, within=PROMPT_S + state.call_takes)
        assert called.get("result") == {"ok": True}, called
    finally:
        client.close()


def test_a_server_that_refuses_with_its_own_words_is_not_said_to_be_down(tmp_path: Path) -> None:
    """Control: a server that answered — here 401 — is reachable; its refusal reaches the client as
    an error with the bridge's way back, as before, and no stand-in pretends Council is gone."""

    class Refuses(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(401)
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's own name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Refuses)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = _Client(f"http://127.0.0.1:{server.server_port}/mcp", tmp_path / "home")
    try:
        client.send(_initialize(0))
        refused = client.answer(0)
        assert "HTTP Error 401" in refused["error"]["message"], refused
        assert "AI_COUNCIL_MCP_TRANSPORT=http" in refused["error"]["message"]
    finally:
        client.close()
        server.shutdown()
        server.server_close()
