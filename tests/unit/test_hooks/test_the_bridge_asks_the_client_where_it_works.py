"""The bridge asks the client which folders it works in (MCP ``roots``) and names their tree (HK-7.43).

Measured 2026-12-04 (knowledge/note/6049fb388a5248c789425ca6eb3911ca, step plan (2)): VS Code starts
a server from the user's ``mcp.json`` in ``HOME``, not in the project, so the folder the bridge was
started in names no tree there; its ``roots/list`` names the workspace folders. Terminal agents start
the bridge in their own folder and either answer ``roots`` with that folder or do not declare it.

Every test drives the REAL bridge as a subprocess; the test is the client (it answers the bridge's
``roots/list``) and a recording HTTP server is mcp-server. What is asserted is what the server
RECEIVED, and what the client was asked.

Mutations run against these tests, each red in the named place:

    never ask the client                        -> test_the_tree_comes_from_the_client_s_root
    forward the client's answer to the server   -> test_the_tree_comes_from_the_client_s_root
    first root's tree when two trees differ     -> test_two_trees_name_no_tree
    send at once instead of waiting the answer  -> test_a_request_sent_before_the_answer_waits_for_it
    keep waiting on a question never answered   -> test_a_client_that_never_answers_holds_nobody_for_long
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.test_mcp_bridge import _Recorder, _serve, bridge_command
from tests.unit.tree_identity import git_repo, hook_tree_id

TREE = "X-AI-Council-Tree"


@pytest.fixture
def recorder() -> Iterator[_Recorder]:
    rec = _Recorder()
    server, url = _serve(rec)
    rec.url = url  # type: ignore[attr-defined]
    yield rec
    server.shutdown()


class _Client:
    """The client side of one bridge: writes lines to it, reads what it writes back."""

    def __init__(self, recorder: _Recorder, cwd: Path, tmp_path: Path) -> None:
        markers = tmp_path / "markers"
        markers.mkdir(exist_ok=True)
        env = {
            **hook_isolation_env(),
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path / "home"),
            "AI_COUNCIL_MCP_URL": recorder.url,  # type: ignore[attr-defined]
            "AI_COUNCIL_MCP_TOKEN": "aic_test",
            "AI_COUNCIL_SESSION_MARKER_DIR": str(markers),
            "AI_COUNCIL_MCP_BRIDGE_TIMEOUT_S": "10",
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        }
        self.proc = subprocess.Popen(  # noqa: S603 — the program under test
            bridge_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, text=True, cwd=str(cwd),
        )
        self.lines: queue.Queue[dict[str, Any]] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            if line.strip():
                self.lines.put(json.loads(line))

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def expect(self, wanted: Callable[[dict[str, Any]], bool], timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            try:
                message = self.lines.get(timeout=left)
            except queue.Empty:
                break
            if wanted(message):
                return message
        raise AssertionError("the bridge did not write the message the test waited for")

    def nothing(self, wanted: Callable[[dict[str, Any]], bool], within: float) -> None:
        deadline = time.monotonic() + within
        while (left := deadline - time.monotonic()) > 0:
            try:
                message = self.lines.get(timeout=left)
            except queue.Empty:
                return
            assert not wanted(message), f"the bridge wrote what it must not: {message}"

    def initialize(self, *, roots: bool = True) -> None:
        capabilities = {"roots": {"listChanged": True}} if roots else {}
        self.send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": capabilities,
            "clientInfo": {"name": "test-client", "version": "0"},
        }})
        self.expect(lambda m: m.get("id") == 0)
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def asked_roots(self) -> dict[str, Any]:
        return self.expect(lambda m: m.get("method") == "roots/list")

    def answer_roots(self, request: dict[str, Any], *folders: Path) -> None:
        roots = [{"uri": folder.as_uri(), "name": folder.name} for folder in folders]
        self.send({"jsonrpc": "2.0", "id": request["id"], "result": {"roots": roots}})

    def call(self, message_id: int, method: str = "tools/call") -> None:
        self.send({"jsonrpc": "2.0", "id": message_id, "method": method, "params": {"name": "x"}})
        self.expect(lambda m: m.get("id") == message_id)

    def close(self) -> None:
        assert self.proc.stdin and self.proc.stderr
        # Not communicate(): it flushes the stdin closed here, and its stdout read races `_read`.
        self.proc.stdin.close()
        self.proc.wait(timeout=30)
        errors = self.proc.stderr.read()
        if errors.strip():
            print(f"bridge stderr:\n{errors}")  # noqa: T201 — shown only when a test fails


def _trees(recorder: _Recorder, method: str) -> list[str | None]:
    """The tree header of every request of ``method`` the server received, in order."""
    return [
        next((v for k, v in r["headers"].items() if k.lower() == TREE.lower()), None)
        for r in recorder.requests
        if json.loads(r["body"] or "{}").get("method") == method
    ]


def _expected(directory: Path, tmp_path: Path) -> str:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        return hook_tree_id(directory)


def _elsewhere(tmp_path: Path) -> Path:
    """A folder in no tree — where VS Code starts the bridge (``HOME``)."""
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    return folder


def test_the_tree_comes_from_the_client_s_root(recorder: _Recorder, tmp_path: Path) -> None:
    project = git_repo(tmp_path / "project")
    client = _Client(recorder, _elsewhere(tmp_path), tmp_path)
    client.initialize()
    request = client.asked_roots()
    client.answer_roots(request, project)
    client.call(1)
    client.close()

    assert _trees(recorder, "tools/call") == [_expected(project, tmp_path)]
    assert all(json.loads(r["body"]).get("id") != request["id"] for r in recorder.requests), (
        "the client's answer to the bridge's own question must not go up to the server"
    )
    assert request["method"] == "roots/list" and "params" not in request or request["params"] == {}, (
        "control: the question is the protocol's own request, nothing the client must be taught"
    )


def test_a_changed_list_is_asked_again(recorder: _Recorder, tmp_path: Path) -> None:
    first = git_repo(tmp_path / "first")
    second = git_repo(tmp_path / "second")
    client = _Client(recorder, _elsewhere(tmp_path), tmp_path)
    client.initialize()
    client.answer_roots(client.asked_roots(), first)
    client.call(1)
    client.nothing(lambda m: m.get("method") == "roots/list", within=0.5)
    client.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
    client.answer_roots(client.asked_roots(), second)
    client.call(2)
    client.close()

    assert _trees(recorder, "tools/call") == [_expected(first, tmp_path), _expected(second, tmp_path)]


def test_two_trees_name_no_tree(recorder: _Recorder, tmp_path: Path) -> None:
    """Two lines are the agent's choice to make (HK-D25), not the bridge's to guess."""
    first = git_repo(tmp_path / "first")
    second = git_repo(tmp_path / "second")
    (first / "sub").mkdir()
    client = _Client(recorder, first, tmp_path)
    client.initialize()
    client.answer_roots(client.asked_roots(), first, second)
    client.call(1)
    client.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
    client.answer_roots(client.asked_roots(), first, first / "sub")
    client.call(2)
    client.close()

    assert _trees(recorder, "tools/call") == [None, _expected(first, tmp_path)], (
        "two trees name none — not the started-in folder's either; one tree in two folders is that tree"
    )


def test_an_empty_answer_leaves_the_folder_the_bridge_was_started_in(
    recorder: _Recorder, tmp_path: Path,
) -> None:
    """Crush declares ``roots`` and answers an empty list (measured): that is "unknown", not "no tree"."""
    checkout = git_repo(tmp_path / "checkout")
    client = _Client(recorder, checkout, tmp_path)
    client.initialize()
    client.answer_roots(client.asked_roots())
    client.call(1)
    client.close()

    assert _trees(recorder, "tools/call") == [_expected(checkout, tmp_path)]


def test_a_root_in_no_tree_names_no_tree(recorder: _Recorder, tmp_path: Path) -> None:
    """The client said where it works; the folder it was started in is not asked instead."""
    checkout = git_repo(tmp_path / "checkout")
    plain = tmp_path / "plain"
    plain.mkdir()
    client = _Client(recorder, checkout, tmp_path)
    client.initialize()
    client.answer_roots(client.asked_roots(), plain)
    client.call(1)
    client.close()

    assert _trees(recorder, "tools/call") == [None]


def test_a_client_without_roots_is_not_asked(recorder: _Recorder, tmp_path: Path) -> None:
    checkout = git_repo(tmp_path / "checkout")
    client = _Client(recorder, checkout, tmp_path)
    client.initialize(roots=False)
    client.call(1)
    client.nothing(lambda m: m.get("method") == "roots/list", within=0.5)
    client.close()

    assert _trees(recorder, "tools/call") == [_expected(checkout, tmp_path)]


def test_a_client_that_never_answers_holds_nobody_for_long(recorder: _Recorder, tmp_path: Path) -> None:
    checkout = git_repo(tmp_path / "checkout")
    client = _Client(recorder, checkout, tmp_path)
    client.initialize()
    client.asked_roots()
    started = time.monotonic()
    client.call(1)
    first = time.monotonic() - started
    started = time.monotonic()
    client.call(2)
    second = time.monotonic() - started
    client.close()

    assert first < 5.0, f"the first call waited {first:.1f} s for an answer that never came"
    assert second < 1.0, f"a later call waited {second:.1f} s: the unanswered question still holds calls"
    assert _trees(recorder, "tools/call") == [_expected(checkout, tmp_path)] * 2


def test_a_request_sent_before_the_answer_waits_for_it(recorder: _Recorder, tmp_path: Path) -> None:
    """VS Code sends ``tools/list`` right after ``initialized``, before it answers ``roots/list``."""
    project = git_repo(tmp_path / "project")
    client = _Client(recorder, _elsewhere(tmp_path), tmp_path)
    client.initialize()
    request = client.asked_roots()
    client.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    time.sleep(0.3)
    client.answer_roots(request, project)
    client.expect(lambda m: m.get("id") == 1)
    client.close()

    assert _trees(recorder, "tools/list") == [_expected(project, tmp_path)]


def test_each_question_has_an_id_of_its_own(recorder: _Recorder, tmp_path: Path) -> None:
    """The client matches an answer to a question by id, and a server request may use numbers."""
    client = _Client(recorder, _elsewhere(tmp_path), tmp_path)
    client.initialize()
    first = client.asked_roots()
    client.answer_roots(first)
    client.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
    second = client.asked_roots()
    client.answer_roots(second)
    client.close()

    assert first["jsonrpc"] == "2.0" and isinstance(first["id"], str)
    assert first["id"] != second["id"]
