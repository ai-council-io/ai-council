"""The bridge that lets an interactive client name its own session (AF-347).

Every test here drives the REAL bridge — the hook program's ``council-hooks mcp-bridge`` (HK-3.4) —
as a subprocess against a real HTTP server. That is
deliberate: the defect being fixed lived entirely in what a client puts on the wire, and a
test that called functions in-process would have been green throughout the outage it exists
to prevent. What is asserted is what the server RECEIVED.

Mutations run against these tests, each red in the named place:

    read CLAUDE_CODE_SESSION_ID instead of the marker  -> test_a_rewritten_marker_is_picked_up_live
    fall back to the environment when no marker exists -> test_the_environment_is_never_a_session_id
    send the session header even when empty            -> test_no_marker_means_no_session_id
    return [] instead of raising on upstream failure   -> test_upstream_failure_answers_the_caller
    handle messages serially                           -> test_a_slow_call_does_not_block_a_fast_one
    write nothing when a reply ends unanswered
        -> test_a_reply_that_ends_without_an_answer_is_answered_with_an_error
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tree_identity import git_repo, hook_tree_id

#: The program `_run_bridge` drives: the one built from this tree, or a program at the path this
#: variable names — a mutated copy, which is how a mutation of the crate is run against these tests.
BRIDGE_IMPLEMENTATION = "AI_COUNCIL_TEST_BRIDGE"


def bridge_command() -> list[str]:
    """The command that starts the bridge under test, as the installer registers it."""
    chosen = os.environ.get(BRIDGE_IMPLEMENTATION, "")
    if not chosen:
        from tests.council_hooks_program import program

        chosen = str(program())
    return [chosen, "mcp-bridge"]


def start_signature(pid: int) -> str:
    """The signature a marker must carry for a live ``pid`` to be believed, read without the program:
    on Linux the kernel's clock ticks since boot (field 22 of ``/proc/<pid>/stat``, counted after the
    LAST ``)``), elsewhere ``LC_ALL=C ps -o lstart=`` with its runs of spaces made one."""
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        after = stat.read_text().rsplit(")", 1)[1].split()
        return f"boot:{after[19]}"
    started = subprocess.run(  # noqa: S603 — fixed argv
        ["ps", "-o", "lstart=", "-p", str(pid)],  # noqa: S607
        capture_output=True, text=True, check=True, env={**os.environ, "LC_ALL": "C"},
    ).stdout
    return "wall:" + " ".join(started.split())


class _Recorder:
    """A stand-in mcp-server that remembers what each request carried."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.mode = "json"
        self.slow_paths: dict[str, float] = {}
        self.issue_session_id = ""
        #: Session ids this server does NOT know — what a restarted mcp-server answers with
        #: 404 for. Set it to the id the bridge is holding to reproduce a deploy.
        self.unknown_session_ids: set[str] = set()
        #: Refuse a non-`initialize` request that carries no session id, the way the real
        #: server does. OFF by default so the tests that predate it are untouched.
        #:
        #: Measured against the live mcp-server 2026-09-10, with both controls:
        #:
        #:     tools/list, no session header        -> 400 "Bad Request: Missing session ID"
        #:     initialize -> tools/list on that id  -> 200
        #:     tools/list, an id never issued       -> 404 "Session not found"
        #:
        #: The `notifications/initialized` frame is deliberately NOT required here: a
        #: fourth probe (initialize, then tools/list with the notification SKIPPED) also
        #: answered 200. A fake stricter than the server would encode a constraint nobody
        #: has, which is the same defect as a fake more generous than it — the one that
        #: let the session repair ship undisproven.
        self.require_session = False
        #: Refuse `initialize` itself, so the repair's handshake fails and the control can
        #: ask which error reaches the caller.
        self.reject_initialize = False
        #: JSON-RPC ids this server answers 404 to whatever session they carry — a 404 that is
        #: not about a session, so a bridge holding no session id has nothing to repair.
        self.not_found_ids: set[str] = set()
        self._lock = threading.Lock()

    def record(self, headers: dict[str, str], body: bytes) -> None:
        with self._lock:
            self.requests.append({"headers": headers, "body": body.decode("utf-8", "replace")})

    def header_values(self, name: str) -> list[str | None]:
        lowered = name.lower()
        return [
            next((v for k, v in r["headers"].items() if k.lower() == lowered), None)
            for r in self.requests
        ]


