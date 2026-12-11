"""The incremental sweep must reach the SAME parents as a full one, on real repositories.

## What this file is for, and why the planner's own tests are not enough

``test_the_inference_reuses_what_did_not_move.py`` proves the planner decides the right THING to
ask. It cannot prove that asking less produces the same answer — that is a statement about git,
and the narrowing is exactly where an incremental pass goes quietly wrong: it re-ranks only the
candidates that moved, against a distance recorded by an earlier pass.

So every topology below is driven TWICE — once by the full walk, once by the incremental path
seeded with what a previous pass recorded — and the two parent maps must be equal. A sequence
where they differ is a cache that decides parents wrongly, which costs a branch the default
branch's knowledge and gives it a sibling's.

## The second thing measured here

That reuse actually SAVES git processes. A cache that produces the right answers by re-deriving
them is not a cache; it would pass every assertion above and fix nothing. ``spawn_git`` is
counted, and a second pass over an unchanged repository must cost a small CONSTANT number of
processes at ten branches and at forty — not a number that grows with the repository.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from ai_council_shared.branch_inference import (
    INFERENCE_RECIPE,
    InferenceConditions,
    InferencePlan,
    RecordedInference,
    plan_inference,
)
from ai_council_shared.git_branches.parents import ParentGuess, PlannedPass, rank_parent
from ai_council_shared.git_branches.reachability import build_reachability_index
from ai_council_shared.git_branches.refs import list_branches
from ai_council_shared.git_branches.runner import spawn_git

from tests.git_branches_modules import patch_everywhere

if TYPE_CHECKING:
    from ai_council_shared.git_branches.reachability import ReachabilityIndex
    from ai_council_shared.git_branches.refs import BranchRef

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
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


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo, "root")
    return repo


def _cut(repo: Path, name: str, parent: str, commits: int) -> None:
    _git(repo, "checkout", "-q", parent)
    _git(repo, "checkout", "-q", "-b", name)
    for i in range(commits):
        _commit(repo, f"{name}-{i}")
    _git(repo, "checkout", "-q", "main")


async def _full(repo: Path, refs: list[BranchRef]) -> dict[str, str]:
    """Every parent, the way a first pass derives them."""
    index = await build_reachability_index(repo, refs)
    out: dict[str, str] = {}
    for ref in refs:
        guess = await rank_parent(
            repo, branch=ref, candidates=refs, default_branch="main", index=index,
        )
        out[ref.name] = guess.parent
    return out


async def _full_records(repo: Path, refs: list[BranchRef]) -> dict[str, RecordedInference]:
    index = await build_reachability_index(repo, refs)
    out: dict[str, RecordedInference] = {}
    for ref in refs:
        guess = await rank_parent(
            repo, branch=ref, candidates=refs, default_branch="main", index=index,
        )
        # Stamped as the sweep stamps a first pass: every answer ranked in pass 1, every tip
        # known since pass 1, and the default branch — never planned — carrying no answer.
        out[ref.name] = RecordedInference(
            name=ref.name, branch_tip=ref.tip_sha, parent=guess.parent, hops=guess.hops,
            answered_at=0 if ref.name == "main" else 1, tip_since=1,
        )
    return out


async def _answer(
    repo: Path,
    ref: BranchRef,
    *,
    plan: InferencePlan,
    recorded: dict[str, RecordedInference],
    refs: list[BranchRef],
    index: ReachabilityIndex,
) -> ParentGuess:
    """One branch's answer under ``plan`` — through the sweep's own ``PlannedPass``."""
    return await PlannedPass(
        repo_dir=repo, plan=plan, recorded=recorded, refs=refs,
        default_branch="main", index=index,
    ).answer(ref)


def _planned(plan: InferencePlan, name: str) -> bool:
    return name in plan.reuse or name in plan.narrowed or name in plan.full


async def _incremental(
    repo: Path,
    refs: list[BranchRef],
    recorded: dict[str, RecordedInference],
    previous: InferenceConditions,
) -> tuple[dict[str, str], dict[str, RecordedInference], set[str]]:
    """Every parent, the way a LATER pass derives them, the records it would leave, and the
    branches it had to walk in full.

    The per-branch step is the sweep's own (``PlannedPass.answer``); the loop around it is not called,
    because the sweep needs a graph, a stub and a clone layout, none of which this question is
    about.
    """
    plan = plan_inference(
        refs=refs, recorded=recorded, previous=previous,
        default_branch="main", shallow=False,
    )
    index = await build_reachability_index(repo, refs)
    parents: dict[str, str] = {}
    fresh: dict[str, RecordedInference] = {}
    walked: set[str] = set()
    for ref in refs:
        guess = await _answer(
            repo, ref, plan=plan, recorded=recorded, refs=refs, index=index,
        )
        parents[ref.name] = guess.parent
        if guess.walked_in_full:
            walked.add(ref.name)
        fresh[ref.name] = RecordedInference(
            name=ref.name, branch_tip=ref.tip_sha, parent=guess.parent, hops=guess.hops,
            answered_at=plan.epoch if _planned(plan, ref.name) else 0,
            tip_since=plan.tip_since.get(ref.name, plan.epoch),
        )
    return parents, fresh, walked


async def _stopped_pass(
    repo: Path,
    refs: list[BranchRef],
    recorded: dict[str, RecordedInference],
    previous: InferenceConditions | None,
    *,
    reach: set[str],
) -> dict[str, RecordedInference]:
    """The records a pass leaves when its budget runs out after answering ``reach`` only.

    As the sweep writes them: the snapshot of every tip no record carries goes first, then an
    answer for each branch the pass got to. A first pass (``previous`` None) starts from nothing,
    as graph-service drops records nothing vouches for.
    """
    plan = plan_inference(
        refs=refs, recorded=recorded, previous=previous,
        default_branch="main", shallow=False,
    )
    index = await build_reachability_index(repo, refs)
    by_name = {ref.name: ref for ref in refs}
    records = dict(recorded) if previous is not None else {}
    for name in plan.snapshot:
        records[name] = RecordedInference(
            name=name, branch_tip=by_name[name].tip_sha, parent="", hops=0,
            answered_at=0, tip_since=plan.epoch,
        )
    for ref in refs:
        if ref.name not in reach or not _planned(plan, ref.name):
            continue
        guess = await _answer(
            repo, ref, plan=plan, recorded=recorded, refs=refs, index=index,
        )
        records[ref.name] = RecordedInference(
            name=ref.name, branch_tip=ref.tip_sha, parent=guess.parent, hops=guess.hops,
            answered_at=plan.epoch, tip_since=plan.tip_since[ref.name],
        )
    return records


def _conditions(*, landed: bool = True) -> InferenceConditions:
    return InferenceConditions(
        default_branch="main", shallow=False, recipe=INFERENCE_RECIPE, landed=landed,
    )


#: Each step is "what happened to the repository between two passes". Named after the shape it
#: creates, because the shape is what decides whether narrowing is safe.
_SEQUENCES: dict[str, list[tuple[str, str, int]]] = {
    # A branch appears beside existing ones — it must become a candidate for THEM too.
    "a_branch_appears": [("a", "main", 2), ("b", "main", 3), ("late", "a", 1)],
    # A stack grows a level: the new leaf's parent is the level below, not the default.
    "a_stack_grows": [("l1", "main", 1), ("l2", "l1", 1), ("l3", "l2", 1)],
    # Siblings — the shape that produces cycles, and the one where a narrowed walk could pick a
    # different member than the full walk.
    "siblings_diverge": [("base", "main", 3), ("x", "base", 2), ("y", "base", 1)],
    # Two branches on ONE commit: every distance ties, so the answer rests entirely on the
    # tie-break — which the incremental path reproduces through `better_guess` rather than
    # through the walk's ordering.
    "twins": [("a", "main", 2), ("twin", "a", 0), ("other", "main", 1)],
}


@pytest.mark.parametrize("sequence", sorted(_SEQUENCES))
async def test_the_incremental_pass_reaches_the_same_parents(
    tmp_path: Path, sequence: str,
) -> None:
    """Build the repository one branch at a time. After EVERY step, the incremental pass seeded
    with the previous step's records must agree with a full pass on the same refs."""
    repo = _repo(tmp_path)
    recorded: dict[str, RecordedInference] = {}
    previous: InferenceConditions | None = None

    for name, parent, commits in _SEQUENCES[sequence]:
        _cut(repo, name, parent, commits)
        refs = (await list_branches(repo)).refs

        expected = await _full(repo, refs)
        if previous is None:
            recorded = await _full_records(repo, refs)
            previous = _conditions()
            continue

        got, fresh, _ = await _incremental(repo, refs, recorded, previous)
        assert got == expected, (
            f"after adding {name}, the incremental pass disagreed with a full one: "
            f"{got} != {expected}"
        )
        recorded, previous = fresh, _conditions()


