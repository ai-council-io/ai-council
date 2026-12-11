"""git_branches.tree_size — what exporting a commit writes, read from git before writing it.

The branch-overlay export writes a whole branch tree to the clones filesystem every hour (up to
~1.9 GiB measured on production 2026-10-07), which on a single-host install is the disk every
database writes to. It refuses when that tree would leave too little free; the size it judges by is
this one. Pinned against a real repository, and against what `export_tree` actually writes.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.export import export_tree, tree_size


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _git(repo_dir, "init", "-q", "-b", "main")
    _git(repo_dir, "config", "user.email", "t@e.com")
    _git(repo_dir, "config", "user.name", "T")
    (repo_dir / "a.txt").write_bytes(b"a" * 1000)
    (repo_dir / "deep" / "er").mkdir(parents=True)
    (repo_dir / "deep" / "er" / "b with space.bin").write_bytes(b"\0" * 300)
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "small")
    return repo_dir


@pytest.mark.asyncio
async def test_the_size_is_every_blob_in_the_tree(repo: Path) -> None:
    assert await tree_size(repo, _git(repo, "rev-parse", "HEAD")) == 1300


@pytest.mark.asyncio
async def test_it_is_the_size_of_the_commit_asked_for_not_of_the_checkout(repo: Path) -> None:
    small = _git(repo, "rev-parse", "HEAD")
    (repo / "big.bin").write_bytes(b"x" * 50_000)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "big")

    assert await tree_size(repo, small) == 1300
    assert await tree_size(repo, _git(repo, "rev-parse", "HEAD")) == 51_300


@pytest.mark.asyncio
async def test_it_is_what_the_export_writes(repo: Path, tmp_path: Path) -> None:
    """The estimate and the export read the same tree: the bytes written equal the size."""
    commit = _git(repo, "rev-parse", "HEAD")
    dest = tmp_path / "export"

    assert await export_tree(repo, commit, dest)
    written = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
    assert written == await tree_size(repo, commit)


@pytest.mark.asyncio
async def test_a_commit_git_does_not_know_has_no_size(repo: Path) -> None:
    """Not zero: an unknown size must not read as "it fits"."""
    assert await tree_size(repo, "0" * 40) is None
