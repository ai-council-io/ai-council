"""The pairwise scan may be short-circuited only when the answer is provable.

``infer_parent`` compares the branch against every candidate — three git
processes per pair. On the 743-branch repository that is 1.64 million processes
and 4.5 hours, and Temporal cancels the sweep long before it finishes, leaving
the project with no branch graph at all.

The short-circuit rests on one fact rather than a heuristic:

    d_floor = |commits in B reachable from NO candidate|
            = git rev-list --count B --not <every candidate tip>

Every individual distance is ``|B \\ C| >= d_floor``, because ``B \\ C`` contains
``B \\ (union of all candidates)``. So ``d_floor`` is a LOWER BOUND on the whole
scan. If the default branch reaches it, the default is the answer outright: no
candidate can score lower, the rank tuple prefers the default on a tie, and the
D2 guard exempts the default by construction — it can never be the skipped one.

For anything else the candidates are walked in NAME order (the rank's final
tie-break) and the first non-skipped candidate that reaches the floor wins, for
the same reason. When nothing reaches it — every floor-achiever was skipped by
the guard — the walk completes exactly as before.

These tests pin that the short-circuit AGREES with the full scan, by forcing the
full scan and comparing. The 743-branch oracle
(``test_infer_parent_characterisation``) proves the same thing on real data; this
runs in CI without a 165 MB mirror.

The floor is no longer the main saving. It ends the walk for the ordinary branch
hanging off the default, but it collapses to zero wherever another branch reaches
all of this one's commits — a descendant, or a sibling this branch merged in —
and those were what kept the real sweep quadratic. The per-candidate bound in
``test_infer_parent_bounds.py`` is what closed that; the floor stays because it
is strictly cheaper when it does fire, and both are held to the same standard of
changing no answer.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import ReachabilityIndex, _distance_floor, build_reachability_index
from ai_council_shared.git_branches.refs import list_branches
from ai_council_shared.git_branches.runner import run_git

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


#: Shapes chosen so the short-circuit fires on some and cannot on others.
SHAPES: dict[str, tuple[tuple[str, str, int], ...]] = {
    # Everything off the default: the floor is reached by the default, the
    # short-circuit fires for every branch. 96% of the real repository.
    "flat": (("a", "main", 2), ("b", "main", 3), ("c", "main", 1)),
    # A stack: the nearest fork is NOT the default, so the default cannot reach
    # the floor and the walk has to continue.
    "stack": (("a", "main", 2), ("b", "a", 2), ("c", "b", 2)),
    # A merge makes the union strictly smaller than any single candidate's
    # difference — the case where a naive "union distance IS the minimum"
    # shortcut would be wrong, and the floor is only a bound.
    "merged": (("x", "main", 2), ("y", "main", 2)),
    # Same-tip and sibling shapes, where the guard and the tie-break interact.
    "twins": (("a", "main", 2), ("twin", "a", 0), ("other", "main", 1)),
    "deep": (("l1", "main", 1), ("l2", "l1", 1), ("l3", "l2", 1)),
}


def _build(repo: Path, name: str) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "root")
    for branch, cut_from, commits in SHAPES[name]:
        _git(repo, "checkout", "-q", "-b", branch, cut_from)
        for i in range(commits):
            _commit(repo, f"{branch}{i}")
    if name == "merged":
        # z absorbs both x and y, so its history reaches commits that x alone
        # and y alone do not — the incomparable-commits case.
        _git(repo, "checkout", "-q", "-b", "z", "x")
        _git(repo, "merge", "-q", "--no-ff", "-m", "merge y", "y")
    _git(repo, "checkout", "-q", "main")


async def _index(repo: Path) -> ReachabilityIndex:
    """The sweep's own shape: one index over every branch the repository lists."""
    return await build_reachability_index(repo, (await list_branches(repo)).refs)