def _serve(recorder: _Recorder) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's contract
            if self.path != "/mcp":
                # A real server 404s an address it does not serve. Without this the fake
                # answers every path, and a control that asks "is a wrong URL still an
                # error?" would be answered by the fake's generosity rather than by the
                # bridge.
                self.send_response(404)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length)
            recorder.record(dict(self.headers.items()), raw)
            try:
                message = json.loads(raw)
            except Exception:  # noqa: BLE001
                message = {}
            delay = recorder.slow_paths.get(str(message.get("id")))
            if delay:
                time.sleep(delay)
            held = next(
                (v for k, v in self.headers.items() if k.lower() == "mcp-session-id"),
                "",
            )
            if str(message.get("id")) in recorder.not_found_ids or (held and held in recorder.unknown_session_ids):
                # Exactly what a restarted mcp-server sends: the id is gone with the
                # process, and streamable-http answers an unknown session with 404.
                self.send_response(404)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            method = str(message.get("method") or "")
            if recorder.reject_initialize and method == "initialize":
                self.send_response(500)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            if recorder.require_session and not held and method != "initialize":
                # The real server's answer to a request on a transport that never shook
                # hands. Note the code: 400, NOT the 404 that started the repair — which
                # is why replaying the original bytes on a fresh transport turns an
                # accurate "your session died" into a misleading "your request is bad".
                body = json.dumps({
                    "jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "Bad Request: Missing session ID"},
                }).encode()
                self.send_response(400)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if message.get("id") is None or "method" not in message:
                # A notification — or the client's own RESPONSE to a request the server made
                # of it — gets 202 and no body: there is nothing to answer.
                self.send_response(202)
                self.end_headers()
                return
            payload = {"jsonrpc": "2.0", "id": message.get("id"), "result": {"ok": True}}
            if recorder.mode in ("cut", "unanswered", "answered_then_cut"):
                # What mcp-server sends when it is stopped mid-call (2026-09-28, uvicorn:
                # "ASGI callable returned without completing response"): the reply had begun,
                # and the connection closes without the terminating chunk. `http.client`
                # reads that as a clean end of the stream — its peek swallows the
                # IncompleteRead — so the bridge gets no exception to answer with.
                self.protocol_version = "HTTP/1.1"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                chunks = [b": ping\n\n"]
                if recorder.mode == "answered_then_cut":
                    chunks.append(f"event: message\ndata: {json.dumps(payload)}\n\n".encode())
                for chunk in chunks:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                if recorder.mode == "unanswered":
                    self.wfile.write(b"0\r\n\r\n")  # a COMPLETE stream that answers nothing
                self.close_connection = True
                return
            extra_headers = (
                {"mcp-session-id": recorder.issue_session_id}
                if recorder.issue_session_id
                else {}
            )
            if recorder.mode == "sse":
                body = (
                    f"event: message\ndata: {json.dumps(payload)}\n\n"
                    f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'method': 'x/notify'})}\n\n"
                ).encode()
                content_type = "text/event-stream"
            else:
                body = json.dumps(payload).encode()
                content_type = "application/json"
            self.send_response(200)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(body)))
            for key, value in extra_headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
            return

    # Threading, not the plain HTTPServer: a serial server would queue the second
    # request behind the slow first one and "prove" concurrency the bridge does not have.
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/mcp"


@pytest.fixture
def recorder() -> Any:  # noqa: ANN401
    rec = _Recorder()
    server, url = _serve(rec)
    rec.url = url  # type: ignore[attr-defined]
    yield rec
    server.shutdown()


def _run_bridge(
    url: str,
    messages: list[str],
    *,
    marker_dir: Path,
    env_session: str = "",
    between: Any = None,  # noqa: ANN401 — callback run after the first message
    timeout: float = 30.0,
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
    via: list[str] | None = None,
) -> list[str]:
    """Feed messages to the real bridge, one at a time, and collect its stdout lines; ``via`` is the
    command the bridge is started through, so its parent is that process and not this one."""
    env = {
        "PATH": "/usr/bin:/bin",
        "AI_COUNCIL_MCP_URL": url,
        "AI_COUNCIL_MCP_TOKEN": "aic_test",
        "AI_COUNCIL_SESSION_MARKER_DIR": str(marker_dir),
        "AI_COUNCIL_MCP_BRIDGE_TIMEOUT_S": "10",
    }
    if env_session:
        env["CLAUDE_CODE_SESSION_ID"] = env_session
    command = [*(via or []), *bridge_command()]
    # The program reads its places at start, so it gets this test's private ones and a HOME of its
    # own (the hooks' root follows HOME) — the hook invocation gate refuses the shared ones.
    from tests.hook_invocation_gate import hook_isolation_env

    env = {**hook_isolation_env(), **env}
    env.setdefault("HOME", str(marker_dir.parent / "home"))
    env.update(extra_env or {})
    proc = subprocess.Popen(  # noqa: S603
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        cwd=str(cwd) if cwd is not None else None,
    )
    assert proc.stdin and proc.stdout
    out: list[str] = []
    for index, message in enumerate(messages):
        proc.stdin.write(message + "\n")
        proc.stdin.flush()
        if index == 0 and between is not None:
            # The bridge must answer the first call before the marker changes, or the test
            # would not be about picking up a NEW marker at all.
            line = proc.stdout.readline()
            if line.strip():
                out.append(line.strip())
            between()
    # communicate() flushes and closes stdin itself; closing it here first makes that flush
    # raise on a closed file, which looked exactly like a bridge that answered nothing.
    remaining, errors = proc.communicate(timeout=timeout)
    out.extend(line.strip() for line in remaining.splitlines() if line.strip())
    if errors.strip():
        print(f"bridge stderr:\n{errors}")  # noqa: T201 — shown only when a test fails
    return out


