"""repo_files sees the repository's own files and nothing nested inside it.

Driven against a throwaway git repository with the same shape as this one: a committed file,
a new file nobody committed, an ignored nested checkout (``.claude/worktrees/...``), a deleted
tracked file, and a directory that only looks like a checkout because it is ignored.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.unit.repo_files import repo_files


def _git(root: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 — fixed argv
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],  # noqa: S607
        cwd=root, check=True, capture_output=True,
    )


def test_it_walks_the_repository_and_not_the_checkouts_nested_in_it(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text(".claude/\ndist/\n", encoding="utf-8")
    for relative in ("services/api/Dockerfile", "gone/Dockerfile"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True)
        path.write_text("FROM scratch\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "seed")
    (tmp_path / "gone" / "Dockerfile").unlink()

    for relative in (
        "services/new/Dockerfile",                               # untracked, not ignored
        ".claude/worktrees/agent-x/services/api/Dockerfile",     # a nested checkout
        "dist/kit/Dockerfile",                                   # ignored build output
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("FROM scratch\n", encoding="utf-8")

    found = [p.relative_to(tmp_path).as_posix() for p in repo_files("Dockerfile*", root=tmp_path)]

    assert found == ["services/api/Dockerfile", "services/new/Dockerfile"]


def test_it_reads_this_repository() -> None:
    """Control: the real walk is not empty and does not reach into agent worktrees."""
    dockerfiles = repo_files("Dockerfile*")
    assert any(p.as_posix().endswith("services/api-gateway/Dockerfile") for p in dockerfiles)
    assert not any(".claude" in p.parts for p in dockerfiles)
