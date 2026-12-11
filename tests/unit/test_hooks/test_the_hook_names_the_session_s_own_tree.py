"""The context hook says which tree the FILE is in, which tree the SESSION is in, and who spawned it.

The context hook (`council-hooks context`) measures the branch beside the file it was called for.
Filed as the SESSION's branch whatever checkout the file lived in, that reading would anchor the
next knowledge entry of a session in a worktree on the main checkout's branch, permanently. The
gateway can only keep the two apart if the hook says both:

    tree=<digest>             the tree of the file measured (the digest of its toplevel)
    session_tree=<digest>     the tree of the hook payload's `cwd` — where the session works
    spawner_session=<id>      the id a spawner names this session's MCP calls with (the chat
                              bridge's dialog), from AI_COUNCIL_SPAWNER_SESSION_ID

The real hook runs against real git repositories, and a render route records the query it was
asked with. The session tree is cached per `cwd` in the session's state directory: it
costs a `git` process on a hook the agent waits for at every Read and Edit, and a directory's
toplevel does not change under a running session.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.hook_invocation_gate import current_state_root, hook_isolation_env
from tests.unit.test_hooks.context_program import RenderRoute, install_with_project
from tests.unit.tree_identity import hook_tree_id


def _tree_id(directory: Path) -> str:
    """The identity as the hook program names it (`tests/unit/tree_identity.py`) — never a third
    copy of the formula."""
    found = hook_tree_id(directory)
    assert len(found) == 16, f"no tree named for {directory}: {found!r}"
    return found


def _repo(root: Path) -> Path:
    """A repository with one commit: on an unborn branch `rev-parse HEAD` fails, and the hook
    then measures neither the branch nor the tree — a different case from the one under test."""
    root.mkdir(parents=True)
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run(["git", "init", "-q", "-b", root.name, str(root)], check=True, timeout=30)  # noqa: S607
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True, timeout=30)  # noqa: S603
    return root


class _Hook:
    """The context hook — on the program since HK-3.2 — in a sandbox, against a render route that
    records the query it was asked with, and a `git` on PATH that records what it was asked."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.program = install_with_project(tmp_path / "hooks")
        # An empty render: what is under test is the query the hook asks with.
        self.route = RenderRoute(json.dumps({"text": "", "convention_keys": [], "knowledge_shown": [],
                                             "receipt": "", "report": None}))
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.git_calls = tmp_path / "git.log"
        real_git = shutil.which("git")
        assert real_git
        (self.bin / "git").write_text(
            "#!/bin/bash\n"
            'printf "%s\\n" "$*" >> "' + str(self.git_calls) + '"\n'
            f'exec "{real_git}" "$@"\n',
        )
        (self.bin / "git").chmod(0o755)
        self.sessions: list[str] = []

    def run(self, *, cwd: Path, file: Path, session_id: str, spawner: str | None = None) -> dict[str, str]:
        env = {
            "HOME": str(self.tmp),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "CLAUDE_PROJECT_DIR": str(self.tmp),
            "AI_COUNCIL_PROJECT_NAME": "probe-project",
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_URL": self.route.url,
            "AI_COUNCIL_MCP_URL": f"{self.route.url}/mcp",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            **hook_isolation_env(),
        }
        if spawner is not None:
            env["AI_COUNCIL_SPAWNER_SESSION_ID"] = spawner
        payload = json.dumps({
            "hook_event_name": "PostToolUse", "session_id": session_id, "cwd": str(cwd),
            "tool_name": "Read", "tool_input": {"file_path": str(file)},
        })
        self.sessions.append(session_id)
        before = len(self.route.asked)
        proc = subprocess.run(  # noqa: S603 — the program built from this tree
            [str(self.program), "--agent", "claude-code", "context"],
            input=payload, capture_output=True, text=True, env=env, check=False, timeout=60,
        )
        fetched = [u for u in self.route.asked[before:] if "hooks/file-context" in u]
        assert len(fetched) == 1, f"expected one context fetch, got {fetched}; stderr={proc.stderr}"
        query = parse_qs(urlsplit(fetched[0]).query, keep_blank_values=True)
        return {key: values[0] for key, values in query.items()}

    def cleanup(self) -> None:
        self.route.close()
        for session_id in self.sessions:
            shutil.rmtree(current_state_root() / session_id, ignore_errors=True)


@pytest.fixture
def hook(tmp_path: Path) -> object:
    sandbox = _Hook(tmp_path)
    yield sandbox
    sandbox.cleanup()


def _file(tree: Path, name: str = "module.py") -> Path:
    path = tree / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x = 1\n")
    return path


