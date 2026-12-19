"""A completion checkpoint that did not arrive says so — to the person, the agent and the admin.

The real `council-hooks completion-check` (HK-3.3) against a scripted server, which is the one boundary doubled: the
server answers the checklist slowly, quickly, or not at all, and records what the hook POSTs.

## Why

Measured 2026-10-15 (`knowledge/note/3b8dc1d91d754483bac08858ad31e47c`): the route answered in
3.5-12 s, the hook waited 5 s, and on a timeout it wrote one line into its own log and exited 0.
The agent finished without the checklist, the person saw nothing, and nothing anywhere counted it
— the hook log said `checklist received` 3 times and `fail-open` 9. The marker is set only on
success, so a stably slow server means the checkpoint never fires in a session rather than
arriving late.

Fail-open is right and stays: a server that cannot answer must not hold a person's turn hostage
(the task forbids turning this into a block). What was wrong is the silence.

## What this does NOT do

It drives the hook's OUTPUT and its POSTs, not Claude Code. Whether the client renders
`systemMessage` on `Stop` is the client's behaviour and no test here can answer it — the project
has measured that the same field on `PreToolUse` never arrives at all
(the channel table of the program's Claude adapter,
`council-hooks/src/adapters/claude_profiles.rs`), so the live check is named in the hook's own docstring
and done by hand. What this holds is that the hook SAYS it in both channels a reader has.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.council_hooks_program import program
from tests.free_port import free_port
from tests.hook_invocation_gate import hook_isolation_env, hook_path

_CHECKLIST = "## Completion Check\n- [ ] All tests pass\n<!--AGENT-ONLY-->\n- [ ] the rule bodies"

#: What the hook is told to wait, and how long the slow server takes — far apart on purpose, so
#: the timeout is the input rather than a race.
_WAIT_S = 1
_SLOW_S = 6


class _Scripted:
    """The checklist route and the telemetry ingest, with a delay this test controls."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.posted: list[dict[str, Any]] = []


def _handler(state: _Scripted) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _checklist(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if state.delay:
                time.sleep(state.delay)
            body = _CHECKLIST.encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except BrokenPipeError:
                # The caller gave up at its own timeout — which is this test's whole input.
                return

        def do_POST(self) -> None:  # noqa: N802
            if "/hooks/completion-check" in self.path:
                self._checklist()
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                state.posted.append(json.loads(raw))
            except ValueError:
                state.posted.append({"unparsed": raw.decode(errors="replace")})
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802
            return

    return Handler


@pytest.fixture
def slow_server() -> Iterator[_Scripted]:
    yield from _serve(_SLOW_S)


@pytest.fixture
def fast_server() -> Iterator[_Scripted]:
    yield from _serve(0)


def _serve(delay: float) -> Iterator[_Scripted]:
    state = _Scripted(delay)
    port = free_port()
    # THREADING, deliberately: the hook posts its event WHILE the slow answer is still being
    # waited on by nobody, and a single-request server would make this test a race rather than a
    # measurement — a real server answers two connections at once.
    server = ThreadingHTTPServer(("127.0.0.1", port), _handler(state))
    state.url = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    for args in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "t@t"],
        ["git", "config", "user.name", "t"],
    ):
        subprocess.run(args, cwd=repo, check=True)  # noqa: S603
    changed = repo / "svc.py"
    changed.write_text("x = 1\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)  # noqa: S603
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)  # noqa: S603
    changed.write_text("x = 2\n")
    return repo


def _run(state: _Scripted, repo: Path, session: str, name: str) -> subprocess.CompletedProcess[str]:
    hook_path("hook_project_resolution_file", str(repo), name).write_text(f"pid-{name}")
    env = {
        "AI_COUNCIL_API_TOKEN": "test-token",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(repo),
        "CLAUDE_PROJECT_DIR": str(repo),
        "AI_COUNCIL_PROJECT_NAME": name,
        "AI_COUNCIL_URL": state.url,  # type: ignore[attr-defined]
        "AI_COUNCIL_MCP_URL": state.url,  # type: ignore[attr-defined]
        "AI_COUNCIL_COMPLETION_CHECK_WAIT_S": str(_WAIT_S),
        "AI_COUNCIL_CONNECT_TIMEOUT": "1",
        "AI_COUNCIL_RETRIES": "1",
        "AI_COUNCIL_RETRY_DELAY": "0",
        "AI_COUNCIL_HOOK_LOG": "0",
        **hook_isolation_env(),
    }
    edited = {
        "hook_event_name": "PostToolUse", "session_id": session, "cwd": str(repo),
        "tool_name": "Edit", "tool_input": {"file_path": str(repo / "svc.py")},
    }
    recorded = subprocess.run(  # noqa: S603
        [str(program()), "--agent", "claude-code", "agent-telemetry"],
        input=json.dumps(edited), capture_output=True, text=True, timeout=60, env=env,
    )
    assert recorded.returncode == 0, recorded.stderr
    return subprocess.run(  # noqa: S603
        [str(program()), "--agent", "claude-code", "completion-check"],
        input=json.dumps({"session_id": session, "hook_event_name": "Stop", "cwd": str(repo)}),
        capture_output=True, text=True, timeout=60, env=env,
    )


