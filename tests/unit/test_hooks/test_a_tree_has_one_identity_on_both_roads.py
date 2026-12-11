"""A working tree has ONE identity, whether the hook or the session bridge names it.

Two roads carry it to the gateway, and they meet in one Redis hash field:

    council-hooks context     (on every Read/Write/Edit)  ?tree=<digest>            -> writes the field
    council-hooks mcp-bridge  (on every MCP call)         X-AI-Council-Tree: <...>  -> reads the field

The digest is sha256 of `git rev-parse --show-toplevel`, first 16 hex digits. Nothing on the wire
fails when the two drift: a bridge that hashed a path the hook never hashes (an unresolved symlink,
a trailing newline, a subdirectory) would simply never find a reading, and every knowledge write
would fall back to the per-project bucket — the refusal this identity exists to avoid.

So both are EXECUTED on the same directories — the context hook's own reading of a file there
(`council-hooks place tree-id`, `tests/unit/tree_identity.py`), and the real bridge started in the
directory, its header read off the wire — including the shapes where a naive implementation
diverges, and a PATH holding nothing but git. One of them is pinned to its known answer, so a
formula both roads changed alike cannot pass either.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_hooks.test_mcp_bridge import (  # noqa: F401
    _call,
    _run_bridge,
    _write_marker,
    recorder,
)
from tests.unit.tree_identity import git_repo as _git_repo
from tests.unit.tree_identity import hook_tree_id as _hook_tree_id


class _Bridge:
    """The real bridge started in a directory; ``tree_id`` is the tree header it sent ("" for none)."""

    def __init__(self, rec: Any, root: Path) -> None:  # noqa: ANN401
        self.rec, self.root = rec, root
        self.markers = root / "markers"
        self.markers.mkdir()
        _write_marker(self.markers, "session-from-hook")

    def tree_id(self, directory: str) -> str:
        _run_bridge(self.rec.url, [_call(1)], marker_dir=self.markers, cwd=Path(directory),
                    extra_env={"GIT_CEILING_DIRECTORIES": str(self.root)})
        return self.rec.header_values("X-AI-Council-Tree")[-1] or ""


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep git from climbing out of the temporary directory into a repository around it."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return tmp_path


@pytest.fixture
def bridge(recorder: Any, isolated: Path) -> _Bridge:  # noqa: ANN401, F811
    return _Bridge(recorder, isolated)


def test_a_repository_gets_the_same_identity_from_both(isolated: Path, bridge: _Bridge) -> None:
    repo = _git_repo(isolated / "checkout")
    from_hook = _hook_tree_id(repo)
    assert len(from_hook) == 16, f"the hook produced {from_hook!r}"
    assert bridge.tree_id(str(repo)) == from_hook


def test_the_identity_is_its_known_answer(isolated: Path) -> None:
    """The first 16 hex digits of the SHA-256 of `git rev-parse --show-toplevel`, nothing added."""
    repo = _git_repo(isolated / "checkout")
    top = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],  # noqa: S607
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.rstrip("\n")
    assert _hook_tree_id(repo) == hashlib.sha256(top.encode()).hexdigest()[:16]


def test_a_subdirectory_is_the_same_tree(isolated: Path, bridge: _Bridge) -> None:
    """The hook measures beside the FILE, the bridge from the client's start directory."""
    repo = _git_repo(isolated / "checkout")
    (repo / "services" / "api").mkdir(parents=True)
    assert bridge.tree_id(str(repo / "services" / "api")) == _hook_tree_id(repo)
    assert _hook_tree_id(repo / "services" / "api") == _hook_tree_id(repo)


def test_a_symlinked_start_directory_is_the_same_tree(isolated: Path, bridge: _Bridge) -> None:
    """git resolves the link; a bridge hashing its own cwd string would not."""
    repo = _git_repo(isolated / "real" / "checkout")
    link = isolated / "link"
    link.symlink_to(repo)
    assert bridge.tree_id(str(link)) == _hook_tree_id(repo)


def test_a_path_with_spaces_hashes_the_same(isolated: Path, bridge: _Bridge) -> None:
    repo = _git_repo(isolated / "my projects" / "the checkout")
    assert bridge.tree_id(str(repo)) == _hook_tree_id(repo)


def test_two_checkouts_are_two_trees(isolated: Path, bridge: _Bridge) -> None:
    """Control: an identity that every directory shares would pass every test above."""
    first = _git_repo(isolated / "a")
    second = _git_repo(isolated / "b")
    assert _hook_tree_id(first) != _hook_tree_id(second)
    assert bridge.tree_id(str(first)) != bridge.tree_id(str(second))


def test_a_repository_without_a_commit_is_one_tree_on_both_roads(isolated: Path, bridge: _Bridge) -> None:
    """An unborn branch: the hook's first question (`--abbrev-ref HEAD --show-toplevel`) is refused,
    the bridge's (`--show-toplevel`) is not — `knowledge/note/6f3c0bd4cc85472d99999f6c908ee0d3`."""
    repo = isolated / "fresh"
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k == "GIT_CEILING_DIRECTORIES"}
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True, timeout=30, env=env)  # noqa: S603, S607
    from_bridge = bridge.tree_id(str(repo))
    assert len(from_bridge) == 16, f"control: the bridge named {from_bridge!r}"
    assert _hook_tree_id(repo) == from_bridge


def test_outside_a_working_tree_neither_names_one(isolated: Path, bridge: _Bridge) -> None:
    plain = isolated / "not-a-repo"
    plain.mkdir()
    assert _hook_tree_id(plain) == ""
    assert bridge.tree_id(str(plain)) == ""


def test_the_hook_names_the_tree_with_nothing_but_git(isolated: Path, bridge: _Bridge) -> None:
    """macOS has `shasum -a 256` and no `sha256sum`: the identity must need no digest tool on the
    machine. The program hashes on its own, so a PATH with git alone is enough."""
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed, so no tree can be staged")
    repo = _git_repo(isolated / "checkout")
    only_git = isolated / "only-git"
    only_git.mkdir()
    (only_git / "git").symlink_to(git)

    assert _hook_tree_id(repo, path=str(only_git)) == bridge.tree_id(str(repo))