@pytest.mark.parametrize("sequence", sorted(_SEQUENCES))
async def test_a_moved_tip_is_re_ranked_by_everyone(tmp_path: Path, sequence: str) -> None:
    """The other direction: nothing is ADDED, an existing branch moves. Every other branch has
    to re-rank against it, or a branch that moved closer never wins and the map stays frozen at
    an answer the repository has left behind."""
    repo = _repo(tmp_path)
    for name, parent, commits in _SEQUENCES[sequence]:
        _cut(repo, name, parent, commits)
    refs = (await list_branches(repo)).refs
    recorded = await _full_records(repo, refs)
    previous = _conditions()

    mover = _SEQUENCES[sequence][0][0]
    _git(repo, "checkout", "-q", mover)
    _commit(repo, f"{mover}-more")
    _git(repo, "checkout", "-q", "main")
    refs = (await list_branches(repo)).refs

    got, _, _ = await _incremental(repo, refs, recorded, previous)
    assert got == await _full(repo, refs)


class TestTheDefaultBranchMoves:
    """The recorded winner of most branches is the default branch, and it is the branch that moves
    most. Sending every child of a moved winner to the full walk made each commit to it the price
    of a cold pass (huge-crm: 20–30 minutes after each commit to ``develop``, 13–16 s otherwise —
    defect 1ca04eee). The moved winner is re-ranked instead, and decides only when it ranks no
    worse than before."""

    @pytest.mark.parametrize("sequence", sorted(_SEQUENCES))
    async def test_a_commit_to_it_is_answered_without_a_single_full_walk(
        self, tmp_path: Path, sequence: str,
    ) -> None:
        repo = _repo(tmp_path)
        for name, parent, commits in _SEQUENCES[sequence]:
            _cut(repo, name, parent, commits)
        recorded = await _full_records(repo, (await list_branches(repo)).refs)

        _commit(repo, "main-more")
        refs = (await list_branches(repo)).refs

        got, _, walked = await _incremental(repo, refs, recorded, _conditions())
        assert got == await _full(repo, refs)
        assert walked == set(), (
            f"a commit to the default branch moves no merge-base of a branch that does not hold "
            f"it, yet {sorted(walked)} were walked in full"
        )

    @pytest.mark.parametrize("sequence", sorted(_SEQUENCES))
    async def test_a_merge_into_it_reaches_the_same_parents(
        self, tmp_path: Path, sequence: str,
    ) -> None:
        """The default branch absorbs a branch: that branch's distance to it drops to 0, and
        every branch cut from the absorbed one now shares more history with the default."""
        repo = _repo(tmp_path)
        for name, parent, commits in _SEQUENCES[sequence]:
            _cut(repo, name, parent, commits)
        recorded = await _full_records(repo, (await list_branches(repo)).refs)

        _git(repo, "merge", "-q", "--no-ff", "-m", "absorb", _SEQUENCES[sequence][0][0])
        refs = (await list_branches(repo)).refs

        got, _, _ = await _incremental(repo, refs, recorded, _conditions())
        assert got == await _full(repo, refs)

    async def test_a_winner_that_ranks_worse_after_its_move_is_walked_in_full(
        self, tmp_path: Path,
    ) -> None:
        """The control, on ``twins``: ``a`` commits once and becomes DOWNSTREAM of ``twin``, so
        its re-rank answers nothing and the recorded answer may not stand. Without this the test
        above would be satisfied by a pass that never walks in full and keeps ``a``."""
        repo = _repo(tmp_path)
        for name, parent, commits in _SEQUENCES["twins"]:
            _cut(repo, name, parent, commits)
        refs = (await list_branches(repo)).refs
        before = await _full(repo, refs)
        recorded = await _full_records(repo, refs)

        _git(repo, "checkout", "-q", "a")
        _commit(repo, "a-more")
        _git(repo, "checkout", "-q", "main")
        refs = (await list_branches(repo)).refs
        after = await _full(repo, refs)
        assert before["twin"] == "a" and after["twin"] == "main", (
            f"control: the move must change twin's true parent from a to main, or this test "
            f"cannot fail (before {before['twin']}, after {after['twin']})"
        )

        got, _, walked = await _incremental(repo, refs, recorded, _conditions())

        assert got == after
        assert "twin" in walked

    async def test_a_winner_rewound_by_a_force_push_loses_to_a_branch_that_stood_still(
        self, tmp_path: Path,
    ) -> None:
        """The other way a moved winner ranks worse, and the one where it still RANKS: ``b`` was
        cut from ``a`` (distance 1); ``a`` is force-pushed back onto ``main``, three commits
        from ``b`` now, while ``c`` — sitting on ``a``'s old first commit, never moved — is two.
        Keeping the moved winner because it still answers would say ``a``."""
        repo = _repo(tmp_path)
        _cut(repo, "a", "main", 2)
        _git(repo, "branch", "c", "a~1")
        _cut(repo, "b", "a", 1)
        refs = (await list_branches(repo)).refs
        recorded = await _full_records(repo, refs)
        assert recorded["b"].parent == "a"

        _git(repo, "branch", "-f", "a", "main")
        refs = (await list_branches(repo)).refs
        after = await _full(repo, refs)
        assert after["b"] == "c", f"control: c must now win b, got {after['b']}"

        got, _, walked = await _incremental(repo, refs, recorded, _conditions())

        assert got == after
        assert "b" in walked