def _write_marker(marker_dir: Path, session: str, *, signature: str | None = None) -> None:
    """Write a marker the way the hook does: session id, then the client's start time.

    The client here is whatever spawns the bridge — this pytest process — so the signature
    that makes the marker VALID is this process's own. Passing a different one is how the
    recycled-pid case is expressed.
    """
    import os

    resolved = start_signature(os.getpid()) if signature is None else signature
    (marker_dir / str(os.getpid())).write_text(f"{session}\n{resolved}\n")


def _call(message_id: int | str) -> str:
    return json.dumps(
        {"jsonrpc": "2.0", "id": message_id, "method": "tools/call", "params": {"name": "x"}},
    )


def _client_initialize(client: str) -> str:
    return json.dumps({
        "jsonrpc": "2.0", "id": 0, "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "clientInfo": {"name": client}},
    })


def _thread_call(message_id: int, thread_id: str) -> str:
    message = json.loads(_call(message_id))
    message["params"]["_meta"] = {"threadId": thread_id}
    return json.dumps(message)


_OWNER_THREAD = "10000000-0000-4000-8000-000000000001"
_OTHER_THREAD = "10000000-0000-4000-8000-000000000002"


def _sent_call_sessions(recorder: _Recorder, message_id: int) -> list[tuple[str | None, str | None]]:
    return [
        (session_id, source)
        for request, session_id, source in zip(
            recorder.requests,
            recorder.header_values("X-AI-Council-Session-ID"),
            recorder.header_values("X-AI-Council-Session-Source"),
            strict=True,
        )
        if json.loads(request["body"]).get("id") == message_id
    ]


@pytest.mark.parametrize("client", ["codex-mcp-client", "other-mcp-client"])
def test_tool_calls_use_the_thread_that_codex_put_in_the_request(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
    client: str,
) -> None:
    from ai_council_shared.mcp_config import SESSION_SOURCE_SPAWNER

    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, _OTHER_THREAD)
    _run_bridge(
        recorder.url,
        [_client_initialize(client), _thread_call(1, _OWNER_THREAD), _thread_call(2, _OTHER_THREAD),
         _thread_call(3, "bad\nheader"), _call(4)],
        marker_dir=marker_dir,
        between=lambda: None,
    )
    marker = (_OTHER_THREAD, "hook")
    expected = [(_OWNER_THREAD, SESSION_SOURCE_SPAWNER), (_OTHER_THREAD, SESSION_SOURCE_SPAWNER)]
    if client != "codex-mcp-client":
        expected = [marker, marker]
    assert [_sent_call_sessions(recorder, i) for i in range(1, 5)] == [[pair] for pair in [*expected, marker, marker]]


def test_a_replayed_codex_call_keeps_its_thread_after_a_transport_restart(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    from ai_council_shared.mcp_config import SESSION_SOURCE_SPAWNER

    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, _OWNER_THREAD)
    recorder.issue_session_id = "old-transport"
    recorder.require_session = True

    def reconnect() -> None:
        _write_marker(marker_dir, _OTHER_THREAD)
        recorder.unknown_session_ids.add("old-transport")
        recorder.issue_session_id = "new-transport"

    answers = _run_bridge(
        recorder.url, [_client_initialize("codex-mcp-client"), _thread_call(1, _OWNER_THREAD)],
        marker_dir=marker_dir, between=reconnect,
    )
    assert any("result" in result for line in answers if (result := json.loads(line)).get("id") == 1)
    assert _sent_call_sessions(recorder, 1) == [(_OWNER_THREAD, SESSION_SOURCE_SPAWNER)] * 2


def test_the_header_carries_the_marker(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The whole point: the id the hook published reaches the server."""
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    # The bridge keys on its own parent — this process — because in a nested launch
    # CLAUDE_PID names an OUTER client (measured 2026-09-08).
    _write_marker(marker_dir, "session-from-hook")

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir)

    assert recorder.header_values("X-AI-Council-Session-ID") == ["session-from-hook"]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["hook"]


def test_a_rewritten_marker_is_picked_up_live(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """`/clear` mints a new session and does NOT respawn this process (measured).

    So the id cannot be read once at startup. This is the test that fails the moment
    anyone "simplifies" the namer back to reading its own environment.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "session-before-clear")

    def clear() -> None:
        time.sleep(0.01)  # a distinct mtime, even on a coarse filesystem clock
        _write_marker(marker_dir, "session-after-clear")

    _run_bridge(recorder.url, [_call(1), _call(2)], marker_dir=marker_dir, between=clear)

    assert recorder.header_values("X-AI-Council-Session-ID") == [
        "session-before-clear",
        "session-after-clear",
    ]


#: The bridge started by a helper process that runs this process's own program (Python), as oh-my-pi's
#: worker daemon and OpenClaw's supervisor anchor run theirs.
_SAME_PROGRAM = [sys.executable, "-c", "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"]
#: The bridge started through a shell — a process of another program, as an agent runs a command.
_A_SHELL = ["/bin/sh", "-c", '"$@"; exit $?', "sh"]