def test_a_file_in_a_sibling_checkout_is_reported_with_both_trees(hook: _Hook, tmp_path: Path) -> None:
    main = _repo(tmp_path / "main")
    worktree = _repo(tmp_path / "feature")

    query = hook.run(cwd=worktree, file=_file(main), session_id=f"s-{uuid.uuid4().hex}")

    assert query["tree"] == _tree_id(main), "the reading belongs to the file's tree"
    assert query["session_tree"] == _tree_id(worktree), "and the session is somewhere else"
    assert query["branch"] == "main", "control: the branch measured is the file's"


def test_a_worktree_nested_inside_the_repository_is_still_another_tree(
    hook: _Hook, tmp_path: Path,
) -> None:
    """The layout of the 2026-09-18 report: parallel-stack slots as REAL linked worktrees
    INSIDE the repository (`<repo>/.claude/worktrees/slot-N`), the session in the main
    checkout. A path under the session's directory is not a file of the session's tree —
    the slot's `.git` is a file pointing elsewhere, and git answers with the slot's toplevel
    and branch. Reported that day: one read of a slot file, and the next knowledge entry
    landed on the slot's branch (`PROJ-10853`) instead of the session's (`PROJ-10831`)."""
    main = _repo(tmp_path / "PROJ-10831")
    slot = main / ".claude" / "worktrees" / "slot-1"
    subprocess.run(  # noqa: S603
        ["git", "-C", str(main), "worktree", "add", "-q", "-b", "PROJ-10853", str(slot)],  # noqa: S607
        check=True, timeout=30,
    )

    query = hook.run(cwd=main, file=_file(slot), session_id=f"s-{uuid.uuid4().hex}")

    assert query["branch"] == "PROJ-10853", "control: the reading is the slot's, as it must be"
    assert query["tree"] == _tree_id(slot)
    assert query["session_tree"] == _tree_id(main), (
        "the session works in the main checkout; naming the slot here is exactly the "
        "misfiling the report measured"
    )
    assert query["tree"] != query["session_tree"]


def test_a_file_in_the_session_s_own_tree_names_one_tree_twice(hook: _Hook, tmp_path: Path) -> None:
    worktree = _repo(tmp_path / "feature")

    query = hook.run(cwd=worktree / "src", file=_file(worktree), session_id=f"s-{uuid.uuid4().hex}")

    assert query["session_tree"] == query["tree"] == _tree_id(worktree)


def test_a_session_outside_any_checkout_names_no_session_tree(hook: _Hook, tmp_path: Path) -> None:
    """The chat bridge's shape: its cwd is the clones ROOT, not a repository."""
    clones = tmp_path / "clones"
    clone = _repo(clones / "big-crm")

    query = hook.run(cwd=clones, file=_file(clone), session_id=f"s-{uuid.uuid4().hex}")

    assert query["session_tree"] == ""
    assert query["tree"] == _tree_id(clone), "control: the file's tree is still measured"


def test_the_spawner_s_session_travels_and_a_malformed_one_does_not(hook: _Hook, tmp_path: Path) -> None:
    repo = _repo(tmp_path / "clone")

    named = hook.run(cwd=repo, file=_file(repo, "a.py"), session_id=f"s-{uuid.uuid4().hex}", spawner="ws-3f2a")
    hostile = hook.run(
        cwd=repo, file=_file(repo / "other", "b.py"), session_id=f"s-{uuid.uuid4().hex}",
        spawner="ws&tree=forged",
    )
    absent = hook.run(cwd=repo, file=_file(repo / "third", "c.py"), session_id=f"s-{uuid.uuid4().hex}")

    assert named["spawner_session"] == "ws-3f2a"
    assert hostile["spawner_session"] == "", "a value that would rewrite the query is dropped"
    assert hostile["tree"] == _tree_id(repo), "and it did not replace the real tree"
    assert absent["spawner_session"] == ""


def test_the_session_tree_is_asked_of_git_once_per_directory(hook: _Hook, tmp_path: Path) -> None:
    main = _repo(tmp_path / "main")
    worktree = _repo(tmp_path / "feature")
    session = f"s-{uuid.uuid4().hex}"

    first = hook.run(cwd=worktree, file=_file(main, "a.py"), session_id=session)
    second = hook.run(cwd=worktree, file=_file(main / "pkg", "b.py"), session_id=session)

    asked_about_cwd = [
        line for line in hook.git_calls.read_text().splitlines()
        if f"-C {worktree}" in line and "--show-toplevel" in line
    ]
    assert len(asked_about_cwd) == 1, asked_about_cwd
    assert first["session_tree"] == second["session_tree"] == _tree_id(worktree), (
        "control: the cached answer is the answer"
    )
