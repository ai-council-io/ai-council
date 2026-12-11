"""The material sweep's clock, and the one root it must never mistake for garbage.

**What this file does NOT do.** It never runs git. Every root here is a directory
this test built, so the sweep is judged against a fixture — and a fixture cannot
discover the fact the whole design rests on. That fact was measured live before a
line of the sweep existed, with a real `git init` + `fetch` in a scratch
directory, printing three mtimes after each step::

                            root         .git         FETCH_HEAD
    after init              1788909930   1788909930   ABSENT
    after fetch --depth 1   1788909930   1788909931   1788909931
    after fetch --deepen    1788909930   1788909933   1788909933
    after a READ (cat-file) 1788909930   1788909933   1788909933

`ensure_material` does `git init` + `fetch` and never checks anything out — the
root holds `.git` and nothing else — so **the root's own mtime is frozen at
creation and never moves again**, while `.git` moves on the opening fetch and on
every deepen. A sweep keyed on the root would therefore delete a root that is
fetched into hourly, exactly `max_age` after it was first created, and would look
correct in every test whose fixture created the two together.

`test_a_root_whose_git_moved_survives_an_ancient_root_directory` is that
measurement turned into a discriminating input: it is the only test here that can
tell the two clocks apart, and it goes red against the version keyed on the root.

**The second thing it does not do: observe a live run.** The sweep has no oracle
for "a reviewer is standing in this root right now" — the reviewer is an
`agent-job-worker` HOST process and the sweep runs inside the orchestrator
container, so `/proc` cannot be shared, and the run's own writes (its MCP config)
go to the system temp dir rather than into the root. What stands in for that
oracle is a FLOOR under the max age, derived from `review_run_budget_seconds`
rather than restated: a run cannot outlive its own budget, so a max age above the
budget cannot reach a live root. The floor covers a run of
``_CALLS_COVERED`` model calls; beyond that the bound is exceeded, and that is a
stated limit rather than an impossibility, because `review_run_budget_seconds` is
unbounded in the call count.

**Why one oracle is proportionate here**, when the destructive-action convention
asks for two: the material is derived from the remote and from nothing else. A
wrong deletion costs a re-fetch, and a run whose root is removed mid-flight fails
and is re-runnable — no finding, no verdict and no user text lives here. That is
a different risk class from the reaper that deleted a live task's docker store,
and the sentence is here rather than in a report because a reader deciding
whether to add the second oracle needs it at the site.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from ai_council_shared.agent_budgets import review_run_budget_seconds
from orchestrator_service.activities import review_material
from orchestrator_service.config import settings

_HOUR = 3600.0
_DAY = 24 * _HOUR


@pytest.fixture
def clones_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(settings, "clones_dir", root)
    return root


def _age(path: Path, seconds: float) -> None:
    when = time.time() - seconds
    os.utime(path, (when, when))


def _material(
    clones_dir: Path,
    project_id: str,
    repo_id: str,
    *,
    git_age_s: float | None,
    root_age_s: float | None = None,
) -> Path:
    """A material root shaped like the one `ensure_material` leaves behind.

    ``git_age_s`` of ``None`` builds a root whose ``git init`` never succeeded —
    a directory with no ``.git`` in it, which is a state the real code can reach
    and which must still age out.

    ``root_age_s`` defaults to ``git_age_s`` because that is the ordinary case;
    passing it separately is what makes the two clocks distinguishable.
    """
    root = clones_dir / "review-material" / project_id / repo_id
    root.mkdir(parents=True)
    if git_age_s is not None:
        git = root / ".git"
        git.mkdir()
        (git / "FETCH_HEAD").write_text("sha\n")
        _age(git, git_age_s)
    _age(root, root_age_s if root_age_s is not None else (git_age_s or 0.0))
    return root


@pytest.fixture
def sweepable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A max age low enough to be reachable in a test, floor stepped aside.

    The floor is what keeps the sweep off live material in production, so a test
    that wanted to observe ANY removal would otherwise have to age its fixtures
    past the floor, which is days on the shipped numbers. Lowering the floor rather than the clock keeps every test
    below reading the real setting.
    """
    monkeypatch.setattr(review_material, "_CALLS_COVERED", 0)
    monkeypatch.setattr(settings, "review_material_stale_max_age_seconds", int(_HOUR))