def test_a_bridge_a_helper_of_the_client_started_reads_the_client_s_marker(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    """oh-my-pi starts its MCP servers from a worker daemon (``omp __omp_worker_daemon``) and OpenClaw
    from its supervisor's anchor process — each a child of the agent's own process, running the same
    program — while the hook marks the agent's process (measured 2026-12-07, HK-7.43). So the bridge
    reads its parent's marker and, where there is none, the nearest ancestor's that runs the same
    program as its parent.

    Mutation: read the parent's marker only -> red here.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "session-of-the-client")

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir, via=_SAME_PROGRAM)

    assert recorder.header_values("X-AI-Council-Session-ID") == ["session-of-the-client"]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["hook"]


def test_a_bridge_behind_a_process_of_another_program_does_not_read_beyond_it(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    """Control: an agent runs a command through a shell, so a client beyond a process of another
    program is an OUTER one — taking its marker would stamp its session on a nested agent's calls.

    Mutation: climb past a process of another program -> red here.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "session-of-an-outer-client")

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir, via=_A_SHELL)

    assert recorder.header_values("X-AI-Council-Session-ID") == [None]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["none"]


def test_no_marker_means_no_session_id(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """Nobody could name the run, and that is said rather than papered over.

    An empty header value would read downstream as "this call belongs to session ''" — an
    answer where the truth is an absence. The source header still goes out, because "a
    bridge is here and cannot name the session" is a different defect from "there is no
    bridge", and only the working case can tell the server which one it is looking at.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir)

    assert recorder.header_values("X-AI-Council-Session-ID") == [None]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["none"]


def test_the_environment_is_never_a_session_id(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """Under `--continue` the child's own variable holds an id that exists nowhere else.

    Measured 2026-09-08: the transcript and the hooks both carry the conversation's id
    while this variable carries a fresh per-RUN id — no transcript, reported by nothing,
    joinable to nothing. Sending it would not be a stale answer but an invented namespace,
    which is the defect this project already removed once when it deleted the per-process
    anonymous id.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    _run_bridge(
        recorder.url,
        [_call(1)],
        marker_dir=marker_dir,
        env_session="phantom-run-id-from-continue",
    )

    assert recorder.header_values("X-AI-Council-Session-ID") == [None]
    blob = json.dumps(recorder.requests)
    assert "phantom-run-id-from-continue" not in blob, "the phantom must not leak anywhere"


def test_an_sse_response_is_unwrapped_into_lines(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The server answers streamable-http with SSE; stdio wants one JSON object per line."""
    recorder.mode = "sse"
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    out = _run_bridge(recorder.url, [_call(7)], marker_dir=marker_dir)

    assert len(out) == 2, f"both SSE events must reach the client: {out}"
    assert json.loads(out[0])["id"] == 7
    assert json.loads(out[1])["method"] == "x/notify"


def test_a_notification_produces_no_output(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """A 202 with no body is an accepted notification, not an answer to invent."""
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    out = _run_bridge(
        recorder.url,
        [json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})],
        marker_dir=marker_dir,
    )

    assert out == []
    assert len(recorder.requests) == 1, "it must still be forwarded"


@pytest.mark.parametrize("mode", ["cut", "unanswered"])
def test_a_reply_that_ends_without_an_answer_is_answered_with_an_error(
    recorder: Any, tmp_path: Path, mode: str,  # noqa: ANN401
) -> None:
    """A call in flight when mcp-server restarts must fail at once, not in half an hour.

    2026-09-28 22:03Z: a `grep_code` was 13 s old when mcp-server was restarted. The server's
    stream closed mid-reply, the bridge's reader saw a clean end, wrote NOTHING, and the client
    waited out its 1 800 s idle timeout — no line in stderr, because nothing had failed.
    """
    recorder.mode = mode
    out = _run_bridge(recorder.url, [_call(41)], marker_dir=tmp_path)

    assert len(out) == 1, out
    reply = json.loads(out[0])
    assert reply["id"] == 41
    assert "without answering" in reply["error"]["message"]
    assert "unknown" in reply["error"]["message"], "a write the server may have made is named"


def test_a_reply_that_answered_before_it_was_cut_is_delivered_alone(
    recorder: Any, tmp_path: Path,  # noqa: ANN401
) -> None:
    """The control: the answer arrived, so the cut after it is not the caller's business."""
    recorder.mode = "answered_then_cut"
    out = _run_bridge(recorder.url, [_call(42)], marker_dir=tmp_path)

    assert [json.loads(line) for line in out] == [
        {"jsonrpc": "2.0", "id": 42, "result": {"ok": True}},
    ]


def test_the_client_s_own_response_is_not_mistaken_for_an_unanswered_call(
    recorder: Any, tmp_path: Path,  # noqa: ANN401
) -> None:
    """A response the client sends to a server request carries an id and gets 202, no body."""
    response = json.dumps({"jsonrpc": "2.0", "id": 43, "result": {"roots": []}})
    assert _run_bridge(recorder.url, [response], marker_dir=tmp_path) == []


def test_upstream_failure_answers_the_caller(tmp_path: Path) -> None:
    """A request must never go unanswered, and the failure must name itself.

    "tool unavailable" sends a person looking in the wrong place; the answer says which URL did
    not answer and with what. A refused connection is Council being away, so the call's result is
    that cause (HK-7.44, ``test_the_bridge_never_holds_the_agent.py``); a server that refuses in its
    own words keeps the bridge's error and its way back to HTTP (the 401 control there).
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    out = _run_bridge(
        "http://127.0.0.1:9/mcp",  # discard port: connection refused, fast and portable
        [_call("abc")],
        marker_dir=marker_dir,
    )

    assert len(out) == 1
    answer = json.loads(out[0])
    assert answer["id"] == "abc"
    assert answer["result"]["isError"] is True
    said = answer["result"]["content"][0]["text"]
    assert "not reachable at http://127.0.0.1:9/mcp" in said
    assert "Connection refused" in said


def test_a_slow_call_does_not_block_a_fast_one(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The client pipelines calls; a serial pump would put a long analysis in front of a
    quick lookup and make the whole toolset feel dead while one call runs."""
    recorder.slow_paths = {"1": 1.5}
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    out = _run_bridge(recorder.url, [_call(1), _call(2)], marker_dir=marker_dir)

    assert [json.loads(line)["id"] for line in out] == [2, 1]


def test_the_transport_session_and_protocol_are_mirrored(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """A tunnel, not a second opinion: the client's negotiated revision goes up as the
    routing header, and a session id the server issues comes back on every later call."""
    recorder.issue_session_id = "server-side-42"
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
        },
    )

    # A real client waits for the initialize answer before sending anything else, and so
    # must this test: the bridge is concurrent, so back-to-back writes race by design.
    _run_bridge(
        recorder.url,
        [initialize, _call(1)],
        marker_dir=marker_dir,
        between=lambda: None,
    )

    assert recorder.header_values("mcp-protocol-version")[1] == "2025-11-25"
    assert recorder.header_values("mcp-session-id")[1] == "server-side-42"


def test_a_restarted_server_does_not_end_the_bridge(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The session the bridge holds dies with the server; the bridge must mint a new one.

    Measured on the live stand 2026-09-10. Recreating `mcp-server` (an ordinary deploy)
    left FIVE distinct Claude sessions holding session ids the new process had never
    issued — 25 rejections in its log — and every knowledge read and write in all of them
    failed until a human restarted the client. Nothing in the stand was misconfigured; the
    bridge simply kept sending a name the server had forgotten.

    Two things this pins, and the second is the one that made the outage expensive:

    1. **A dropped session is recoverable, so recover from it.** The server issues a fresh
       id to any request that arrives without one, so the repair is to forget and retry —
       once, and only when there WAS an id to forget.
    2. **The error must not name the transport.** The old path reported `could not reach
       <url>`, which is a claim about the address. The address was fine; the peer had
       restarted. That sentence sent two sessions looking for a network fault.
    """
    recorder.issue_session_id = "issued-before-the-restart"
    # Strictly what the real server does. Without it this test passes against a bridge
    # that drops the id and replays on a bare transport — which is how the repair shipped
    # and stayed green while failing on every live stand. A fake more generous than the
    # server cannot contradict the belief its author held.
    recorder.require_session = True
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
        },
    )

    def restart_the_server() -> None:
        # The deploy: the id the bridge is now holding stops being known, and the process
        # that comes back issues a different one.
        recorder.unknown_session_ids.add("issued-before-the-restart")
        recorder.issue_session_id = "issued-after-the-restart"

    out = _run_bridge(
        recorder.url,
        [initialize, _call(1)],
        marker_dir=marker_dir,
        between=restart_the_server,
    )

    answers = [json.loads(line) for line in out if line.strip()]
    call = next((a for a in answers if a.get("id") == 1), None)
    assert call is not None, f"the call went unanswered: {out}"
    assert "error" not in call, (
        f"a restarted peer ended the tool call instead of being recovered from: {call}"
    )

    sent = recorder.header_values("mcp-session-id")
    assert "issued-before-the-restart" in sent, "the stale id must actually have been tried"
    assert sent[-1] != "issued-before-the-restart", (
        "the retry re-sent the id the server had just refused"
    )


def test_a_repaired_session_tells_the_client_its_tools_may_have_changed(
    recorder: Any, tmp_path: Path,  # noqa: ANN401
) -> None:
    """A 404 on a held session means a new server process — a deploy, which may add or change tools.
    The client keeps the list it read at connect until it is told otherwise (defect ae7d7d85: a live
    session never saw the tools a deploy added), so the repair ends with ``tools/list_changed``."""
    recorder.issue_session_id = "issued-before-the-restart"
    recorder.require_session = True
    (tmp_path / "markers").mkdir()
    initialize = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                             "params": {"protocolVersion": "2025-11-25", "capabilities": {}}})

    def restart_the_server() -> None:
        recorder.unknown_session_ids.add("issued-before-the-restart")
        recorder.issue_session_id = "issued-after-the-restart"

    out = _run_bridge(recorder.url, [initialize, _call(1)], marker_dir=tmp_path / "markers",
                      between=restart_the_server)
    methods = [json.loads(line).get("method") for line in out]
    assert "notifications/tools/list_changed" in methods, out
    assert methods.count("notifications/tools/list_changed") == 1, "one repair, one notice"


def test_a_404_with_no_session_to_drop_is_still_a_404(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The control. Retrying is legitimate only because there was a stale name to forget;
    a 404 from a wrong URL has nothing to drop, and turning THAT into a silent retry would
    hide a misconfigured installer behind a doubled request."""
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()

    out = _run_bridge(
        recorder.url.replace("/mcp", "/nowhere"),
        [_call(1)],
        marker_dir=marker_dir,
    )

    answers = [json.loads(line) for line in out if line.strip()]
    call = next((a for a in answers if a.get("id") == 1), None)
    assert call is not None
    assert "error" in call, "a genuinely absent route must still fail, and say so"


def test_a_404_without_a_session_is_not_repaired_even_after_a_handshake(
    recorder: Any, tmp_path: Path,  # noqa: ANN401
) -> None:
    """The second half of the control above, on the input where the narrowing matters.

    With a wrong URL the client's own `initialize` fails too, so a bridge that repaired EVERY 404
    would find no handshake to replay and fail the same way — the control above cannot tell the
    two apart. Here the handshake succeeded, no session id was ever issued, and one call is
    refused with 404: there is nothing to drop, so the call fails once and is never replayed.
    """
    recorder.not_found_ids = {"1"}
    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
        },
    )

    out = _run_bridge(recorder.url, [initialize, _call(1)], marker_dir=tmp_path, between=lambda: None)

    answers = [json.loads(line) for line in out if line.strip()]
    call = next((a for a in answers if a.get("id") == 1), None)
    assert call is not None and "error" in call, f"the refused call must fail, and say so: {out}"
    sent = [json.loads(r["body"]) for r in recorder.requests]
    assert [m.get("method") for m in sent].count("initialize") == 1, (
        f"a 404 with no session behind it was 'repaired' with a second handshake: {sent}"
    )
    assert [m.get("id") for m in sent].count(1) == 1, f"the refused call was replayed: {sent}"


