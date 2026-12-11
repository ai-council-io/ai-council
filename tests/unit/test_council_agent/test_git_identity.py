"""Tests for the shared diff-identity helper (T-WD-010, ADR-034).

The helper is the single source of truth for the ``(head_sha,
working_tree_hash)`` pair the ``GetDiff`` handler emits and the
file-watcher daemon recomputes on file mutation.  The tests pin three
properties:

* Determinism — same repo state ⇒ same identity bytes.
* Sensitivity — every mutation kind (HEAD move, staged, unstaged,
  untracked) must change ``working_tree_hash`` so the watcher can
  detect it.
* Error surface — when ``git`` exits non-zero, the helper raises
  :class:`GitIdentityError` with the failing command + stderr excerpt
  so the watcher can log + skip without re-querying.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from council_agent.git_identity import (
    DiffIdentity,
    GitIdentityError,
    compute_diff_identity,
)


def _run_git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env=env,
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def task_repo(tmp_path: Path) -> Iterator[Path]:
    """Build ``<tmp>/repo`` as a git repo with one initial commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _run_git(repo, "init", "--initial-branch=main")
    (repo / "README.md").write_text("hello\n")
    _run_git(repo, "add", "README.md")
    _run_git(repo, "commit", "-m", "initial")
    yield repo


@pytest.mark.asyncio
async def test_identity_shape(task_repo: Path) -> None:
    """Happy path: clean repo returns a 40-char SHA + 64-char hash."""
    identity = await compute_diff_identity(task_repo)
    assert isinstance(identity, DiffIdentity)
    assert len(identity.head_sha) == 40
    int(identity.head_sha, 16)  # hex
    assert len(identity.working_tree_hash) == 64
    int(identity.working_tree_hash, 16)


@pytest.mark.asyncio
async def test_clean_working_tree_hashes_empty_porcelain_plus_diff(task_repo: Path) -> None:
    """A clean checkout's hash is sha256 over an empty porcelain output
    plus a NUL separator plus an empty diff body — the same composite
    structure that any non-clean tree builds on top of."""
    identity = await compute_diff_identity(task_repo)
    expected_hash = hashlib.sha256(b"\x00").hexdigest()
    assert identity.working_tree_hash == expected_hash


@pytest.mark.asyncio
async def test_deterministic_across_calls(task_repo: Path) -> None:
    """Same repo state ⇒ same identity bytes — the watcher relies on this
    to detect "no change" between scans."""
    a = await compute_diff_identity(task_repo)
    b = await compute_diff_identity(task_repo)
    assert a == b


@pytest.mark.asyncio
async def test_unstaged_edit_changes_working_tree_hash(task_repo: Path) -> None:
    """Editing a tracked file flips the porcelain output → hash differs.

    The watcher fires ``TaskDiffChangedRequest`` exactly when this
    field changes, so the test is the contract for the push channel."""
    before = await compute_diff_identity(task_repo)
    (task_repo / "README.md").write_text("hello world\n")
    after = await compute_diff_identity(task_repo)
    assert after.head_sha == before.head_sha
    assert after.working_tree_hash != before.working_tree_hash


@pytest.mark.asyncio
async def test_staged_change_changes_working_tree_hash(task_repo: Path) -> None:
    """``git add`` of an edit changes the porcelain status code from
    `` M`` to ``M `` — the porcelain bytes differ, so the hash must too."""
    (task_repo / "README.md").write_text("staged change\n")
    unstaged = await compute_diff_identity(task_repo)
    _run_git(task_repo, "add", "README.md")
    staged = await compute_diff_identity(task_repo)
    assert staged.head_sha == unstaged.head_sha
    assert staged.working_tree_hash != unstaged.working_tree_hash


@pytest.mark.asyncio
async def test_untracked_file_changes_working_tree_hash(task_repo: Path) -> None:
    """Untracked files appear in porcelain output — the watcher must
    notice them so the diff cache can refresh."""
    before = await compute_diff_identity(task_repo)
    (task_repo / "new.py").write_text("print('hi')\n")
    after = await compute_diff_identity(task_repo)
    assert after.working_tree_hash != before.working_tree_hash


@pytest.mark.asyncio
async def test_new_commit_changes_head_sha(task_repo: Path) -> None:
    """A new commit moves HEAD; the porcelain output and diff body go
    back to empty so ``working_tree_hash`` resets to the clean-tree
    sentinel (porcelain || NUL || diff = ``b"\\x00"``)."""
    before = await compute_diff_identity(task_repo)
    (task_repo / "README.md").write_text("v2\n")
    _run_git(task_repo, "add", "README.md")
    _run_git(task_repo, "commit", "-m", "v2")
    after = await compute_diff_identity(task_repo)
    assert after.head_sha != before.head_sha
    assert after.working_tree_hash == hashlib.sha256(b"\x00").hexdigest()


@pytest.mark.asyncio
async def test_in_place_edit_to_modified_file_changes_working_tree_hash(task_repo: Path) -> None:
    """Appending content to a file that's *already* ``M``-modified must
    flip the hash so the file_watcher emits a fresh push event.
    Porcelain alone is content-blind to such edits — both states show
    `` M README.md`` — so this contract pins the diff body's
    contribution to the hash. Without it, the workspace UI sits stale
    until the user reloads (the user-visible bug behind T-WD-010
    push-channel staleness reports).
    """
    (task_repo / "README.md").write_text("first edit\n")
    first = await compute_diff_identity(task_repo)
    (task_repo / "README.md").write_text("first edit\nsecond edit\n")
    second = await compute_diff_identity(task_repo)
    assert second.head_sha == first.head_sha
    assert second.working_tree_hash != first.working_tree_hash


@pytest.mark.asyncio
async def test_non_git_dir_raises_git_identity_error(tmp_path: Path) -> None:
    """``git rev-parse`` against a non-repo exits non-zero — the
    helper translates that into :class:`GitIdentityError` so the
    watcher can log + skip without crashing."""
    bare = tmp_path / "not-a-repo"
    bare.mkdir()
    with pytest.raises(GitIdentityError) as excinfo:
        await compute_diff_identity(bare)
    assert "rev-parse" in str(excinfo.value)
    assert excinfo.value.command == "rev-parse HEAD"
    assert excinfo.value.excerpt  # non-empty stderr excerpt
