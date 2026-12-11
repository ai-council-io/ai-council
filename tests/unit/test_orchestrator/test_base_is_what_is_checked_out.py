"""The base graph describes what is CHECKED OUT, not the default branch (B4.5).

For a Council-side clone the two always agree — it is cloned at the default
branch. For a ``local`` project they need not: the repository is a symlink to the
user's own working tree, and they may be standing on any branch.

Assuming the default there is wrong in both directions at once:

* the checked-out branch gets an overlay of its difference from a base it
  already IS — the same content stored twice;
* a reader on the real default branch gets NO overlay (skipped as "its
  difference from itself is empty") and is served the base graph, which
  describes someone else's branch.

Neither announces itself, which is why these tests assert the rule rather than
the plumbing.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.analysis_contract import read_overlay_paths
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import (
    OverlayPlan,
    RepoToSync,
    StaleOverlaySpec,
    plan_overlay_recompute,
)

PID = "11111111-1111-1111-1111-111111111111"


def _keep(plan: OverlayPlan) -> list[str]:
    """The plan's keep-set, read from its paths file the way the worker reads it."""
    return read_overlay_paths(Path(plan.paths_file)).keep


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """main has ``base.txt``; ``feat/x`` adds ``work.txt`` and IS checked out."""
    root = tmp_path / "clones"
    monkeypatch.setattr(mod.settings, "clones_dir", root, raising=False)
    repo_dir = root / PID / "app"
    repo_dir.mkdir(parents=True)
    _git(repo_dir, "init", "-q", "-b", "main")
    _git(repo_dir, "config", "user.email", "t@e.com")
    _git(repo_dir, "config", "user.name", "T")
    (repo_dir / "base.txt").write_text("base")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "base")
    _git(repo_dir, "checkout", "-q", "-b", "feat/x")
    (repo_dir / "work.txt").write_text("work")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "work")
    return repo_dir


def _repos() -> list[RepoToSync]:
    """One repository named ``app`` — which is why every `keep` below reads
    ``app/…`` (D2). The plan speaks the PROJECT's coordinates: the overlay's
    nodes are exported under the repository's name, and they are kept by exact
    path membership in this list."""
    return [RepoToSync(repo_id="r1", name="app", default_branch="main")]


def _stale(branch: str) -> list[StaleOverlaySpec]:
    return [StaleOverlaySpec(repo_id="r1", branch=branch)]


@pytest.mark.asyncio
class TestThePlanMeasuresAgainstTheCheckout:
    async def test_the_checked_out_branch_gets_no_overlay(
        self, repo: Path,
    ) -> None:
        """It IS the base. An overlay of its difference from itself would store
        the same content twice."""
        plans = await plan_overlay_recompute(PID, _repos(), _stale("feat/x"))

        assert plans == []

    async def test_the_default_branch_gets_one_when_it_is_not_the_base(
        self, repo: Path,
    ) -> None:
        """The case that used to be skipped, leaving main's readers with a base
        graph describing someone else's branch."""
        plans = await plan_overlay_recompute(PID, _repos(), _stale("main"))

        assert len(plans) == 1
        assert plans[0].branch == "main"

    async def test_that_overlay_holds_main_s_difference_from_the_checkout(
        self, repo: Path,
    ) -> None:
        """``work.txt`` exists in the base graph (it is checked out) and not on
        main, so main's overlay must say so."""
        plans = await plan_overlay_recompute(PID, _repos(), _stale("main"))

        assert _keep(plans[0]) == ["app/work.txt"]

    async def test_the_planned_commit_is_the_branch_tip(self, repo: Path) -> None:
        plans = await plan_overlay_recompute(PID, _repos(), _stale("main"))

        assert plans[0].tip == _git(repo, "rev-parse", "main")


@pytest.mark.asyncio
class TestWhenTheyAgree:
    async def test_a_clone_on_its_default_branch_behaves_as_before(
        self, repo: Path,
    ) -> None:
        """The Council-clone case, and the phase invariant: nothing changes for
        a repository checked out where it is supposed to be."""
        _git(repo, "checkout", "-q", "main")

        assert await plan_overlay_recompute(PID, _repos(), _stale("main")) == []

        plans = await plan_overlay_recompute(PID, _repos(), _stale("feat/x"))
        assert len(plans) == 1
        assert _keep(plans[0]) == ["app/work.txt"]


@pytest.mark.asyncio
class TestDetachedHead:
    async def test_it_falls_back_to_the_default_branch(self, repo: Path) -> None:
        """A commit is not a branch. Falling back to the default is the same
        behaviour the phase had before, which beats refusing to plan at all."""
        _git(repo, "checkout", "-q", _git(repo, "rev-parse", "HEAD"))

        plans = await plan_overlay_recompute(PID, _repos(), _stale("feat/x"))

        assert len(plans) == 1
        assert _keep(plans[0]) == ["app/work.txt"]
