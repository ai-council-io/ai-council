"""A branch-overlay export refuses to fill the disk the databases write to.

The hourly overlay sweep writes a whole branch tree to the clones filesystem for minutes — up to
~1.9 GiB measured on production (2026-10-07). On a single-host install that filesystem is also
the one Neo4j, PostgreSQL and Qdrant write to; on 2026-10-06 it ran out and Neo4j stopped. The
export now reads the free space and the tree's size first, and refuses — non-retryable, with both
numbers in the words a person reads on the sweep's row — when the tree would leave less than
`branch_overlay_min_free_gib`.

The real activity runs against a real repository; only the reading of the filesystem is set by
the test, because the free space of the machine running it is not something a test may depend on.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.disk_space import DiskSpace
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import (
    OverlayPlan,
    RepoToSync,
    export_branch_tree,
)
from temporalio.exceptions import ApplicationError

PID = "11111111-1111-1111-1111-111111111111"
GIB = 2**30
#: What the branch adds over main: big enough that "main fits, the branch does not" is a real case.
BRANCH_BYTES = 5 * 1024 * 1024


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(mod.settings, "clones_dir", root, raising=False)
    monkeypatch.setattr(mod.settings, "branch_overlay_min_free_gib", 10.0, raising=False)
    return root


@pytest.fixture
def repo(clones: Path) -> Path:
    repo_dir = clones / PID / "app"
    repo_dir.mkdir(parents=True)
    _git(repo_dir, "init", "-q", "-b", "main")
    _git(repo_dir, "config", "user.email", "t@e.com")
    _git(repo_dir, "config", "user.name", "T")
    (repo_dir / "base.txt").write_text("base")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "base")
    _git(repo_dir, "checkout", "-q", "-b", "feat/x")
    (repo_dir / "big.bin").write_bytes(b"x" * BRANCH_BYTES)
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "work")
    _git(repo_dir, "checkout", "-q", "main")
    return repo_dir


def _repos() -> list[RepoToSync]:
    return [RepoToSync(repo_id="r1", name="app", default_branch="main")]


def _plan(repo: Path) -> OverlayPlan:
    return OverlayPlan(
        repo_id="r1", branch="feat/x", keep=["big.bin"], rescan=["big.bin"],
        tip=_git(repo, "rev-parse", "feat/x"),
    )


def _free(monkeypatch: pytest.MonkeyPatch, available: int) -> None:
    monkeypatch.setattr(
        mod.disk_space, "measure", lambda _path: DiskSpace(total=200 * GIB, available=available),
    )


def _exports(clones: Path) -> list[Path]:
    return [p for p in clones.rglob("*") if p.is_file() and PID + "/app" not in p.as_posix()]


@pytest.mark.asyncio
async def test_an_export_with_room_to_spare_is_written(
    repo: Path, clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _free(monkeypatch, 10 * GIB + BRANCH_BYTES + 1024 * 1024)

    path = await export_branch_tree(PID, _repos(), _plan(repo))

    assert (Path(path) / "app" / "big.bin").stat().st_size == BRANCH_BYTES


@pytest.mark.asyncio
async def test_an_export_that_would_eat_the_reserve_is_refused_with_both_numbers(
    repo: Path, clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reserve alone fits; the reserve plus THIS branch's tree does not."""
    _free(monkeypatch, 10 * GIB + BRANCH_BYTES // 2)

    with pytest.raises(ApplicationError) as refused:
        await export_branch_tree(PID, _repos(), _plan(repo))

    error = refused.value
    assert error.non_retryable, "a full disk is not a blip; retrying writes the same tree again"
    words = str(error)
    assert "feat/x" in words
    assert "10.0 GiB free" in words, words           # what is free
    assert "the tree takes 5 MiB" in words, words
    assert "10.0 GiB must stay free" in words, words
    assert "AI_COUNCIL_BRANCH_OVERLAY_MIN_FREE_GIB" in words, words
    assert _exports(clones) == [], "the refused export still wrote files"


@pytest.mark.asyncio
async def test_the_size_judged_is_the_branch_tip_not_the_checkout(
    repo: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main (4 bytes) fits under this reading; feat/x (5 MiB more) does not. Judging the checkout
    would let it through."""
    _free(monkeypatch, 10 * GIB + 1024)

    with pytest.raises(ApplicationError):
        await export_branch_tree(PID, _repos(), _plan(repo))


@pytest.mark.asyncio
async def test_a_filesystem_that_cannot_be_measured_does_not_stop_the_export(
    repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Not knowing is not the same as having no room; the level alerts read the same filesystem."""
    def _unreadable(_path: object) -> DiskSpace:
        raise OSError("statvfs: Input/output error")

    monkeypatch.setattr(mod.disk_space, "measure", _unreadable)
    caplog.set_level(logging.WARNING, logger=mod.__name__)

    path = await export_branch_tree(PID, _repos(), _plan(repo))

    assert (Path(path) / "app" / "big.bin").exists()
    assert any("cannot measure free space" in r.getMessage() for r in caplog.records)
