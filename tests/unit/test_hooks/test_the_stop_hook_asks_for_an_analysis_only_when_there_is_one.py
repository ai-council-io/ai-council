"""The Stop hook — `council-hooks finish-analysis` since HK-3.1, `finish_analysis.sh` before — asks for a
re-analysis only when it has a change set to name.

## What production did (2026-09-17)

`big-crm`: 21 analyses in a day, 13 of them from one hook client, and the queue resolved
eleven of those to the same head. Two properties of this hook produced them:

1. **It sent a list it could not encode.** `hook_json_string_array` returns `[]` AND a non-zero
   status when neither `jq` nor `python3` can be used — the encoder's own comment names this trap
   ("an `[]` that means 'nothing changed' and an `[]` that means 'nothing could encode the list'
   must not be the same bytes"). The hook read neither, and posted `changed_files: []`, which the
   gateway then read as a MANUAL FULL analysis of the whole project.
2. **It re-sent an unchanged set inside its own debounce window.** The window's override fired
   whenever the session file was newer than the marker — touched by any edit, including one that
   changes no PATH — so the batch re-fired on turn after turn with the same list.

And the window was keyed by PROJECT alone, so two worktrees of one project — the ordinary shape of
this repository's own work — silenced each other's analyses instead of each getting one.

Every case below drives the REAL hook program, placed beside a copy of the package as an install lays
them out, against a stand that records each batch it is sent. Each uses its own project id, its own
`HOME` and its own temporary tree, so a live session's state is never read or written.

The first property — a list nothing could encode — belonged to the bash hook, which encoded with
`jq` or `python3` and could find neither; the program encodes the list itself and has no such input,
so its case left with the bash hook.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env, hook_path
from tests.waiting import finished_lines, wait_for_value_blocking

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

#: How long a Stop that must ask for nothing is given to ask anyway: the window the runs here
#: always had. The POST is detached, so "nothing was sent" means something only after it.
_QUIET_S = 5.0


class _Batches(BaseHTTPRequestHandler):
    """Records the body of every POST to /api/v1/analysis, and answers as a switched-off stand does."""

    posts: Path

    def do_POST(self) -> None:  # noqa: N802 - the handler's name is http.server's
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path == "/api/v1/analysis":
            with self.posts.open("a", encoding="utf-8") as out:
                out.write(body + "\n")
        answer = b'{"job_id": "", "status": "ignored"}'
        self.send_response(202)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - http.server's signature
        return


class _Stand:
    """The hook package in a sandbox with the program beside it, a git tree, and a stand that records
    every batch it is sent."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "ai-council-conventions"
        shutil.copytree(HOOKS, self.hooks)
        self.program = tmp_path / "ai-council-bin" / "council-hooks"
        self.program.parent.mkdir()
        shutil.copy2(program(), self.program)
        self.project_id = str(uuid.uuid4())
        self.project_name = f"aicouncil-storm-{self.project_id[:8]}"
        self.posts = tmp_path / "posts.log"
        handler = type("Batches", (_Batches,), {"posts": self.posts})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        (self.hooks / "config.json").write_text(
            json.dumps({
                "api_url": self.url,
                "api_token": "tok",
                "timeout": 1,
                "connect_timeout": 1,
                "retries": 1,
                "retry_delay": 1,
                "projects": {self.project_name: self.project_id},
            }),
            encoding="utf-8",
        )

    def tree(self, name: str) -> Path:
        """A git repository with one commit and one uncommitted change."""
        root = self.tmp / name
        root.mkdir(parents=True)
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, timeout=30)  # noqa: S607
        (root / "mod.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run([*git, "add", "mod.py"], check=True, timeout=30)  # noqa: S603
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True, timeout=30)  # noqa: S603
        (root / "mod.py").write_text("x = 2\n", encoding="utf-8")
        return root

    def run(self, tree: Path) -> list[str]:
        """Fire the Stop hook for `tree` and wait for the request it must send; return what it sent."""
        before = len(finished_lines(self.posts))
        self._fire(tree)
        return wait_for_value_blocking(
            lambda: finished_lines(self.posts), lambda posted: len(posted) > before,
            f"the Stop hook in {tree.name} to ask for an analysis",
        )[before:]

    def run_expecting_nothing(self, tree: Path) -> list[str]:
        """Fire the Stop hook for `tree` and return what it sent within `_QUIET_S` — for a run that must send nothing.

        A quiet window, not a wait: nothing arriving can end it early, so its length is both the
        cost and the strength of the check.
        """
        before = len(finished_lines(self.posts))
        self._fire(tree)
        time.sleep(_QUIET_S)
        return finished_lines(self.posts)[before:]

    def _fire(self, tree: Path) -> None:
        env = {
            "HOME": str(self.tmp / "home"),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "CLAUDE_PROJECT_DIR": str(tree),
            "AI_COUNCIL_PROJECT_NAME": self.project_name,
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            **hook_isolation_env(),
        }
        Path(env["HOME"]).mkdir(exist_ok=True)
        payload = json.dumps({
            "hook_event_name": "Stop", "session_id": f"storm-{uuid.uuid4()}", "cwd": str(tree),
        })
        subprocess.run(  # noqa: S603
            [str(self.program), "--agent", "claude-code", "finish-analysis"],
            input=payload, capture_output=True, text=True, env=env, check=False, timeout=60,
        )


@pytest.fixture
def stand(tmp_path: Path):
    """Everything the hook writes lives under this test's private places (ADR-123): nothing to sweep."""
    made = _Stand(tmp_path)
    yield made
    made.server.shutdown()
    made.server.server_close()


def test_a_change_set_is_sent_once_inside_the_debounce_window(stand: _Stand) -> None:
    tree = stand.tree("checkout")

    first = stand.run(tree)
    assert first, "control: the first Stop with a real change set must ask for an analysis"
    assert stand.project_id in first[0]

    # The session file is what the window's override used to read, and touching it is what every
    # edit does. It carries the SAME path git already reports (relative, as `hook_changed_files`
    # prints it), so the set is unchanged — an edit to a file already in the list.
    session_file = hook_path("hook_project_changed_file", stand.project_id, hooks=stand.hooks)
    session_file.write_text("mod.py\n", encoding="utf-8")

    second = stand.run_expecting_nothing(tree)

    assert second == [], "the same change set was asked for twice inside one window"


def test_a_change_set_that_grew_is_sent(stand: _Stand) -> None:
    """The control for the case above: suppression must follow the SET, not the clock."""
    tree = stand.tree("checkout")
    assert stand.run(tree), "control: the first analysis"

    # STAGED, not merely created: `hook_changed_files` is `git diff HEAD`, which does not see an
    # untracked file — so a test that only wrote one would assert nothing about the set.
    (tree / "second.py").write_text("y = 1\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        ["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@example.test",  # noqa: S607
         "add", "second.py"],
        check=True, timeout=30,
    )

    assert stand.run(tree), "a file that was not in the last set must reach the analysis"


def test_two_worktrees_of_one_project_do_not_silence_each_other(stand: _Stand) -> None:
    """Two checkouts of one project are the ordinary shape here, and each does its own work."""
    first_tree = stand.tree("checkout")
    second_tree = stand.tree("worktree")

    assert stand.run(first_tree), "control: the first checkout asks"
    assert stand.run(second_tree), "the second checkout was silenced by the first one's window"
