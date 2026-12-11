"""The review clone deepens until it can name where a branch left its base — and no further.

`review_fork_point` answers "needs history" on a clone too shallow to see the fork; this is the
caller that acts on that answer, in the one place that holds the network credential
(`ensure_material`). Two properties, each measured on real git:

* the fork point of a branch whose base moved on — and of a branch already merged — is found
  from a clone that started ONE commit deep;
* commits the clone already holds are not fetched again. A review is now dispatched in parts,
  one prologue per part, and a fetch per prologue cost a minute each on production.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ai_council_shared.review_material import ensure_material
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,  # noqa: S607
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{name}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"touch {name}")
    return _git(repo, "rev-parse", "HEAD")


def _area(tmp_path: Path) -> StagingArea:
    return StagingArea(tmp_path / "volume", REVIEW_MATERIAL_AREA)


def _origin(tmp_path: Path, *, merged: bool = False, later: int = 6) -> dict[str, str]:
    """develop a..b, task cut after b (two commits), develop gains *later* commits.

    With ``merged`` the task is merged into develop by a merge commit before develop moves
    on — the shape of PROJ-10387 in production.
    """
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "--initial-branch=develop")
    _commit(origin, "a.py")
    cut = _commit(origin, "b.py")
    _git(origin, "checkout", "-q", "-b", "task")
    _commit(origin, "task/one.py")
    head = _commit(origin, "task/two.py")
    _git(origin, "checkout", "-q", "develop")
    merge = ""
    if merged:
        _git(origin, "merge", "-q", "--no-ff", "-m", "Merge branch 'task' into 'develop'", "task")
        merge = _git(origin, "rev-parse", "HEAD")
    for i in range(later):
        _commit(origin, f"other/{i}.py")
    return {
        "remote": f"file://{origin}", "cut": cut, "head": head, "merge": merge,
        "base_tip": _git(origin, "rev-parse", "develop"), "origin": str(origin),
    }


class TestTheForkIsReachedByDeepening:
    async def test_an_unmerged_branch_from_a_clone_one_commit_deep(
        self, tmp_path: Path,
    ) -> None:
        o = _origin(tmp_path)
        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=o["remote"],
            wanted=[o["base_tip"], o["head"]],
            fork_of=(o["base_tip"], o["head"]),
            initial_depth=1,
        )
        assert outcome.unreadable_reason == ""
        assert outcome.fork is not None
        assert outcome.fork.sha == o["cut"], outcome.fork
        assert outcome.fork.merged_at == ""
        assert outcome.deepened

    async def test_a_merged_branch_is_measured_as_its_merge_request(
        self, tmp_path: Path,
    ) -> None:
        o = _origin(tmp_path, merged=True)
        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=o["remote"],
            wanted=[o["base_tip"], o["head"]],
            fork_of=(o["base_tip"], o["head"]),
            initial_depth=1,
        )
        assert outcome.fork is not None
        assert outcome.fork.sha == o["cut"], outcome.fork
        assert outcome.fork.merged_at == o["merge"]

    async def test_a_fork_beyond_the_limit_is_named_rather_than_guessed(
        self, tmp_path: Path,
    ) -> None:
        o = _origin(tmp_path, later=12)
        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=o["remote"],
            wanted=[o["base_tip"], o["head"]],
            fork_of=(o["base_tip"], o["head"]),
            initial_depth=1, deepen_limit=2,
        )
        assert outcome.fork is not None
        assert outcome.fork.sha == ""
        assert outcome.fork.needs_history
        assert "2 commits" in outcome.fork.reason, outcome.fork.reason

    async def test_no_fork_is_asked_for_when_none_is_wanted(self, tmp_path: Path) -> None:
        o = _origin(tmp_path)
        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=o["remote"], wanted=[o["head"]],
        )
        assert outcome.fork is None


class TestHeldCommitsAreNotFetchedAgain:
    async def test_a_second_prologue_needs_no_network(self, tmp_path: Path) -> None:
        o = _origin(tmp_path)
        area = _area(tmp_path)
        first = await ensure_material(
            area, "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
        )
        assert first.unreadable_reason == ""

        # The remote disappears. A prologue that fetched anyway would now fail.
        Path(o["origin"]).rename(tmp_path / "gone")
        second = await ensure_material(
            area, "p", "r", remote=o["remote"], wanted=[o["base_tip"], o["head"]],
        )
        assert second.unreadable_reason == ""
        assert second.resolvable == {o["base_tip"], o["head"]}

    async def test_control_a_commit_it_does_not_hold_still_goes_to_the_remote(
        self, tmp_path: Path,
    ) -> None:
        o = _origin(tmp_path)
        area = _area(tmp_path)
        await ensure_material(area, "p", "r", remote=o["remote"], wanted=[o["cut"]])
        Path(o["origin"]).rename(tmp_path / "gone")
        answer = await ensure_material(
            area, "p", "r", remote=o["remote"], wanted=["f" * 40],
        )
        assert answer.unreadable_reason, "a missing commit must send the clone to the remote"