def test_the_repair_shakes_hands_before_it_replays(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The session repair must produce a WORKING session, not merely a fresh transport.

    The repair above was shipped and measured green against a fake that answered 200 to
    any request carrying no session id. The real server does not: a transport that never
    ran `initialize` refuses everything with **400 Bad Request: Missing session ID**. So
    dropping the stale id and replaying the original bytes creates a transport and is
    then refused at the door — three times in a three-minute window on the live stand,
    2026-09-10, once per repair attempt.

    That is worse than the defect it was meant to fix. A 404 said "your session died",
    which points at the true remedy; a 400 says "your request is malformed", which points
    nowhere, and at least one client offers to switch transports on it — a fallback that
    records every call unattributed and damages the instrument the whole session-id
    machinery exists to protect.

    This test is the one the original could not be: `require_session` makes the fake
    refuse exactly what the real server refuses, so the broken version can answer wrongly
    here and does.
    """
    recorder.issue_session_id = "issued-before-the-restart"
    recorder.require_session = True
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
        },
    )

    def restart_the_server() -> None:
        recorder.unknown_session_ids.add("issued-before-the-restart")
        recorder.issue_session_id = "issued-after-the-restart"

    out = _run_bridge(
        recorder.url,
        [initialize, _call(1)],
        marker_dir=marker_dir,
        between=restart_the_server,
    )

    answers = [json.loads(line) for line in out if line.strip()]
    call = next((a for a in answers if a.get("id") == 1), None)
    assert call is not None, f"the call went unanswered: {out}"
    assert "error" not in call, (
        "the repair created a transport and was refused at the door — the replay must be "
        f"preceded by a handshake: {call}"
    )

    methods = [json.loads(r["body"]).get("method") for r in recorder.requests]
    assert methods.count("initialize") == 2, (
        "the repair must run its own `initialize`; the client sent one and the bridge "
        f"must send a second after the restart. Saw: {methods}"
    )
    assert "notifications/initialized" in methods, (
        "the spec requires the notification after initialize. This fake does NOT enforce "
        "it — measured 2026-09-10, the live server answers 200 without it — so nothing "
        "but this assertion keeps the bridge a compliant client rather than one that "
        "happens to work against today's server"
    )


def test_a_failed_handshake_reports_the_original_404(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The control, and the half that decides whether the repair can make things worse.

    If the re-handshake itself fails, the caller must be told the thing that is true and
    actionable — the session died — not whatever the second request happened to answer.
    Reporting the handshake's own error would swap a diagnosable failure for a confusing
    one, which is precisely the regression this whole file is about.
    """
    recorder.issue_session_id = "issued-before-the-restart"
    recorder.require_session = True
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
        },
    )

    def restart_and_break_the_handshake() -> None:
        recorder.unknown_session_ids.add("issued-before-the-restart")
        recorder.reject_initialize = True

    out = _run_bridge(
        recorder.url,
        [initialize, _call(1)],
        marker_dir=marker_dir,
        between=restart_and_break_the_handshake,
    )

    answers = [json.loads(line) for line in out if line.strip()]
    call = next((a for a in answers if a.get("id") == 1), None)
    assert call is not None, f"the call went unanswered: {out}"
    assert "error" in call, "a repair that could not complete must still fail the call"
    message = json.dumps(call["error"])
    assert "404" in message, (
        "the caller was handed the handshake's failure instead of the one that names the "
        f"real problem — a dead session: {message}"
    )
    assert "500" not in message, (
        f"the second error displaced the first, which is the regression: {message}"
    )


