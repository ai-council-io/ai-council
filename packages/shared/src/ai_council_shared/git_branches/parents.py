"""Which branch a branch was probably cut from.

**Git does not record which branch a branch was cut from.** There is no field to
look up: the origin of a branch is an inference from where its history joins
another's, and it is genuinely ambiguous — if ``stable`` and ``main`` point at
the same commit, a branch cut from either looks identical. Worse, a *child* of
the branch is indistinguishable from its *parent* by merge-base alone when the
branch has not moved since the child forked.

So :func:`infer_parent` returns the inference **and says that it is one**. A
workspace task knows its base branch exactly and should overwrite the guess; for
anything observed from the outside, an honest flag is worth more than an
appearance of precision (ADR-061 §7).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from ai_council_shared.branch_inference import (
    InferencePlan,
    RecordedInference,
    answer_after_the_winner_moved,
    better_guess,
)
from ai_council_shared.branch_vocabulary import SHALLOW_HISTORY_REASON
from ai_council_shared.git_branches.ancestry import ANCESTOR, commit_ancestry
from ai_council_shared.git_branches.reachability import (
    ReachabilityIndex,
    _distance_floor,
    _downstream_from_index,
    _downstream_tips,
    _is_refused_as_downstream,
    _lower_bounds,
)
from ai_council_shared.git_branches.refs import BranchRef
from ai_council_shared.git_branches.runner import run_git


@dataclass(frozen=True)
class ParentGuess:
    """One inference's answer, with the DISTANCE that won it.

    ``hops`` is what makes an incremental pass possible: to compare a candidate that moved
    against an answer recorded earlier, the earlier answer's rank has to be in hand. Reporting
    only the name would force the comparison onto distances the caller does not have, or onto a
    re-derivation of the very walk the cache exists to avoid.

    ``parent`` empty means the walk found nothing to point at, and ``hops`` is then meaningless
    rather than zero — ``ai_council_shared.branch_inference.better_guess`` is where that
    distinction is enforced.
    """

    parent: str
    inferred: bool
    hops: int = 0
    #: The answer came from ranking every candidate. Set only by :class:`PlannedPass`, where it
    #: says what the pass actually paid: a planned full walk, or a re-rank that could not decide.
    walked_in_full: bool = False
    reason: str = ""

    @property
    def incomplete(self) -> bool:
        return bool(self.reason)


#: :func:`rank_parent`'s shape, for a caller that ranks through its own binding of it.
Ranker = Callable[..., Awaitable[ParentGuess]]


@dataclass(frozen=True)
class PlannedPass:
    """Everything one repository's pass asks its parent questions with, and the one place it
    turns its plan into a parent.

    The sweep's loop and the tests that hold "incremental equals full" on real repositories both
    answer through :meth:`answer`, so what those tests prove is what runs.

    ``rank`` is the ranking every question of the pass goes to. The sweep passes the one its
    cycle repair uses too, so a pass never answers with two rankings; None means
    :func:`rank_parent`.
    """

    repo_dir: Path
    plan: InferencePlan
    recorded: Mapping[str, RecordedInference]
    refs: list[BranchRef]
    default_branch: str
    index: ReachabilityIndex
    rank: Ranker | None = None
    landed_parents: Mapping[str, str] | None = None
    landed_tips: Mapping[str, str] | None = None

    async def answer(self, branch: BranchRef) -> ParentGuess:
        """Reused, re-ranked against the movers, or walked — as the plan says. A branch the plan
        did not mention is walked, as a branch with no record is."""
        if branch.name in self.plan.reuse:
            record = self.plan.reuse[branch.name]
            return ParentGuess(record.parent, inferred=bool(record.parent), hops=record.hops)
        if branch.name in self.plan.narrowed:
            settled = await self._re_rank(branch)
            if settled is not None:
                return settled
        return await self._walk(branch)

    async def _re_rank(self, branch: BranchRef) -> ParentGuess | None:
        """The best of the movers against the recorded answer; None when only the walk can say."""
        record = self.recorded.get(branch.name) or RecordedInference(
            name=branch.name, branch_tip=branch.tip_sha, parent="", hops=0,
        )
        by_name = {ref.name: ref for ref in self.refs}
        movers = [by_name[name] for name in self.plan.narrowed[branch.name] if name in by_name]
        guess = await (self.rank or rank_parent)(
            self.repo_dir, branch=branch, candidates=movers,
            default_branch=self.default_branch, index=self.index,
        )
        if guess.incomplete:
            return None
        challenger = (guess.parent, guess.hops) if guess.parent else None
        if branch.name not in self.plan.winner_moved:
            parent, hops = better_guess(
                recorded=record, challenger=challenger, default_branch=self.default_branch,
            )
            return ParentGuess(parent, inferred=bool(parent), hops=hops)
        settled = answer_after_the_winner_moved(
            recorded=record, challenger=challenger, default_branch=self.default_branch,
        )
        return None if settled is None else ParentGuess(settled[0], True, settled[1])

    async def _walk(self, branch: BranchRef) -> ParentGuess:
        guess = await (self.rank or rank_parent)(
            self.repo_dir, branch=branch, candidates=self.refs,
            default_branch=self.default_branch, index=self.index,
        )
        # rank_parent answers the default branch, and a ref with no name or tip, without a walk.
        walked = bool(branch.name and branch.tip_sha and branch.name != self.default_branch)
        if guess.incomplete:
            retained = await self._retained_parent(branch)
            guess = replace(guess, parent=retained, inferred=bool(retained))
        return replace(guess, walked_in_full=walked)

    @cached_property
    def _current_tips(self) -> dict[str, str]:
        return {ref.name: ref.tip_sha for ref in self.refs}

    async def _retained_parent(self, branch: BranchRef) -> str:
        if self.landed_parents is not None and self.landed_tips is not None:
            parent = self.landed_parents.get(branch.name, "")
            old_tips = self.landed_tips
        else:
            record = self.recorded.get(branch.name)
            winner = self.recorded.get(record.parent) if record else None
            parent = record.parent if record and winner and 0 < winner.tip_since <= record.answered_at else ""
            old_tips = {name: answer.branch_tip for name, answer in self.recorded.items()}
        current = self._current_tips
        if parent and parent in current and parent != branch.name:
            for name in (branch.name, parent):
                verdict = await commit_ancestry(
                    self.repo_dir, old_tips.get(name, ""), current[name], shallow=True,
                )
                if verdict.verdict != ANCESTOR:
                    break
            else:
                return parent
        return ""


async def infer_parent(
    repo_dir: Path,
    *,
    branch: BranchRef,
    candidates: list[BranchRef],
    default_branch: str = "",
    index: ReachabilityIndex,
) -> tuple[str, bool]:
    """``(parent, inferred)`` — :func:`rank_parent` without the distance.

    Kept as the name every caller that does not need a rank already uses. One implementation,
    two views: a second walk would be a twin, and twins drift.
    """
    guess = await rank_parent(
        repo_dir, branch=branch, candidates=candidates,
        default_branch=default_branch, index=index,
    )
    return ("", False) if guess.incomplete else (guess.parent, guess.inferred)


async def rank_parent(
    repo_dir: Path,
    *,
    branch: BranchRef,
    candidates: list[BranchRef],
    default_branch: str = "",
    index: ReachabilityIndex,
) -> ParentGuess:
    """Guess which branch *branch* was cut from, and by how far.

    ``parent`` is empty when there is nothing to point at — the branch IS the default branch, no
    candidate shares history with it, or the repository cannot answer.

    ``inferred`` is always ``True`` when a parent is returned: this function has
    no way to *know*. The flag exists so a caller who does know (a workspace task
    carries its ``base_branch``) can overwrite the guess and mark it as fact.

    The heuristic: the parent is the candidate whose history joins this branch
    **latest** — the fewest commits between their merge-base and the branch tip.
    A branch cut from ``stable`` yesterday shares a recent base with it and a
    much older one with an unrelated feature branch.

    Ties are broken toward the default branch, then alphabetically. Ties are not
    an edge case here: two branches at the same commit produce identical bases,
    and so does a *child* of this branch that forked before it moved. A stable
    answer plus an honest flag beats a coin toss dressed as a fact.

    **Most candidates are never measured, and that is exact rather than
    approximate.** Measuring one costs three git processes, and a real project
    has hundreds of candidates per branch: on ``big-crm`` (747 branches)
    the exhaustive form spent 1 226 s of a 1 308 s sweep here, against a
    10-minute activity timeout, so the branch graph never landed at all.

    Three things narrow it, in order of how much they save, and none of them
    touches the ranking above:

    1. :func:`_lower_bounds` — the reachability ``index`` gives every candidate a
       number its true distance cannot fall below. A candidate whose bound already
       loses to the best rank so far is refused unasked. The walk is also SEEDED with
       the candidate of smallest bound, so the best rank arrives first and refuses the
       rest, instead of being reached alphabetically.
    2. :func:`_distance_floor` — a bound on the whole scan at once, which ends
       the walk outright when a candidate reaches it. Counted from the index too,
       with no git process, when the index knows every tip involved.

    **The index is passed in, built once per repository by whoever holds the refs**
    (:func:`build_reachability_index`). A narrower ``candidates`` list — what the
    sweep's cycle repair asks — is a mask over the same index, never a new graph
    read. An index that is unavailable, or that does not know a tip, costs pruning
    and never an answer: those questions go to git per pair.
    3. The rank order itself, which makes an equal-distance candidate later in
       the walk provably unable to win.

    Measured end to end on that project: 1 526 s to 252 s, with every one of the
    747 parents unchanged (``test_infer_parent_characterisation``).

    **Asks git by SHA, never by name.** A Council-side clone has exactly one
    local head; every other branch lives under ``refs/remotes/origin`` and its
    bare name is not a revision git can resolve. Passing names produced a clone
    where all 45 branches came back parentless while the code looked correct —
    each ``merge-base`` failed individually and the failure is indistinguishable
    from "unrelated histories" (2026-08-01, found on the first live sweep). The
    tips are read by :func:`list_branches` in the same pass, so the resolvable
    answer is already in hand.
    """
    if not branch.name or not branch.tip_sha or branch.name == default_branch:
        return ParentGuess("", inferred=False)

    usable = [
        c for c in candidates
        if c.name != branch.name and c.tip_sha
    ]
    if _different_boundaries(index, branch, usable):
        return _parent_with_incomplete_history(branch, usable, default_branch, index)
    # The bound must be taken over the candidates that can actually WIN. A
    # candidate the guard below refuses contains this branch whole, so it leaves
    # nothing of it unreached and drags the union — and with it the floor — to
    # zero. The floor then says "no candidate can beat 0" while every candidate
    # that could beat it has been refused, so the walk never stops early and the
    # branch probes all 746.
    #
    # That is not a corner: it is every branch with a descendant. Measured on
    # big-crm (2026-08-04), it left inference at 44 170 candidate pairs —
    # 59 per branch, 1 226 s of a 1 308 s sweep against a 10-minute timeout.
    #
    # Narrowing the bound changes no ranking and therefore no answer: refused
    # candidates never reach the rank at all. Pinned by
    # test_infer_parent_shortcut.py::TestTheNarrowedFloorAgreesWithTheWideOne.
    # The index answers who already contains this branch without a git process; a
    # branch it does not know is asked of git, which is slower and the same answer.
    downstream = (
        _downstream_from_index(index, branch.tip_sha)
        if index.knows(branch.tip_sha)
        else await _downstream_tips(repo_dir, branch.tip_sha)
    )
    bounding = [
        c for c in usable
        if not _is_refused_as_downstream(
            c, branch_tip=branch.tip_sha, downstream=downstream,
            default_branch=default_branch,
        )
    ]
    floor = await _distance_floor(
        repo_dir, branch.tip_sha, [c.tip_sha for c in bounding], index=index,
    )
    # Walk the DEFAULT first, then by name — the rank tuple's own order. With a
    # floor in hand the walk can stop at the first candidate that reaches it,
    # because nothing later can score lower and the tie-break has already been
    # honoured by the order. Without a floor this is a pure reordering: the
    # winner is decided by the rank tuple, which is a total order over unique
    # branch names, so the sequence cannot change the answer.
    #
    # Only the candidates that can WIN are walked: a refused one would cost three
    # processes to reach the refusal below, and its bound is 0, so no bound skips it.
    # Exact, because the refusal never touches the rank. Measured on huge-crm: one
    # question probed 1 369 descendants of 2 640 candidates (defect 1ca04eee).
    ordered = sorted(
        bounding, key=lambda c: (0 if c.name == default_branch else 1, c.name),
    )

    best: tuple[int, int, str] | None = None
    settled = False
    failure = ""
    probed: set[str] = set()

    async def _measure(candidate: BranchRef) -> int | None:
        """The exact distance for one candidate, or None if it cannot rank.

        Three processes, and deliberately still three. Collapsing them into one
        ``rev-list --count --left-right A...B`` was tried on 2026-08-04: it is
        the same question only where a single merge-base exists, and this
        repository has criss-cross merges. Replaying the 747-branch oracle moved
        15 parents, several into two-branch cycles of exactly the kind the guard
        below exists to prevent. Reverted.
        """
        nonlocal best, failure, settled
        probed.add(candidate.name)
        distances, why = await _measure_distances(repo_dir, branch.tip_sha, candidate.tip_sha)
        if distances is None:
            if why:
                failure = f"could not measure parent {candidate.name}: {why}"
            return None
        distance, candidate_ahead = distances
        # A FEATURE candidate that contains this branch WHOLE and has moved on by
        # itself is downstream, not upstream: it absorbed the branch (a merge),
        # so it cannot be what the branch was cut from. Without this it wins
        # outright — containment makes the merge-base the branch's own tip, i.e.
        # distance 0, the best possible rank.
        #
        # Found live 2026-08-02: after `alice` was merged into `bob`, alice's
        # parent became bob and bob's became alice — a two-branch cycle that
        # reached neither `main` nor anything above it, and let alice read bob's
        # knowledge although bob was never merged into alice.
        #
        # Distance 0 alone must NOT be excluded: a branch cut from its parent and
        # not yet committed to is at distance 0 too, and there the candidate IS
        # the parent. The discriminator is whether the candidate moved on
        # independently — `candidate_ahead` is exactly that.
        # ...but NOT the default branch. Merging into it is the ordinary END of
        # a branch, not evidence about where the branch came from, and excluding
        # it there left the inference falling through to an unrelated SIBLING —
        # which then leaked that sibling's knowledge (found live 2026-08-02:
        # after `keepsgoing` merged into `master`, its parent became a
        # neighbouring feature branch).
        if (
            distance == 0
            and candidate_ahead > 0
            and candidate.name != default_branch
        ):
            return distance
        # Sort key: closest fork point, then the default branch, then the name.
        rank = (
            distance,
            0 if candidate.name == default_branch else 1,
            candidate.name,
        )
        if best is None or rank < best:
            best = rank
        if floor is not None and distance <= floor:
            # Provably optimal: no candidate can score below the floor, and the
            # walk order already settled every tie against the ones behind it.
            settled = True
        return distance

    bounds: dict[str, int] | None = None
    for candidate in ordered:
        if not candidate.tip_sha or candidate.name in probed:
            continue
        if best is not None and bounds is None:
            # The floor did not end the walk on the first candidate, so the
            # bounds are worth computing. The index is already in hand.
            bounds = (
                _lower_bounds(index, branch.tip_sha, ordered)
                if index.available
                else {}
            )
            # Seed the search with the candidate that CAN be closest, instead of
            # arriving at it alphabetically. Every candidate ranked worse than
            # what it establishes is then refused unasked. Probing out of rank
            # order is safe because the refusal below compares rank tuples in
            # full rather than trusting the walk's position.
            if bounds:
                nearest = min(
                    ordered,
                    key=lambda c: (
                        bounds.get(c.name, 0),  # noqa: B023
                        0 if c.name == default_branch else 1,
                        c.name,
                    ),
                )
                if nearest.name != ordered[0].name and nearest.tip_sha:
                    await _measure(nearest)
                    if settled:
                        break
        if bounds and best is not None:
            bound = bounds.get(candidate.name)
            # A candidate whose bound already reaches the best distance cannot
            # win: its true distance is at least the bound, and on a tie the
            # rank tuple below decides — which it loses, because the current
            # best holds a strictly smaller one. Skipping it is exact, not an
            # approximation.
            if bound is not None and (
                bound,
                0 if candidate.name == default_branch else 1,
                candidate.name,
            ) >= best:
                continue
        await _measure(candidate)
        if settled:
            break

    return _rank_answer(best, default_branch, failure)


def _rank_answer(best: tuple[int, int, str] | None, default_branch: str, failure: str) -> ParentGuess:
    if failure and best != (0, 0, default_branch):
        return ParentGuess("", inferred=False, reason=failure)
    if best is None:
        return ParentGuess("", inferred=False)
    return ParentGuess(best[2], inferred=True, hops=best[0])



async def _measure_distances(
    repo_dir: Path, branch_tip: str, candidate_tip: str,
) -> tuple[tuple[int, int] | None, str]:
    rc, out, error = await run_git(repo_dir, "merge-base", branch_tip, candidate_tip)
    if rc == 1:
        return None, ""
    base = out.strip()
    if rc != 0 or not base:
        return None, f"git merge-base: {error or f'exit {rc}, no SHA'}"
    distances: list[int] = []
    for tip in (branch_tip, candidate_tip):
        rc, out, error = await run_git(repo_dir, "rev-list", "--count", f"{base}..{tip}")
        if rc:
            return None, f"git rev-list: {error or f'exit {rc}'}"
        try:
            distances.append(int(out.strip() or "0"))
        except ValueError:
            return None, "git rev-list returned an invalid count"
    return (distances[0], distances[1]), ""


def _parent_with_incomplete_history(
    branch: BranchRef, candidates: list[BranchRef], default_branch: str, index: ReachabilityIndex,
) -> ParentGuess:
    default = next((candidate for candidate in candidates if candidate.name == default_branch), None)
    if default and index.reach_of_tip.get(branch.tip_sha, 0) & index.bit_of.get(default.tip_sha, 0):
        return ParentGuess(default_branch, inferred=True)
    return ParentGuess("", inferred=False, reason=f"{SHALLOW_HISTORY_REASON} git could not establish the parent")


def _different_boundaries(index: ReachabilityIndex, branch: BranchRef, candidates: list[BranchRef]) -> bool:
    if not candidates or not index.boundary_shas:
        return False
    if not index.available:
        return True
    population = index.bit_of.get(branch.tip_sha, 0)
    for candidate in candidates:
        population |= index.bit_of.get(candidate.tip_sha, 0)
    # Ancestors hidden below a boundary shared by all tips cannot change their rank.
    return any(0 < mask & population < population for mask in index.boundary_masks)