class TestAPassThatRanOutOfBudget:
    """The records of a pass that stopped half-way, read by the pass after it, on real git.

    What makes a repository too large for one pass converge in several — and the one way reading
    those records naively produces a WRONG parent rather than a slow pass.
    """

    @pytest.mark.parametrize("sequence", sorted(_SEQUENCES))
    async def test_the_next_pass_finishes_the_job_without_redoing_it(
        self, tmp_path: Path, sequence: str,
    ) -> None:
        repo = _repo(tmp_path)
        for name, parent, commits in _SEQUENCES[sequence]:
            _cut(repo, name, parent, commits)
        refs = (await list_branches(repo)).refs
        inferable = [ref.name for ref in refs if ref.name != "main"]
        answered = set(inferable[: max(1, len(inferable) // 2)])

        records = await _stopped_pass(repo, refs, {}, None, reach=answered)
        unlanded = _conditions(landed=False)
        plan = plan_inference(
            refs=refs, recorded=records, previous=unlanded, default_branch="main", shallow=False,
        )
        assert answered <= set(plan.reuse), (
            f"the stopped pass answered {sorted(answered)}, and the next one plans to ask about "
            f"{sorted(answered - set(plan.reuse))} again"
        )

        got, _, _ = await _incremental(repo, refs, records, unlanded)
        assert got == await _full(repo, refs)

    async def test_a_winner_moved_by_a_stopped_pass_is_ranked_against_again(
        self, tmp_path: Path,
    ) -> None:
        """``twin`` sits on ``a``'s commit and ranks ``a`` its parent. ``a`` commits once, which
        makes it DOWNSTREAM of ``twin`` — the full walk now answers ``main``. The pass that saw
        the move re-inferred ``a``, wrote its new tip and ran out before ``twin``. The next pass
        must not read "``a`` did not move" off records that already carry the new tip."""
        repo = _repo(tmp_path)
        for name, parent, commits in _SEQUENCES["twins"]:
            _cut(repo, name, parent, commits)
        refs = (await list_branches(repo)).refs
        before = await _full(repo, refs)
        recorded = await _full_records(repo, refs)

        _git(repo, "checkout", "-q", "a")
        _commit(repo, "a-more")
        _git(repo, "checkout", "-q", "main")
        refs = (await list_branches(repo)).refs
        after = await _full(repo, refs)
        assert before["twin"] != after["twin"], (
            "control: the move must change twin's true parent, or this test cannot fail"
        )

        records = await _stopped_pass(repo, refs, recorded, _conditions(), reach={"a"})
        got, _, _ = await _incremental(repo, refs, records, _conditions(landed=False))

        assert got == after


class TestTheCacheActuallySavesWork:
    """A cache that re-derives the right answers is not a cache. It would satisfy every
    assertion above and fix nothing — which is the whole reason the sweep was rewritten."""

    @staticmethod
    async def _spawns(
        monkeypatch: pytest.MonkeyPatch, work: object,
    ) -> int:
        calls = 0
        real = spawn_git  # counting the real spawn is the point

        async def _counting(*a: object, **k: object) -> object:
            nonlocal calls
            calls += 1
            return await real(*a, **k)  # type: ignore[arg-type]

        patch_everywhere(monkeypatch, "spawn_git", _counting)
        await work()  # type: ignore[operator]
        patch_everywhere(monkeypatch, "spawn_git", real)
        return calls

    @pytest.mark.parametrize("width", [10, 40])
    async def test_a_second_pass_over_an_unchanged_repository_costs_the_same_few(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int,
    ) -> None:
        """At ten branches and at forty. The number must not grow with the repository: that is
        the difference between "the cache works" and "the cache exists"."""
        repo = _repo(tmp_path)
        for i in range(width):
            _cut(repo, f"f{i:03d}", "main", 1)
        refs = (await list_branches(repo)).refs
        recorded = await _full_records(repo, refs)
        previous = _conditions()

        async def _second_pass() -> None:
            refs_now = (await list_branches(repo)).refs
            await _incremental(repo, refs_now, recorded, previous)

        spawned = await self._spawns(monkeypatch, _second_pass)

        assert spawned <= 6, (
            f"a second pass over an unchanged {width}-branch repository spawned {spawned} git "
            f"processes; reuse is supposed to cost the listing and the index, and nothing per "
            f"branch"
        )

    async def test_a_first_pass_costs_much_more(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control. Without it, an inference that spawned nothing at all — a broken walk —
        would satisfy the bound above and read as a working cache."""
        repo = _repo(tmp_path)
        for i in range(10):
            _cut(repo, f"f{i:03d}", "main", 1)
        refs = (await list_branches(repo)).refs

        async def _first_pass() -> None:
            await _full_records(repo, refs)

        spawned = await self._spawns(monkeypatch, _first_pass)

        assert spawned > 6, (
            f"a FULL pass over ten branches spawned only {spawned} git processes — the counter "
            f"is not seeing the inference, so the bound above proves nothing"
        )
