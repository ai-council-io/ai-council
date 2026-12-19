"""The bridge names the branch git reads in the tree it names, measured when the call is made (defect 09173aad).

The tree header was never enough on its own: the server knows WHERE the client works but not what line that
checkout is on, and its only source for the line was the `context` hook — which fires on a file operation. A
session that starts and writes knowledge before opening a file has no reading anywhere, and its entry is written as
knowledge of the project with the "branch not measured" mark, although `git rev-parse --abbrev-ref HEAD` in that
very checkout answers (measured 2026-12-14, the dev stand: a write at 07:34, the session's first file read at 07:36).

So the bridge measures the branch where it already measures the tree, and names it on every tool call —
`X-AI-Council-Branch`. Measured PER CALL on purpose: a session that switches branches writes about the branch it
is on now, and a value taken once at start-up would be a stale anchor that nothing ever revisits (ADR-116).

Every test drives the REAL bridge as a subprocess against a recording server; what is asserted is what the server
RECEIVED. Mutations run against these tests, each red in its own place:

    measure once at start-up, not per call   -> test_a_checkout_between_two_calls_changes_what_they_carry
    send the branch on the handshake too     -> test_a_handshake_carries_no_branch
    name a branch outside a tree             -> test_a_bridge_started_outside_a_tree_names_no_branch
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.test_hooks.test_mcp_bridge import _Recorder, _serve
from tests.unit.test_hooks.test_the_bridge_asks_the_client_where_it_works import _Client, _elsewhere
from tests.unit.tree_identity import git_repo

BRANCH = "X-AI-Council-Branch"


@pytest.fixture
def recorder() -> Iterator[_Recorder]:
    rec = _Recorder()
    server, url = _serve(rec)
    rec.url = url  # type: ignore[attr-defined]
    yield rec
    server.shutdown()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, timeout=30, capture_output=True)  # noqa: S603, S607


def _checkout(repo: Path, branch: str) -> None:
    _git(repo, "checkout", "-q", "-b", branch)


def _branches(recorder: _Recorder, method: str) -> list[str | None]:
    """The branch header of every request of ``method`` the server received, in order."""
    return [
        next((v for k, v in request["headers"].items() if k.lower() == BRANCH.lower()), None)
        for request in recorder.requests
        if json.loads(request["body"] or "{}").get("method") == method
    ]


def test_a_tool_call_carries_the_branch_git_reads_in_the_tree(recorder: _Recorder, tmp_path: Path) -> None:
    project = git_repo(tmp_path / "project")
    _checkout(project, "feat/probe")
    client = _Client(recorder, project, tmp_path)
    client.initialize(roots=False)
    client.call(1)
    client.close()

    assert _branches(recorder, "tools/call") == ["feat/probe"]


def test_a_checkout_between_two_calls_changes_what_they_carry(recorder: _Recorder, tmp_path: Path) -> None:
    """The measurement is taken when the call is made — the anchor a write gets must be the line it is on NOW."""
    project = git_repo(tmp_path / "project")
    _checkout(project, "feat/first")
    client = _Client(recorder, project, tmp_path)
    client.initialize(roots=False)
    client.call(1)
    _checkout(project, "feat/second")
    client.call(2)
    client.close()

    assert _branches(recorder, "tools/call") == ["feat/first", "feat/second"]


def test_a_handshake_carries_no_branch(recorder: _Recorder, tmp_path: Path) -> None:
    """Only a tool call can write knowledge; the handshake and the listing keep paying nothing for a git run."""
    project = git_repo(tmp_path / "project")
    _checkout(project, "feat/probe")
    client = _Client(recorder, project, tmp_path)
    client.initialize(roots=False)
    client.send({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
    client.expect(lambda message: message.get("id") == 9)
    client.close()

    assert _branches(recorder, "initialize") == [None]
    assert _branches(recorder, "tools/list") == [None]


def test_a_bridge_started_outside_a_tree_names_no_branch(recorder: _Recorder, tmp_path: Path) -> None:
    """A folder in no tree has no line: the header stays off, as it does for the tree."""
    client = _Client(recorder, _elsewhere(tmp_path), tmp_path)
    client.initialize(roots=False)
    client.call(1)
    client.close()

    assert _branches(recorder, "tools/call") == [None]