async def _all_parents(repo: Path) -> dict[str, str]:
    refs = (await list_branches(repo)).refs
    index = await build_reachability_index(repo, refs)
    out: dict[str, str] = {}
    for ref in refs:
        parent, _ = await infer_parent(
            repo, branch=ref, candidates=refs, default_branch="main", index=index,
        )
        out[ref.name] = parent
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(SHAPES))
class TestTheShortcutAgreesWithTheFullScan:
    async def test_same_answer_for_every_branch(
        self, shape: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The differential: run both paths over one repository, compare.

        The full scan is forced by making the floor unavailable — the same
        fallback a repository takes when git cannot answer.
        """
        repo = tmp_path / shape
        _build(repo, shape)

        fast = await _all_parents(repo)

        async def _no_floor(*_args: object, **_kwargs: object) -> int | None:
            return None

        patch_everywhere(monkeypatch, "_distance_floor", _no_floor)
        slow = await _all_parents(repo)

        assert fast == slow


#: Shapes where a branch has a DESCENDANT. The descendant contains the branch
#: whole, so it reaches every one of its commits and drags the union — and with
#: it the floor — to zero, while the walk refuses it as downstream. The bound
#: then permits nothing and the branch probes every candidate.
#:
#: This is what 96% of a real repository's cost turned out to be: 44 170 pairs
#: over 746 branches (2026-08-04, big-crm).
DESCENDANT_SHAPES: dict[str, tuple[tuple[str, str, int], ...]] = {
    "has_child": (("base", "main", 2), ("child", "base", 3)),
    "has_grandchild": (
        ("base", "main", 2), ("mid", "base", 1), ("leaf", "mid", 2),
    ),
    "two_children": (
        ("base", "main", 2), ("c1", "base", 1), ("c2", "base", 2),
    ),
    # Descendants that the walk reaches BEFORE the real parent: their bound is 0 (they hold
    # every commit of `old`), so no bound refuses them, and the rank order puts `d*` ahead of
    # `zbase`. Every one of them used to be measured only to be refused (defect 1ca04eee).
    "descendants_before_the_parent": (
        ("zbase", "main", 2), ("old", "zbase", 1),
        *((f"d{i:02d}", "old", 1) for i in range(6)),
    ),
}


def _build_shape(repo: Path, shape: tuple[tuple[str, str, int], ...]) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "root")
    for branch, cut_from, commits in shape:
        _git(repo, "checkout", "-q", "-b", branch, cut_from)
        for i in range(commits):
            _commit(repo, f"{branch}{i}")
    _git(repo, "checkout", "-q", "main")


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", sorted(DESCENDANT_SHAPES))
class TestTheNarrowedFloorAgreesWithTheWideOne:
    """Narrowing the bound must move no answer, only the number of probes.

    The refused candidates never reach the rank, so leaving them out of the
    bound cannot change which candidate wins — that is the argument, and these
    run it against the implementation rather than trusting it.
    """

    async def test_same_answer_as_the_unnarrowed_floor(
        self, shape: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / shape
        _build_shape(repo, DESCENDANT_SHAPES[shape])

        narrowed = await _all_parents(repo)

        # Put every candidate back into the bound, as it was before.
        def _keep_all(*_args: object, **_kwargs: object) -> bool:
            return False

        patch_everywhere(monkeypatch, "_is_refused_as_downstream", _keep_all)
        wide = await _all_parents(repo)

        assert narrowed == wide

    async def test_same_answer_as_no_floor_at_all(
        self, shape: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """And the full scan, which is the ground truth both bounds approximate."""
        repo = tmp_path / shape
        _build_shape(repo, DESCENDANT_SHAPES[shape])

        narrowed = await _all_parents(repo)

        async def _no_floor(*_args: object, **_kwargs: object) -> int | None:
            return None

        patch_everywhere(monkeypatch, "_distance_floor", _no_floor)
        full = await _all_parents(repo)

        assert narrowed == full


@pytest.mark.asyncio
class TestABranchWithADescendantStopsEarly:
    async def test_it_does_not_probe_every_candidate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The defect this narrowing exists for, stated as a cost.

        ``base`` has a child, so the child reaches all of base's commits. With
        the wide bound the floor is 0, nothing can reach it, and base walks the
        whole candidate list.
        """
        repo = tmp_path / "wide"
        _build_shape(repo, DESCENDANT_SHAPES["two_children"])
        # Enough unrelated branches that a full scan is unmistakable.
        for i in range(8):
            _git(repo, "checkout", "-q", "-b", f"noise{i}", "main")
            _commit(repo, f"noise{i}")
        _git(repo, "checkout", "-q", "main")

        refs = (await list_branches(repo)).refs
        base = next(r for r in refs if r.name == "base")

        probes: list[str] = []
        real_git = run_git

        async def _counting(repo_dir: Path, *args: str) -> tuple[int, str, str]:
            # One pair probe = one merge-base. The rev-list calls are not a
            # reliable marker: the floor and the per-side counts are
            # rev-list too, and only some of them are per-candidate.
            if args and args[0] == "merge-base":
                probes.append(args[-1])
            return await real_git(repo_dir, *args)

        patch_everywhere(monkeypatch, "run_git", _counting)
        parent, _ = await infer_parent(
            repo, branch=base, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent == "main"
        assert len(probes) < len(refs) // 2, (
            f"probed {len(probes)} of {len(refs)} candidates — the bound is "
            "still being flattened by the descendants"
        )


@pytest.mark.asyncio
class TestACandidateTheWalkWouldRefuseIsNeverMeasured:
    async def test_no_descendant_is_probed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A descendant contains the branch whole and moved on, so the walk refuses it as
        downstream — after three git processes. The reachability index already says which
        candidates those are, so measuring them buys nothing.

        Measured on huge-crm (2026-12-09): one repair re-inference probed 1 369 of 2 640 candidates
        this way, 4 121 git processes and 43 s for a single answer; a cold repair of the whole
        repository took 2 920 s against a pass budget of 1 800 s."""
        repo = tmp_path / "descendants"
        shape = (
            ("zbase", "main", 2), ("old", "zbase", 1),
            *((f"d{i:02d}", "old", 1) for i in range(12)),
        )
        _build_shape(repo, shape)
        refs = (await list_branches(repo)).refs
        old = next(r for r in refs if r.name == "old")
        descendants = {r.tip_sha for r in refs if r.name.startswith("d")}
        assert len(descendants) == 12

        probes: list[str] = []
        real_git = run_git

        async def _counting(repo_dir: Path, *args: str) -> tuple[int, str, str]:
            if args and args[0] == "merge-base":
                probes.append(args[-1])
            return await real_git(repo_dir, *args)

        patch_everywhere(monkeypatch, "run_git", _counting)
        parent, _ = await infer_parent(
            repo, branch=old, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent == "zbase"
        probed_descendants = [tip for tip in probes if tip in descendants]
        assert probed_descendants == [], (
            f"measured {len(probed_descendants)} descendants the walk refuses anyway "
            f"({len(probes)} probes in all)"
        )

    async def test_without_an_index_the_same_candidates_are_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No index: git names the tips that contain the branch, and the walk skips the same
        candidates — the per-pair road is slower, never a different set of questions."""
        repo = tmp_path / "descendants-no-index"
        _build_shape(repo, (
            ("zbase", "main", 2), ("old", "zbase", 1),
            *((f"d{i:02d}", "old", 1) for i in range(4)),
        ))
        refs = (await list_branches(repo)).refs
        old = next(r for r in refs if r.name == "old")
        descendants = {r.tip_sha for r in refs if r.name.startswith("d")}

        probes: list[str] = []
        real_git = run_git

        async def _counting(repo_dir: Path, *args: str) -> tuple[int, str, str]:
            if args and args[0] == "merge-base":
                probes.append(args[-1])
            return await real_git(repo_dir, *args)

        patch_everywhere(monkeypatch, "run_git", _counting)
        parent, _ = await infer_parent(
            repo, branch=old, candidates=refs, default_branch="main",
            index=ReachabilityIndex.unavailable("forced per-pair road"),
        )

        assert parent == "zbase"
        assert [tip for tip in probes if tip in descendants] == []


@pytest.mark.asyncio
class TestTheFloorIsARealLowerBound:
    async def test_it_never_exceeds_any_single_distance(
        self, tmp_path: Path,
    ) -> None:
        """If the floor could exceed one candidate's distance, the short-circuit
        would return a candidate that is not the minimum. The `merged` shape is
        the adversarial one: commits incomparable to each other make the union
        strictly smaller than every individual difference."""
        repo = tmp_path / "merged"
        _build(repo, "merged")
        refs = (await list_branches(repo)).refs
        by_name = {r.name: r for r in refs}
        target = by_name["z"]
        others = [r for r in refs if r.name != "z"]

        # Both forms of the floor — asked of git, and counted from the index — on the input
        # where the union is strictly smaller than every single distance.
        for index in (
            ReachabilityIndex.unavailable("the git floor"),
            await build_reachability_index(repo, refs),
        ):
            floor = await _distance_floor(
                repo, target.tip_sha, [r.tip_sha for r in others], index=index,
            )

            assert floor is not None
            for other in others:
                distance = int(_git(
                    repo, "rev-list", "--count", f"{other.tip_sha}..{target.tip_sha}",
                ))
                assert floor <= distance, f"floor {floor} > distance to {other.name}"

    async def test_a_repository_git_cannot_answer_for_falls_back(
        self, tmp_path: Path,
    ) -> None:
        """No floor means no short-circuit, never a wrong short-circuit."""
        assert await _distance_floor(
            tmp_path / "nope", "deadbeef", ["cafe"],
            index=ReachabilityIndex.unavailable("no repository"),
        ) is None


@pytest.mark.asyncio
class TestItActuallySavesTheWork:
    async def test_a_flat_repository_stops_after_the_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The point of the exercise. On the shape that is 96% of the real
        repository, a branch must not probe every sibling to conclude what the
        floor already proved."""
        repo = tmp_path / "flat"
        _build(repo, "flat")
        refs = (await list_branches(repo)).refs
        probes: list[str] = []

        real_git = run_git

        async def _counting(repo_dir: Path, *args: str) -> tuple[int, str, str]:
            # One pair probe = one merge-base. The rev-list calls are not a
            # reliable marker: the floor and the per-side counts are
            # rev-list too, and only some of them are per-candidate.
            if args and args[0] == "merge-base":
                probes.append(args[-1])
            return await real_git(repo_dir, *args)

        patch_everywhere(monkeypatch, "run_git", _counting)
        branch = next(r for r in refs if r.name == "b")
        parent, _ = await infer_parent(
            repo, branch=branch, candidates=refs, default_branch="main",
            index=await _index(repo),
        )

        assert parent == "main"
        assert len(probes) == 1, f"probed {len(probes)} candidates, expected 1"