def _events(state: _Scripted) -> list[dict[str, Any]]:
    return [e for e in state.posted if e.get("event_type") == "completion_checkpoint"]


class TestTheMissWasSilent:
    def test_the_person_is_told_the_checkpoint_did_not_arrive(
        self, slow_server: _Scripted, git_repo: Path,
    ) -> None:
        result = _run(slow_server, git_repo, f"s-{uuid.uuid4()}", f"m-{uuid.uuid4().hex[:8]}")

        assert result.returncode == 0, result.stderr
        assert result.stdout.strip(), "the hook said nothing at all — the measured defect"
        out = json.loads(result.stdout)
        said = out.get("systemMessage", "")
        assert "completion checkpoint" in said.lower(), out
        # It names what happened and how long it waited, not just that something went wrong.
        assert "not delivered" in said.lower(), said
        assert str(_WAIT_S) in said, said
        # Fail-open stays fail-open: a server that cannot answer does not hold the turn.
        assert out.get("decision") != "block", out

    def test_the_agent_is_handed_the_same_news_on_its_next_call(
        self, slow_server: _Scripted, git_repo: Path,
    ) -> None:
        session = f"s-{uuid.uuid4()}"
        _run(slow_server, git_repo, session, f"m-{uuid.uuid4().hex[:8]}")

        queue = Path(hook_path("hook_agent_dir", session, "")) / "pending-delivery"
        queued = sorted(p.name for p in queue.iterdir()) if queue.is_dir() else []
        assert queued, f"nothing was queued for the agent: {queue}"
        body = "\n".join((queue / name).read_text() for name in queued)
        assert "completion checkpoint" in body.lower(), body
        # Actionable: the one thing the agent can do about it.
        assert "think_about_whether_you_are_done" in body, body

    def test_the_admin_can_count_it(self, slow_server: _Scripted, git_repo: Path) -> None:
        _run(slow_server, git_repo, f"s-{uuid.uuid4()}", f"m-{uuid.uuid4().hex[:8]}")

        events = _events(slow_server)
        assert len(events) == 1, slow_server.posted
        payload = events[0].get("payload") or {}
        assert payload.get("outcome") == "missed", events[0]
        assert payload.get("project_id"), events[0]
        assert int(payload.get("waited_ms") or 0) > 0, events[0]

    def test_the_marker_is_not_set_so_the_next_turn_tries_again(
        self, slow_server: _Scripted, git_repo: Path,
    ) -> None:
        session = f"s-{uuid.uuid4()}"
        name = f"m-{uuid.uuid4().hex[:8]}"
        _run(slow_server, git_repo, session, name)

        marker = Path(hook_path("hook_session_dir", session)) / "completion-check"
        assert not marker.exists(), "a miss must not be remembered as a delivery"

    def test_the_person_is_told_once_per_session_not_every_turn(
        self, slow_server: _Scripted, git_repo: Path,
    ) -> None:
        """The screen line repeats — the person is watching THIS turn end. The agent's queued
        note does not: a server down for an hour would otherwise push the same sentence into
        every tool call of the session."""
        session = f"s-{uuid.uuid4()}"
        name = f"m-{uuid.uuid4().hex[:8]}"
        first = _run(slow_server, git_repo, session, name)
        second = _run(slow_server, git_repo, session, name)

        assert json.loads(first.stdout).get("systemMessage")
        assert json.loads(second.stdout).get("systemMessage")
        queue = Path(hook_path("hook_agent_dir", session, "")) / "pending-delivery"
        notes = [p for p in queue.iterdir() if "missed" in p.name] if queue.is_dir() else []
        assert len(notes) == 1, [p.name for p in notes]


class TestTheDeliveryStillWorks:
    """Controls: the success path is unchanged, and it is counted too — so the admin's number
    has a denominator rather than a count of misses with nothing to compare it to."""

    def test_a_delivered_checklist_blocks_once_and_is_counted(
        self, fast_server: _Scripted, git_repo: Path,
    ) -> None:
        session = f"s-{uuid.uuid4()}"
        name = f"m-{uuid.uuid4().hex[:8]}"
        result = _run(fast_server, git_repo, session, name)

        out = json.loads(result.stdout)
        assert out["decision"] == "block"
        assert "Completion Check" in out["reason"]
        assert out.get("systemMessage") is None, "nothing failed, so nothing is announced"

        events = _events(fast_server)
        assert len(events) == 1, fast_server.posted
        assert (events[0].get("payload") or {}).get("outcome") == "delivered", events[0]

        marker = Path(hook_path("hook_session_dir", session)) / "completion-check"
        assert marker.exists()