@pytest.mark.asyncio
@pytest.mark.usefixtures("sweepable")
class TestTheClockIsGits:
    async def test_a_root_last_fetched_long_ago_is_removed(
        self, clones_dir: Path,
    ) -> None:
        root = _material(clones_dir, "p1", "r1", git_age_s=5 * _HOUR)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 1
        assert not root.exists()

    async def test_a_root_fetched_within_the_max_age_survives(
        self, clones_dir: Path,
    ) -> None:
        root = _material(clones_dir, "p1", "r1", git_age_s=60.0)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 0
        assert root.exists()

    async def test_a_root_whose_git_moved_survives_an_ancient_root_directory(
        self, clones_dir: Path,
    ) -> None:
        """The discriminating input the live measurement exists for.

        This is what EVERY reused root looks like after its second run: the
        directory was created weeks ago and never written to again, and git
        fetched into it a minute ago. A sweep keyed on the root's mtime deletes
        it; the one keyed on `.git` keeps it. Nothing else in this file can tell
        those two implementations apart.
        """
        root = _material(clones_dir, "p1", "r1", git_age_s=60.0, root_age_s=30 * _DAY)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 0, (
            "a root fetched into a minute ago was swept — the sweep is reading "
            "the ROOT's mtime, which `git init` freezes and nothing ever moves"
        )
        assert root.exists()

    async def test_a_root_whose_init_failed_ages_out_on_its_own_mtime(
        self, clones_dir: Path,
    ) -> None:
        """No `.git` at all: the fallback clock must still reclaim it.

        `ensure_material` creates the directory before it runs `git init`, so a
        failed init leaves a root nothing will ever refresh. Keyed on `.git`
        alone it would live forever.
        """
        root = _material(clones_dir, "p1", "r1", git_age_s=None, root_age_s=5 * _HOUR)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 1
        assert not root.exists()


@pytest.mark.asyncio
@pytest.mark.usefixtures("sweepable")
class TestWhatTheSweepLeavesBehind:
    async def test_an_emptied_project_dir_is_pruned(self, clones_dir: Path) -> None:
        root = _material(clones_dir, "p1", "r1", git_age_s=5 * _HOUR)

        await review_material.sweep_stale_review_material()

        assert not root.parent.exists()

    async def test_a_project_dir_with_a_survivor_is_kept(
        self, clones_dir: Path,
    ) -> None:
        old = _material(clones_dir, "p1", "r-old", git_age_s=5 * _HOUR)
        fresh = _material(clones_dir, "p1", "r-fresh", git_age_s=60.0)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 1
        assert not old.exists()
        assert fresh.exists()
        assert fresh.parent.is_dir()

    async def test_a_missing_area_is_a_noop(self, clones_dir: Path) -> None:
        # Nothing has ever been reviewed on this install.
        assert await review_material.sweep_stale_review_material() == 0

    async def test_a_repo_dir_resolving_outside_the_area_is_refused(
        self, clones_dir: Path, tmp_path: Path,
    ) -> None:
        """A symlinked project dir must not let the sweep delete elsewhere.

        The volume one level up holds every project's ANALYSIS clone, which is
        what a climb out of this area reaches.
        """
        outside = tmp_path / "analysis-clone"
        outside.mkdir()
        (outside / ".git").mkdir()
        _age(outside / ".git", 30 * _DAY)
        _age(outside, 30 * _DAY)

        area = clones_dir / "review-material"
        area.mkdir(parents=True)
        (area / "p1").symlink_to(tmp_path, target_is_directory=True)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 0
        assert outside.exists()
        assert (outside / ".git").exists()


