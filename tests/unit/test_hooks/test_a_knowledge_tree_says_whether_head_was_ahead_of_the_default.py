"""The knowledge-tree hook says whether the writer's HEAD was ahead of Council's default branch.

ADR-061 amendment 2026-10-28. A branch pushed together with its fast-forward into the default is never
seen ahead by the branch sweep, and after the merge Council's shallow clone cannot tell the merge from
descent. The writer's tree can, at the moment knowledge is written: its history is whole. The answer is
``yes`` only on a positive reading — the default's ref is there, the tree is not shallow, and no ref of
the default holds HEAD.

Real git throughout; Council is a stand-in HTTP server that lists the project's repositories and keeps
what the hook program's detached copy (`council-hooks … knowledge-tree --send`) POSTs, and that body is
read back through the gateway's own model, so a key the gateway does not declare would be lost here
exactly as it would be on the stand. Which repository names the default is held by the program's own
`council-hooks/tests/tree.rs`.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from api_gateway.routes.knowledge import KnowledgeTreeRecord

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env

_ENV = {
    **os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """`main` with one commit, and `feat/x` one commit ahead of it; HEAD on `feat/x`."""
    work = tmp_path / "ai_council"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / "a.txt").write_text("a", encoding="utf-8")
    _git(work, "add", "a.txt")
    _git(work, "commit", "-qm", "base")
    _git(work, "checkout", "-qb", "feat/x")
    (work / "b.txt").write_text("b", encoding="utf-8")
    _git(work, "add", "b.txt")
    _git(work, "commit", "-qm", "own work")
    return work


class TestHeadAgainstTheDefault:
    def test_own_work_is_ahead(self, repo: Path, council: _Stand) -> None:
        head = _git(repo, "rev-parse", "HEAD")

        assert _ahead(repo, head, "main", council) == {"default": "main", "ahead": "yes"}

    def test_a_commit_the_default_holds_is_not(self, repo: Path, council: _Stand) -> None:
        head = _git(repo, "rev-parse", "main")

        assert _ahead(repo, head, "main", council)["ahead"] == "no"

    def test_a_default_the_tree_does_not_have_is_unknown(self, repo: Path, council: _Stand) -> None:
        """The control for the vacuous `yes`: no ref of the default holds HEAD because there is none."""
        head = _git(repo, "rev-parse", "HEAD")

        assert _ahead(repo, head, "develop", council)["ahead"] == "unknown"

    def test_no_default_named_is_unknown(self, repo: Path, council: _Stand) -> None:
        assert _ahead(repo, _git(repo, "rev-parse", "HEAD"), "", council)["ahead"] == "unknown"

    def test_a_shallow_tree_is_unknown(self, repo: Path, tmp_path: Path, council: _Stand) -> None:
        shallow = tmp_path / "shallow"
        _git(tmp_path, "clone", "-q", "--depth=1", "--no-single-branch", f"file://{repo}", str(shallow))
        head = _git(shallow, "rev-parse", "origin/feat/x")

        assert _ahead(shallow, head, "main", council)["ahead"] == "unknown"

    def test_the_remote_default_is_read_when_there_is_no_local_one(
        self, repo: Path, tmp_path: Path, council: _Stand,
    ) -> None:
        clone = tmp_path / "clone"
        _git(tmp_path, "clone", "-q", f"file://{repo}", str(clone))   # checks out feat/x; main only as origin/main
        assert not _git(clone, "branch", "--list", "main")

        assert _ahead(clone, _git(clone, "rev-parse", "HEAD"), "main", council)["ahead"] == "yes"


class _Council(BaseHTTPRequestHandler):
    repositories: list[dict[str, object]] = []
    posted: list[bytes] = []

    def do_GET(self) -> None:  # noqa: N802 — the stdlib names it
        self._answer(json.dumps({"id": "p", "repositories": self.repositories}).encode())

    def do_POST(self) -> None:  # noqa: N802 — the stdlib names it
        _Council.posted.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        self._answer(b"{}")

    def _answer(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — matches BaseHTTPRequestHandler
        return


@dataclass(frozen=True)
class _Stand:
    """Council's address, and a HOME of the test's own for the program to run under."""

    url: str
    home: Path


@pytest.fixture
def council(tmp_path: Path) -> Iterator[_Stand]:
    _Council.repositories = [{"name": "only", "default_branch": "main"}]
    _Council.posted = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Council)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        (tmp_path / "home").mkdir()
        yield _Stand(f"http://127.0.0.1:{server.server_address[1]}", tmp_path / "home")
    finally:
        server.shutdown()
        server.server_close()


def _reading(cwd: Path, council: _Stand) -> dict[str, object]:
    """What the detached copy POSTs for a write in ``cwd``, read by the gateway's model and re-serialised
    the way the route sends it to graph-service — a key survives only if every hop declares it."""
    _Council.posted = []
    done = subprocess.run(  # noqa: S603 — the program under test
        [str(program()), "--agent", "claude-code", "knowledge-tree", "--send", str(cwd), "p", "p::knowledge/note/x"],
        env={**_ENV, **hook_isolation_env(), "HOME": str(council.home), "AI_COUNCIL_URL": council.url,
             "AI_COUNCIL_API_TOKEN": "t"},
        capture_output=True, text=True, check=False, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert len(_Council.posted) == 1, "one reading per write"
    record = KnowledgeTreeRecord.model_validate_json(_Council.posted[0])
    forwarded: dict[str, object] = json.loads(record.tree.model_dump_json())
    return forwarded


def _ahead(cwd: Path, head: str, default: str, council: _Stand) -> dict[str, object]:
    """``head_ahead`` of the reading, with Council naming ``default`` as the only repository's branch;
    ``head`` is the commit the test means HEAD to be, and is checked out first."""
    if head and _git(cwd, "rev-parse", "HEAD") != head:
        _git(cwd, "checkout", "-q", "--detach", head)
    _Council.repositories = [{"name": "only", "default_branch": default}]
    got = _reading(cwd, council)
    assert got["head"] == head, "the reading's HEAD is the one the case is about"
    answer = got["head_ahead"]
    assert isinstance(answer, dict)
    return answer


def test_the_reading_carries_the_answer_through_the_gateway(repo: Path, council: _Stand) -> None:
    forwarded = _reading(repo, council)

    assert forwarded["head_ahead"] == {"default": "main", "ahead": "yes"}
    assert forwarded["head"] == _git(repo, "rev-parse", "HEAD")