def test_a_marker_from_a_previous_tenant_of_the_pid_is_refused(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    """Pids are reused, so the pid alone cannot say whose marker this is.

    A client dies, its marker survives (the hook's `kill -0` sweep reads "alive" as soon as
    ANY process inherits the number), and the next client to land on that pid would be handed
    the dead session's id in the window before its own SessionStart hook writes. Not empty,
    not "none" — a name, and somebody else's. The start time recorded in the marker is what
    makes that case answerable at all.

    Mutation: ignore the second line -> red here.

    Written in the form this process produces (`boot:<ticks>`), because only same-source
    signatures are comparable — the sibling test below pins the other direction.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "dead-clients-session", signature="boot:1")

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir)

    assert recorder.header_values("X-AI-Council-Session-ID") == [None]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["none"]


def test_a_signature_written_by_another_source_is_used_and_marked_unverified(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    """Refusing what cannot be compared is how this fix silently undid itself.

    `boot:<ticks since boot>` comes from `/proc` and never moves. `wall:<date>` comes from
    `ps -o lstart=`, which renders the same field as boot_time + ticks — and boot_time is
    re-derived from a clock NTP adjusts. Measured 2026-09-09 across four live clients: the
    stored wall-clock signature and a fresh reading of it differed by two seconds, stable
    across five consecutive reads. Under a plain string comparison every live marker read as
    a recycled pid, so the bridge sent no id at all: the guard against attributing a call to
    a DEAD session withheld the LIVE one, and attribution returned to the state this whole
    mechanism exists to fix — hours after it was verified working, with nothing to see.

    So a signature from a different source, or none, is not a mismatch. The id is still keyed
    to a live pid that is this process's own parent, so it travels, labelled `hook-unverified`
    so the server can tell a checked answer from an unchecked one.

    Mutation: compare the signatures without their source prefix -> red here.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "live-clients-session", signature="wall:Mon Jan 1 00:00:00 2001")

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir)

    assert recorder.header_values("X-AI-Council-Session-ID") == ["live-clients-session"]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["hook-unverified"]