@pytest.mark.asyncio
class TestTheFloorUnderTheMaxAge:
    async def test_a_max_age_below_the_longest_run_cannot_reach_live_material(
        self, clones_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An operator asking for a one-minute max age does not get one.

        A review run holds its material for its whole length and refreshes
        `.git` only at the opening fetch, so a max age shorter than a run is a
        sweep that deletes material out from under a reviewer. The floor is the
        stand-in for the liveness oracle this sweep cannot have.
        """
        monkeypatch.setattr(settings, "review_material_stale_max_age_seconds", 60)
        root = _material(clones_dir, "p1", "r1", git_age_s=6 * _HOUR)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 0, (
            "a 6-hour-old root was swept under a 60-second setting — the floor "
            "is not being applied, so an operator can configure a sweep that "
            "deletes material a running reviewer is still fetching into"
        )
        assert root.exists()

    async def test_the_floor_is_the_budget_itself_not_a_second_literal(self) -> None:
        """Raising the run budget raises the floor, with no edit here.

        Pins the RELATIONSHIP rather than the number: a floor restated as a
        literal is a second cap, and the shorter of two caps wins silently.
        """
        assert review_material._min_safe_max_age() == review_run_budget_seconds(
            review_material._CALLS_COVERED,
        )

    async def test_the_shipped_default_already_clears_the_floor(self) -> None:
        """The configuration an installer produces is not silently overridden.

        A default below the floor would work — it is clamped — but every deploy
        would run with a max age nobody wrote down.
        """
        assert (
            settings.review_material_stale_max_age_seconds
            >= review_material._min_safe_max_age()
        )


def _staged_rule(clones_dir: Path, name: str, *, age_s: float) -> Path:
    """A rule body `stage_review_rules` left in the ``review-rules`` area (ADR-169)."""
    path = clones_dir / "review-rules" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("A rule.", encoding="utf-8")
    _age(path, age_s)
    return path


@pytest.mark.asyncio
@pytest.mark.usefixtures("sweepable")
class TestStagedRuleBodiesAgeOutByUse:
    """A staged body is touched by every dispatch that names it, so its mtime is its last
    USE; an edited rule leaves its old body behind under the old name, and only age reclaims
    it. The same max age and floor as the material: a body a live run still names is younger
    than the longest run by construction."""

    async def test_a_body_nobody_staged_for_long_is_removed(self, clones_dir: Path) -> None:
        stale = _staged_rule(clones_dir, "a" * 32 + ".md", age_s=5 * _HOUR)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 1
        assert not stale.exists()

    async def test_a_body_used_recently_survives(self, clones_dir: Path) -> None:
        fresh = _staged_rule(clones_dir, "b" * 32 + ".md", age_s=60.0)

        assert await review_material.sweep_stale_review_material() == 0
        assert fresh.exists()

    async def test_bodies_are_swept_on_an_install_that_never_fetched_material(
        self, clones_dir: Path,
    ) -> None:
        """A blind review stages rules and fetches nothing, so no material area exists."""
        stale = _staged_rule(clones_dir, "c" * 32 + ".md", age_s=5 * _HOUR)
        assert not (clones_dir / "review-material").exists()

        await review_material.sweep_stale_review_material()

        assert not stale.exists()


def _knowledge_review_run(clones_dir: Path, project_id: str, run_id: str, *, age_s: float) -> Path:
    """A knowledge-review run's staged bodies (ADR-195, KC-2.4) that its run never dropped."""
    run_dir = clones_dir / "knowledge-review" / project_id / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    body = run_dir / "0.md"
    body.write_text("An entry's body.", encoding="utf-8")
    _age(body, age_s)
    _age(run_dir, age_s)
    return run_dir


@pytest.mark.asyncio
@pytest.mark.usefixtures("sweepable")
class TestKnowledgeReviewBodiesAgeOut:
    """A run drops its bodies when it ends; one that died first leaves them, and age reclaims
    them. Same max age and floor as the material: no review run outlives the floor."""

    async def test_a_dead_run_s_bodies_are_removed(self, clones_dir: Path) -> None:
        stale = _knowledge_review_run(clones_dir, "p1", "run-dead", age_s=5 * _HOUR)

        removed = await review_material.sweep_stale_review_material()

        assert removed == 1
        assert not stale.exists()
        assert not stale.parent.exists(), "the emptied project directory is pruned"

    async def test_a_live_run_s_bodies_survive(self, clones_dir: Path) -> None:
        fresh = _knowledge_review_run(clones_dir, "p1", "run-live", age_s=60.0)
        _knowledge_review_run(clones_dir, "p1", "run-dead", age_s=5 * _HOUR)

        assert await review_material.sweep_stale_review_material() == 1
        assert fresh.exists()
