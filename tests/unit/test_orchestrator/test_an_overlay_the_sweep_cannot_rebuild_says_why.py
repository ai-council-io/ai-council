"""A stale overlay the planner cannot plan is REPORTED, never dropped in silence.

## What it used to do instead

`plan_overlay_recompute` walked the stale set and `continue`d past three cases without a
word: a repository it had no entry for, a branch whose ref (or whose base's ref) was gone,
and a branch that IS the base. The sweep then logged `N of M ordered rebuilds finished` —
and M counted branches that CANNOT be rebuilt, so on a project whose base branch is itself
stale the line read `0 of 1` for ever, which is the shape of a broken rebuild and not of a
case with nothing to do.

Two different facts shared one number:

* **fewer rebuilds than ordered because a rebuild failed** — something to fix;
* **fewer rebuilds than ordered because the order was impossible** — nothing to fix, and the
  reason is known at the moment the planner declines.

The denominator now counts only what could have answered the question (the project's
tri-state rule), and every skip carries its reason to the journal.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.git_branches.refs import BranchRef, BranchReport
from orchestrator_service.activities.sync_branches import (
    RepoToSync,
    StaleOverlaySpec,
    plan_overlay_recompute_v2,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_GONE = "33333333-3333-3333-3333-333333333333"


async def _plan(tmp_path: Path, stale: list[StaleOverlaySpec]) -> Any:  # noqa: ANN401
    async def _list(_repo_dir: Path) -> BranchReport:
        return BranchReport(refs=[BranchRef("main", "base1"), BranchRef("feat/x", "head1")])

    async def _changed(_d: Path, **_k: object) -> list[str]:
        return ["a.py"]

    with patch(
        "orchestrator_service.activities.sync_branches.list_branches", _list,
    ), patch(
        "orchestrator_service.activities.sync_branches.changed_paths", _changed,
    ), patch(
        "orchestrator_service.activities.sync_branches.settings",
    ) as cfg:
        cfg.clones_dir = str(tmp_path)
        return await plan_overlay_recompute_v2(
            PID,
            [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            stale,
        )


def _spec(**kw: Any) -> StaleOverlaySpec:  # noqa: ANN401
    base: dict[str, Any] = {
        "repo_id": REPO_A, "branch": "feat/x", "computed_from": "mark1",
        "tip": "head1", "base_computed_from": "base1", "base_tip": "base1",
        "base_branch": "main",
    }
    return StaleOverlaySpec(**{**base, **kw})


@pytest.mark.asyncio
class TestWhatThePlannerDeclines:
    async def test_a_repository_it_does_not_know_is_named(self, tmp_path: Path) -> None:
        """The sweep passes the repositories it swept; a stale row for any other one is a
        graph that remembers a repository the project no longer lists."""
        out = await _plan(tmp_path, [_spec(repo_id=REPO_GONE)])

        assert out.plans == []
        assert [s.branch for s in out.skipped] == ["feat/x"]
        assert "repositor" in out.skipped[0].reason.lower(), out.skipped[0].reason

    async def test_a_branch_whose_ref_is_gone_is_named(self, tmp_path: Path) -> None:
        """Deleted between the sweep reading the graph and the planner reading git — a race
        the sweep runs into on every busy project, and a rebuild that cannot happen."""
        out = await _plan(tmp_path, [_spec(branch="feat/vanished")])

        assert out.plans == []
        assert [(s.branch, "ref" in s.reason) for s in out.skipped] == [
            ("feat/vanished", True),
        ]

    async def test_the_base_branch_itself_is_named(self, tmp_path: Path) -> None:
        """Its difference from itself is empty, and the base graph already describes it. A
        legitimate, permanent skip — and the one that used to make a project read `0 of 1`
        for ever, because it can never leave the stale set by being rebuilt."""
        out = await _plan(tmp_path, [_spec(branch="main", tip="base1")])

        assert out.plans == []
        assert [s.branch for s in out.skipped] == ["main"]
        assert "base" in out.skipped[0].reason.lower()

    async def test_the_control_plans_what_it_can(self, tmp_path: Path) -> None:
        """Without it, a planner that declined EVERYTHING would satisfy all three above."""
        out = await _plan(tmp_path, [_spec()])

        assert [p.branch for p in out.plans] == ["feat/x"]
        assert out.skipped == []

    async def test_one_impossible_order_does_not_cost_the_possible_ones(
        self, tmp_path: Path,
    ) -> None:
        """Per-branch isolation, which is what makes the skip a report rather than a stop."""
        out = await _plan(tmp_path, [_spec(branch="main", tip="base1"), _spec()])

        assert [p.branch for p in out.plans] == ["feat/x"]
        assert [s.branch for s in out.skipped] == ["main"]
