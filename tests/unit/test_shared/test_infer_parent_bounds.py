"""The reachability index and the bound that lets candidates be skipped unasked.

``infer_parent`` ranks candidates by ``|merge-base(B,C)..B|``, and each such
measurement costs three git processes. On the 747-branch project
``big-crm`` that was 44 170 pairs — 1 226 s of a 1 308 s sweep, against a
10-minute activity timeout (measured 2026-08-04).

The rebuild does not make the measurement cheaper. It makes most of them
unnecessary, using one inequality:

    |A(B) \\ A(C)|  <=  |merge-base(B,C)..B|

The merge-base is a common ancestor, so everything IT reaches the candidate
reaches too; the commits the candidate lacks are therefore a subset of the
commits counted from the merge-base. The left side needs no git call at all —
it comes from a reachability index built once per repository — so a candidate
whose bound already reaches the best rank so far can be refused without asking.

**Bound, not substitute.** The two sides are equal wherever a single merge-base
exists, and swapping the ranking onto the cheap side was tried on 2026-08-04: it
moved 15 of 747 real parents, several into two-branch cycles. The inequality
survives criss-cross merges; the equality does not. ``TestTheBoundIsNeverWrong``
is what holds that line, and it includes a criss-cross shape on purpose.
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import (
    ReachabilityIndex,
    _downstream_from_index,
    _downstream_tips,
    _lower_bounds,
    build_reachability_index,
)
from ai_council_shared.git_branches.refs import BranchRef, list_branches
from ai_council_shared.git_branches.runner import run_git, spawn_git

from tests.git_branches_modules import patch_everywhere

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, env={**os.environ, **_ENV},
    ).stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / f"{name}.txt").write_text(name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)


def _init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "root")


def _flat(repo: Path) -> None:
    _init(repo)
    for name, commits in (("a", 2), ("b", 3), ("c", 1)):
        _git(repo, "checkout", "-q", "-b", name, "main")
        for i in range(commits):
            _commit(repo, f"{name}{i}")
    _git(repo, "checkout", "-q", "main")


def _stacked(repo: Path) -> None:
    _init(repo)
    for name, cut_from in (("a", "main"), ("b", "a"), ("c", "b")):
        _git(repo, "checkout", "-q", "-b", name, cut_from)
        _commit(repo, f"{name}0")
        _commit(repo, f"{name}1")
    _git(repo, "checkout", "-q", "main")


def _absorbed_a_sibling(repo: Path) -> None:
    """The shape that defeated the floor: a branch that merged another in.

    Its own commits are few, but the merged sibling's commits are reachable from
    the sibling, so the union covers them and the floor collapses — while the
    distance from any merge-base still counts every one of them.
    """
    _init(repo)
    _git(repo, "checkout", "-q", "-b", "sib", "main")
    for i in range(4):
        _commit(repo, f"sib{i}")
    _git(repo, "checkout", "-q", "-b", "absorber", "main")
    _commit(repo, "absorber0")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge sib", "sib")
    _commit(repo, "absorber1")
    _git(repo, "checkout", "-q", "main")


def _criss_cross(repo: Path) -> None:
    """Two branches that merged EACH OTHER, so they have two merge-bases.

    This is where ``|A(B) \\ A(C)|`` stops being equal to the distance from the
    merge-base git happens to pick, and the whole reason the cheap metric is
    used only as a bound.
    """
    _init(repo)
    _git(repo, "checkout", "-q", "-b", "x", "main")
    _commit(repo, "x0")
    _git(repo, "checkout", "-q", "-b", "y", "main")
    _commit(repo, "y0")
    _git(repo, "checkout", "-q", "x")
    _git(repo, "merge", "-q", "--no-ff", "-m", "x takes y", "y")
    _git(repo, "checkout", "-q", "y")
    _git(repo, "merge", "-q", "--no-ff", "-m", "y takes x", "x~1")
    _commit(repo, "y1")
    _git(repo, "checkout", "-q", "main")


def _descendants(repo: Path) -> None:
    _init(repo)
    _git(repo, "checkout", "-q", "-b", "base", "main")
    _commit(repo, "base0")
    _git(repo, "checkout", "-q", "-b", "child", "base")
    _commit(repo, "child0")
    _git(repo, "checkout", "-q", "-b", "grandchild", "child")
    _commit(repo, "grand0")
    _git(repo, "checkout", "-q", "main")


def _twins(repo: Path) -> None:
    """Branches sharing a tip, where ties decide the answer."""
    _init(repo)
    _git(repo, "checkout", "-q", "-b", "a", "main")
    _commit(repo, "a0")
    _git(repo, "branch", "twin")
    _git(repo, "branch", "another")
    _git(repo, "checkout", "-q", "main")


SHAPES: dict[str, Callable[[Path], None]] = {
    "flat": _flat,
    "stacked": _stacked,
    "absorbed_a_sibling": _absorbed_a_sibling,
    "criss_cross": _criss_cross,
    "descendants": _descendants,
    "twins": _twins,
}


async def _parents(repo: Path, *, indexed: bool = True) -> dict[str, str]:
    """Every branch's parent, the way the sweep asks: one index for the whole pass.

    ``indexed=False`` hands over an index that answers nothing — the per-pair road a
    repository takes when the graph read failed, and the differential below compares against.
    """
    refs = (await list_branches(repo)).refs
    index = (
        await build_reachability_index(repo, refs)
        if indexed else ReachabilityIndex.unavailable("the per-pair road, for comparison")
    )
    return {
        ref.name: (await infer_parent(
            repo, branch=ref, candidates=refs, default_branch="main", index=index,
        ))[0]
        for ref in refs
    }


def _true_distance(repo: Path, branch: BranchRef, candidate: BranchRef) -> int:
    """What the ranking actually measures, asked of git directly."""
    base = _git(repo, "merge-base", branch.tip_sha, candidate.tip_sha)
    return int(_git(repo, "rev-list", "--count", f"{base}..{branch.tip_sha}"))


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SHAPES))
class TestTheBoundIsNeverWrong:
    """The inequality the whole rebuild rests on, checked pair by pair."""

    async def test_it_never_exceeds_the_true_distance(
        self, shape: str, tmp_path: Path,
    ) -> None:
        repo = tmp_path / shape
        SHAPES[shape](repo)
        refs = (await list_branches(repo)).refs
        index = await build_reachability_index(repo, refs)
        assert index.available, index.unavailable_reason

        for branch in refs:
            others = [r for r in refs if r.name != branch.name]
            bounds = _lower_bounds(
                index, branch.tip_sha, others,
            )
            assert bounds is not None
            for candidate in others:
                assert bounds[candidate.name] <= _true_distance(
                    repo, branch, candidate,
                ), (
                    f"{shape}: bound for {branch.name} -> {candidate.name} "
                    f"({bounds[candidate.name]}) exceeds its true distance"
                )


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SHAPES))
class TestSkippingChangesNoAnswer:
    async def test_same_parents_as_asking_every_candidate(
        self, shape: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The differential. Without an index nothing is skipped and every
        candidate is measured — the behaviour this replaced."""
        repo = tmp_path / shape
        SHAPES[shape](repo)

        pruned = await _parents(repo)
        exhaustive = await _parents(repo, indexed=False)

        assert pruned == exhaustive

    async def test_same_parents_with_no_floor_either(
        self, shape: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both short-circuits off at once: the plain quadratic scan."""
        repo = tmp_path / shape
        SHAPES[shape](repo)

        fast = await _parents(repo)

        async def _no_floor(*_a: object, **_k: object) -> int | None:
            return None

        patch_everywhere(monkeypatch, "_distance_floor", _no_floor)
        slow = await _parents(repo, indexed=False)

        assert fast == slow


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SHAPES))
class TestTheIndexAnswersContainmentItself:
    """The index replaced a ``for-each-ref --contains`` per branch.

    That call cost 123.8 ms and ran 754 times — 93.3 s of a 346 s sweep — to
    establish something the graph read had already computed. Replacing it is
    only safe if the two agree exactly, so they are compared here rather than
    argued about.
    """

    async def test_it_matches_what_git_reports(
        self, shape: str, tmp_path: Path,
    ) -> None:
        repo = tmp_path / shape
        SHAPES[shape](repo)
        refs = (await list_branches(repo)).refs
        tips = {r.tip_sha for r in refs}
        index = await build_reachability_index(repo, refs)
        assert index.available, index.unavailable_reason

        for branch in refs:
            from_index = _downstream_from_index(
                index, branch.tip_sha,
            )
            from_git = await _downstream_tips(
                repo, branch.tip_sha,
            )
            # git also reports refs that are not candidates; only the tips the
            # caller can act on are comparable.
            assert from_index == (from_git & tips), (
                f"{shape}: containment for {branch.name} disagrees"
            )


@pytest.mark.asyncio
class TestTheIndexIsBuiltOncePerRepository:
    async def test_a_whole_pass_reads_the_commit_graph_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A graph read per branch would cost more than it saves.

        Counted at the one place every git process starts, with a control: the counter must
        see the read that DOES happen, or "exactly one" would hold for a counter that sees
        nothing.
        """
        repo = tmp_path / "shared"
        _absorbed_a_sibling(repo)
        for i in range(5):
            _git(repo, "checkout", "-q", "-b", f"extra{i}", "main")
            _commit(repo, f"extra{i}")
        _git(repo, "checkout", "-q", "main")

        reads: list[tuple[str, ...]] = []
        real = spawn_git

        async def _counting(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            if "--parents" in args:
                reads.append(args)
            return await real(*args, **kwargs)

        patch_everywhere(monkeypatch, "spawn_git", _counting)
        await _parents(repo)

        assert len(reads) == 1, f"read the commit graph {len(reads)} times"

    async def test_a_ref_that_moved_after_the_build_costs_time_not_an_answer(
        self, tmp_path: Path,
    ) -> None:
        """An index built before a branch moved does not know its new tip.

        Every question involving that tip must go to git instead of being answered from
        the shape the repository had before — so a stale index and a fresh one give the
        same parents.
        """
        repo = tmp_path / "moved"
        _absorbed_a_sibling(repo)
        stale = await build_reachability_index(repo, (await list_branches(repo)).refs)

        _git(repo, "checkout", "-q", "sib")
        _commit(repo, "sib-new")
        _git(repo, "checkout", "-q", "main")
        moved = (await list_branches(repo)).refs
        fresh = await build_reachability_index(repo, moved)
        # The control: the move really took a tip out of what the stale index knows.
        assert not all(stale.knows(r.tip_sha) for r in moved)

        for ref in moved:
            with_stale = await infer_parent(
                repo, branch=ref, candidates=moved, default_branch="main", index=stale,
            )
            with_fresh = await infer_parent(
                repo, branch=ref, candidates=moved, default_branch="main", index=fresh,
            )
            assert with_stale == with_fresh, ref.name


@pytest.mark.asyncio
class TestItStopsAskingEarly:
    async def test_an_absorbing_branch_does_not_scan_everything(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The shape the floor could not help with, which is what made the real
        sweep quadratic. It must now settle after a handful of measurements."""
        repo = tmp_path / "absorb"
        _absorbed_a_sibling(repo)
        for i in range(12):
            _git(repo, "checkout", "-q", "-b", f"noise{i}", "main")
            _commit(repo, f"noise{i}")
        _git(repo, "checkout", "-q", "main")

        refs = (await list_branches(repo)).refs
        absorber = next(r for r in refs if r.name == "absorber")

        probes: list[str] = []
        real = run_git

        async def _counting(repo_dir: Path, *args: str) -> tuple[int, str, str]:
            if args and args[0] == "merge-base":
                probes.append(args[-1])
            return await real(repo_dir, *args)

        patch_everywhere(monkeypatch, "run_git", _counting)
        index = await build_reachability_index(repo, refs)
        await infer_parent(
            repo, branch=absorber, candidates=refs, default_branch="main", index=index,
        )

        assert len(probes) <= 4, (
            f"measured {len(probes)} of {len(refs)} candidates"
        )


@pytest.mark.asyncio
class TestDegenerateInputs:
    async def test_a_branch_outside_the_index_gets_no_bounds(
        self, tmp_path: Path,
    ) -> None:
        """Nothing to bound against is not the same as "bound of zero", which
        would refuse every candidate and leave the branch parentless."""
        repo = tmp_path / "outside"
        _flat(repo)
        refs = (await list_branches(repo)).refs
        index = await build_reachability_index(repo, refs)
        assert index.available, index.unavailable_reason

        assert _lower_bounds(
            index, "0" * 40, refs,
        ) is None

    async def test_an_unreadable_repository_yields_no_index(
        self, tmp_path: Path,
    ) -> None:
        index = await build_reachability_index(
            tmp_path / "nope", [BranchRef("main", "deadbeef")],
        )
        assert not index.available
        assert "rev-list" in index.unavailable_reason