def test_a_marker_without_a_start_time_is_used_and_declared_unverified(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    """`ps` may be absent, and older markers carry no second line.

    Refusing outright would trade a narrow risk for a certain loss of all attribution on
    that machine. Using it silently would hide which answers were checked. So it is used
    AND labelled — the reader can tell a verified id from an unverified one.
    """
    import os

    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    (marker_dir / str(os.getpid())).write_text("legacy-marker-session")

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir)

    assert recorder.header_values("X-AI-Council-Session-ID") == ["legacy-marker-session"]
    assert recorder.header_values("X-AI-Council-Session-Source") == ["hook-unverified"]


def test_every_session_source_the_bridge_sends_is_one_the_store_knows(
    recorder: Any,  # noqa: ANN401
    tmp_path: Path,
) -> None:
    """The bridge's three spellings, observed on the wire, against the shared vocabulary.

    telemetry-service stores this header (migration 024) and records any value outside
    ``SESSION_SOURCES`` as ``unknown``. A rename on the bridge side alone would therefore
    raise nothing anywhere: every interactive call would land as ``unknown``, and MCP Live
    would stop being able to say "the bridge runs, its marker is missing". Driven through
    the real bridge in each of its states rather than by reading literals out of its source,
    so the spelling checked is the one actually sent.
    """
    import os

    from ai_council_shared.mcp_config import SESSION_SOURCES

    sent: dict[str, str | None] = {}
    for state in ("verified marker", "marker without a start time", "no marker"):
        marker_dir = tmp_path / state.replace(" ", "-")
        marker_dir.mkdir()
        if state == "verified marker":
            _write_marker(marker_dir, "session-from-hook")
        elif state == "marker without a start time":
            (marker_dir / str(os.getpid())).write_text("legacy-marker-session")
        recorder.requests.clear()
        _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir)
        sent[state] = recorder.header_values("X-AI-Council-Session-Source")[-1]

    assert sent == {
        "verified marker": "hook",
        "marker without a start time": "hook-unverified",
        "no marker": "none",
    }, sent
    unknown = sorted(str(v) for v in sent.values() if v not in SESSION_SOURCES)
    assert not unknown, (
        f"the bridge sends {unknown}, which ai_council_shared.mcp_config.SESSION_SOURCES does "
        "not name — telemetry would store them as 'unknown'"
    )


def test_the_tree_the_client_started_in_is_named(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """The bridge is spawned in the client's working directory, so it can name that tree.

    What arrives is what the hooks key their branch readings by (`hook_tree_id`), so a
    knowledge write can find the branch of ITS tree when the session itself has not
    reported one yet. The two derivations are held together by
    test_a_tree_has_one_identity_on_both_roads.py.
    """
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "session-from-hook")
    checkout = git_repo(tmp_path / "checkout")
    other = git_repo(tmp_path / "other")
    ceiling = {"GIT_CEILING_DIRECTORIES": str(tmp_path)}

    _run_bridge(recorder.url, [_call(1)], marker_dir=marker_dir, cwd=checkout, extra_env=ceiling)
    _run_bridge(recorder.url, [_call(2)], marker_dir=marker_dir, cwd=other, extra_env=ceiling)

    sent = recorder.header_values("X-AI-Council-Tree")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        assert sent == [hook_tree_id(checkout), hook_tree_id(other)]
    assert sent[0] and sent[1] and sent[0] != sent[1], (
        "control: two checkouts must arrive as two trees, or the header names nothing"
    )


def test_outside_a_working_tree_no_tree_is_named(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """Never sent empty: an empty value would read as "the tree ''" rather than as no tree."""
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    _write_marker(marker_dir, "session-from-hook")
    plain = tmp_path / "plain"
    plain.mkdir()

    _run_bridge(
        recorder.url, [_call(1)], marker_dir=marker_dir, cwd=plain,
        extra_env={"GIT_CEILING_DIRECTORIES": str(tmp_path)},
    )

    assert recorder.header_values("X-AI-Council-Tree") == [None]
    assert recorder.header_values("X-AI-Council-Session-ID") == ["session-from-hook"], (
        "control: the request itself went out, so the missing header is a decision"
    )


class _DropsReusedConnections(BaseHTTPRequestHandler):
    """An HTTP/1.1 server that promises keep-alive and then drops, unanswered, any request that
    arrives on a connection it already answered on — what a server's keep-alive timeout firing as a
    request goes out looks like, and what a restarted process does to every pooled connection."""

    protocol_version = "HTTP/1.1"
    seen: list[str] = []  # noqa: RUF012 — one server per test, read after it stops

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's contract
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        if getattr(self, "_answered", False):
            self.close_connection = True
            self.connection.shutdown(2)
            return
        self._answered = True
        message = json.loads(raw)
        self.seen.append(str(message.get("method")))
        body = b"" if "id" not in message else json.dumps(
            {"jsonrpc": "2.0", "id": message["id"], "result": {}}).encode()
        self.send_response(200 if body else 202)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches the base class
        return


def test_a_connection_the_server_dropped_does_not_cost_the_call(tmp_path: Path) -> None:
    """Every request goes out on a connection of its own, as the Python bridge's did (HK-3.4). A
    bridge that keeps connections in a pool sends the next request on one the server may be closing
    at that moment, and the call fails as "could not reach" with nothing wrong with the server —
    measured live 2026-11-25: the session repair after a restart failed on exactly that."""
    handler = type("_Drops", (_DropsReusedConnections,), {"seen": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir()
    messages = [
        json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25", "capabilities": {}}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        _call(1),
        _call(2),
    ]
    from tests.hook_invocation_gate import hook_isolation_env

    env = {**hook_isolation_env(), "PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"),
           "AI_COUNCIL_MCP_URL": f"http://127.0.0.1:{server.server_port}/mcp", "AI_COUNCIL_MCP_TOKEN": "aic_test",
           "AI_COUNCIL_SESSION_MARKER_DIR": str(marker_dir), "AI_COUNCIL_MCP_BRIDGE_TIMEOUT_S": "10"}
    proc = subprocess.Popen(  # noqa: S603 — the bridge under test
        bridge_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True,
    )
    assert proc.stdin and proc.stdout
    out: list[str] = []
    try:
        # One at a time, each answered before the next: a pooling bridge then has an idle connection
        # to reuse for every request after the first.
        for message in messages:
            proc.stdin.write(message + "\n")
            proc.stdin.flush()
            if '"id"' in message:
                out.append(proc.stdout.readline().strip())
            else:
                time.sleep(0.3)
        proc.stdin.close()
        proc.wait(timeout=30)
    finally:
        proc.kill()
        server.shutdown()

    answered = {json.loads(line)["id"]: "result" in json.loads(line) for line in out}
    assert answered == {0: True, 1: True, 2: True}, out
    assert handler.seen == ["initialize", "notifications/initialized", "tools/call", "tools/call"]
