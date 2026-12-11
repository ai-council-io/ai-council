"""What the branch sweep may reuse from the pass before it (ADR-106).

Parent inference is the sweep's whole cost, and the hourly pass re-derives the same answers from
the same commits. Nothing about a branch whose tip has not moved, against a candidate whose tip
has not moved, can have changed: the merge-base is the same two commits, so the distance is the
same integer. **The reuse is exact, not an approximation** — that is the only reason it is allowed
to decide a parent rather than merely to seed a search.

## What this module does NOT do

* It never talks to git and never reads the graph. It decides WHAT to ask; the asking, and what
  the answers mean, stay in :mod:`ai_council_shared.git_branches`.
* It cannot tell whether a narrowed walk finds the same parent as a full one. That is a statement
  about git, measured on real repositories in ``tests/unit/test_shared/test_infer_parent_incremental.py``.
* It says nothing about how the records are STORED. A record that never lands is a slower pass,
  never a wrong one: a missing record plans a full inference.

## Two numbers on every record, and why the snapshot alone was not enough

An answer is exact only against the candidate tips it was ranked against. A pass that finishes
writes every record in one go, so the records ARE that snapshot; a pass that runs out of budget
does not — and a repository too large for one pass never finishes one. Two things then go wrong
if the records are read as one snapshot: the branches the pass never reached read as "appeared"
and challenge every answer it did reach (the next pass redoes the work), and a branch whose new
tip was written before its dependents were re-ranked stops reading as "moved" (the next pass
REUSES answers ranked against a winner that is gone — a wrong parent, silently).

So each record carries ``answered_at``, the pass whose candidate set the answer was ranked
against (0: no answer), and ``tip_since``, the pass in which its current tip was first recorded.
A candidate challenges an answer only when its tip is younger than the answer; a winner younger
than the answer is re-ranked among the challengers and decides only if it ranks no worse than
before — otherwise its branch goes back to the full walk. The pass number is one more than the
newest number any record carries — nothing else stores it. For a pass that finished in one go
every answer shares one number, and the rules reduce to "moved since the last pass".

## The one thing that fails silently

The refs tell you where the commits stand. They do not tell you whether today's code would build
the same answer from them. A ranking change moves no SHA, so a cache keyed on refs alone reports
"nothing moved" for every answer the new ranking would revise — and the fix never reaches the
data. :data:`INFERENCE_RECIPE` is that axis, and an ABSENT recipe reads as changed, never as a
match: over-invalidating costs one pass, under-invalidating is undetectable.
"""

from __future__ import annotations

import bisect
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai_council_shared.git_branches.refs import BranchRef

#: What the inferred parent DEPENDS ON, beyond where the commits stand.
#:
#: Bump it whenever the ranking changes in a way that could move an answer: the rank tuple, the
#: downstream refusal, the tie-break, the distance floor's definition, or which candidates are
#: eligible at all. Do NOT bump it for a change that only makes the same answer cheaper — the
#: reachability index and the per-candidate bound are both of that kind, and bumping there costs
#: every installation a full pass for nothing.
#:
#: Same shape and the same reason as ``ai_council_shared.overlay_recipe.OVERLAY_RECIPE``.
INFERENCE_RECIPE = "2026-09-18.rank-distance-default-name"


@dataclass(frozen=True)
class RecordedInference:
    """One branch's answer from an earlier pass.

    ``hops`` is the winning DISTANCE, and it is stored rather than re-derived because the
    incremental path has to compare a new candidate against it — with distances alone the
    comparison loses the tie-break, and a tie-break that differs between the full and the
    incremental path is a sweep whose answer depends on how it got there.

    ``parent`` empty means "the walk found nothing to point at". That is an ANSWER, not a
    missing record, and it is not distance zero: see :func:`better_guess`.
    """

    name: str
    branch_tip: str
    parent: str
    hops: int = 0
    #: The pass whose candidate set this answer was ranked against. 0 = the record is NOT an
    #: answer: the pass never reached the branch, or a FACT stood in for its parent (a workspace
    #: task carries the branch it was cut from, §7). Such a record exists to put the branch's
    #: tip into the snapshot; its empty ``parent`` must never be reused as a result.
    answered_at: int = 0
    #: The pass in which ``branch_tip`` was first recorded — when this branch last moved. Written
    #: for every branch, so every candidate can say whether it moved after a given answer.
    tip_since: int = 0


@dataclass(frozen=True)
class InferenceConditions:
    """The conditions the recorded answers were computed under, and whether their graph landed.

    There is no refs snapshot here: the records are the snapshot, and a second copy would be a
    second thing to keep in step — the one that drifts is the one nobody reads until a sweep
    decides nothing moved.
    """

    default_branch: str
    shallow: bool
    recipe: str
    #: True = the pass that wrote these answers also wrote the GRAPH they belong to, and settled
    #: every merge its passes look for. Since ADR-168 those are two steps — the branches are
    #: written first, content (squash) merges after — and a pass that wrote the branches but left
    #: a content-merge check undecided has NOT landed: "nothing moved" must not let the next pass
    #: skip the question this one could not answer.
    #:
    #: Kept apart from the conditions on purpose. The answers are exact under the conditions
    #: whatever became of the write, so a pass that ran out of budget still leaves reusable
    #: ones — that is what lets a repository too large for one pass converge in several. What
    #: an unlanded pass cannot vouch for is the graph: "nothing moved" licenses skipping the
    #: merge passes only against refs the graph actually received. Required, not defaulted:
    #: every place that builds conditions has to say which of the two it knows.
    landed: bool


@dataclass(frozen=True)
class InferencePlan:
    """What each branch of THIS pass needs, and why."""

    #: name → the recorded answer, reusable as it stands. No git process at all.
    reuse: dict[str, RecordedInference] = field(default_factory=dict)
    #: name → the candidate names that MOVED and must be ranked against the recorded winner.
    narrowed: dict[str, list[str]] = field(default_factory=dict)
    #: The narrowed branches whose recorded WINNER is among the movers. Their recorded rank is a
    #: distance to a commit the winner has left, so it cannot win by default: the best mover
    #: decides only when it ranks no worse than it, and otherwise the branch takes the full walk
    #: (:func:`answer_after_the_winner_moved`).
    winner_moved: set[str] = field(default_factory=set)
    #: Branches needing the whole walk.
    full: list[str] = field(default_factory=list)
    #: Nothing moved since a pass that LANDED — wrote its graph and settled its merges — so the
    #: graph already holds every answer that is a function of the refs, and the sweep skips its
    #: git and content merge passes. Not "nothing moved since the records": an unlanded pass
    #: writes records too.
    unchanged_repository: bool = False
    #: Why this pass is what it is, in words, for the journal. A pass that suddenly re-infers
    #: everything is otherwise indistinguishable from a repository that grew.
    reason: str = ""
    #: This pass's number: one more than the newest number any record carries.
    epoch: int = 1
    #: name → the pass since which the branch's CURRENT tip has been known; ``epoch`` for a
    #: branch with no record or a moved tip. Every record this pass writes carries it.
    tip_since: dict[str, int] = field(default_factory=dict)
    #: Branches whose current tip no record carries yet. The pass writes them — unanswered —
    #: BEFORE its first answer, so a pass killed half-way still leaves the whole candidate set it
    #: ranked against: without them, the branches it never reached would read as new next time
    #: and challenge every answer it did reach.
    snapshot: list[str] = field(default_factory=list)


def plan_inference(
    *,
    refs: Sequence[BranchRef],
    recorded: Mapping[str, RecordedInference],
    previous: InferenceConditions | None,
    default_branch: str,
    shallow: bool,
    known_parents: Collection[str] = (),
) -> InferencePlan:
    """Decide, per branch, between reuse, a narrowed re-rank, and the full walk.

    A branch is planned FULL when anything about its answer is unknown: no answer, its own tip
    moved, or its recorded winner is gone. Everything else is either reused outright or
    re-ranked against exactly the candidates whose tips are younger than its answer — see the
    module docstring for why "younger than the answer" and not "moved since the last pass". A
    winner that MOVED after the answer is one of those candidates, and the branch is marked in
    ``winner_moved``: its re-rank may still end in the full walk.

    The default branch is never planned: it has no parent by construction, so its absence from
    the cache is not a miss. Neither is a branch in ``known_parents`` — a workspace task carries
    the branch it was cut from, and a FACT is not something to infer or to cache. A branch whose
    record holds no answer and whose fact is no longer supplied gets the full walk.
    """
    known = set(known_parents)
    inferable = [
        ref for ref in refs
        if ref.name and ref.tip_sha and ref.name != default_branch and ref.name not in known
    ]
    epoch = 1 + max(
        (max(rec.answered_at, rec.tip_since) for rec in recorded.values()), default=0,
    )
    present = {ref.name: ref.tip_sha for ref in refs if ref.name}

    whole_reason = _conditions_changed(previous, default_branch=default_branch, shallow=shallow)
    if whole_reason:
        # Every record is about to be dropped as computed under other conditions, so every tip
        # is new to the snapshot this pass writes.
        return InferencePlan(
            full=[ref.name for ref in inferable],
            reason=whole_reason,
            epoch=epoch,
            tip_since=dict.fromkeys(present, epoch),
            snapshot=sorted(present),
        )

    # ``previous`` is not None here: every None case is answered by _conditions_changed.
    assert previous is not None  # noqa: S101 — narrows the type; the branch above is exhaustive
    since = {
        name: rec.tip_since if (rec := recorded.get(name)) and rec.branch_tip == tip else epoch
        for name, tip in present.items()
    }
    moved = sorted(name for name, when in since.items() if when == epoch)
    gone = set(recorded) - set(present)

    still = not moved and not gone
    plan = InferencePlan(
        unchanged_repository=still and previous.landed,
        reason=_why(moved=len(moved), gone=len(gone), landed=previous.landed),
        epoch=epoch,
        tip_since=since,
        snapshot=moved,
    )
    by_age = sorted((when, name) for name, when in since.items())
    ages = [when for when, _ in by_age]
    for ref in inferable:
        record = recorded.get(ref.name)
        if record is None or record.branch_tip != ref.tip_sha or record.answered_at <= 0:
            plan.full.append(ref.name)
            continue
        if record.parent and record.parent not in present:
            # The winner is gone: the recorded rank is a distance to nothing, and no mover can
            # be compared with it.
            plan.full.append(ref.name)
            continue
        younger = bisect.bisect_right(ages, record.answered_at)
        challengers = sorted(name for _, name in by_age[younger:] if name != ref.name)
        if not challengers:
            plan.reuse[ref.name] = record
            continue
        plan.narrowed[ref.name] = challengers
        if record.parent and since[record.parent] > record.answered_at:
            # The winner MOVED after the answer, so the distance that won is no longer the
            # distance to it — and a narrowed pass that kept it as the baseline is wrong.
            # Measured on `twins`: `twin` sits on `a`'s commit, so `a` wins at distance 0; `a`
            # then commits once, which makes it DOWNSTREAM of `twin` and refused outright. Kept
            # as a floor, the old 0 answered `a` where the full walk answers `main`. "After the
            # answer", not "in this pass": a pass that wrote the winner's new tip and died
            # before re-ranking this branch would otherwise hide the move from every pass after.
            #
            # The winner is among the challengers (its tip is younger than the answer), so it
            # is re-ranked like any mover; the mark sends the branch to the full walk only when
            # that re-rank comes out worse than the recorded rank. Why not the full walk
            # outright: knowledge/note/1ca04eee395c4894ac172d3f0efd6224.
            plan.winner_moved.add(ref.name)
    return plan


def _why(*, moved: int, gone: int, landed: bool) -> str:
    """The plan's reason when the conditions held, in words for the journal."""
    if moved or gone:
        return f"{moved} branch(es) moved or appeared, {gone} vanished"
    if not landed:
        return (
            "nothing moved since the recorded answers, but the pass that recorded them did not "
            "land — its graph write or its merge passes did not finish"
        )
    return "nothing moved"


def _conditions_changed(
    previous: InferenceConditions | None, *, default_branch: str, shallow: bool,
) -> str:
    """Why every answer must be re-derived, or ``""`` when none must.

    Each of these moves no SHA, so nothing about the refs would report them.
    """
    if previous is None:
        return "no previous pass recorded for this repository"
    if previous.recipe != INFERENCE_RECIPE:
        # Absence reads as CHANGED: a record written before the stamp existed carries none, and
        # vouching for a ranking nobody can check is the claim this axis exists to prevent.
        return (
            f"the inference recipe changed ({previous.recipe or 'unstamped'} -> "
            f"{INFERENCE_RECIPE})"
        )
    if previous.default_branch != default_branch:
        return (
            f"the default branch changed ({previous.default_branch or 'none'} -> "
            f"{default_branch or 'none'}) — it is the tie-break and the downstream exemption"
        )
    if previous.shallow != shallow:
        return (
            f"the clone became shallow={shallow} — a truncated history answers a merge-base "
            f"question differently while every tip stands still"
        )
    return ""


def better_guess(
    *,
    recorded: RecordedInference,
    challenger: tuple[str, int] | None,
    default_branch: str,
) -> tuple[str, int]:
    """The winner between a recorded answer and one the narrowed walk just produced.

    Compared as the full walk compares — ``(distance, default branch first, name)``. Distances
    alone would lose the tie-break, and two branches at the same distance is the ordinary case
    rather than an edge one: everything cut from the same commit ties.

    A recorded answer with no parent is "nothing was found", NOT distance zero. Ranking it as a
    number would let it beat a real candidate, which is how a branch ends up parentless on a
    repository that has an obvious answer for it.
    """
    if challenger is None:
        return recorded.parent, recorded.hops
    if not recorded.parent:
        return challenger
    mine = _rank(recorded.parent, recorded.hops, default_branch)
    theirs = _rank(challenger[0], challenger[1], default_branch)
    return (recorded.parent, recorded.hops) if mine <= theirs else challenger


def answer_after_the_winner_moved(
    *,
    recorded: RecordedInference,
    challenger: tuple[str, int] | None,
    default_branch: str,
) -> tuple[str, int] | None:
    """The answer for a branch whose recorded winner moved, or ``None`` when only the full walk
    can give one.

    ``challenger`` is the best of the movers, the moved winner among them. It decides when it
    ranks no worse than the recorded answer, and that is exact: every candidate that did NOT move
    ranked strictly worse than the recorded answer when it was made — the rank is a total order
    over unique names — and its rank is the same integer today, because neither tip moved. A
    mover at or below the recorded rank therefore beats every one of them.

    A mover above the recorded rank decides nothing: a candidate that stood still between the
    two ranks would win, and nothing here has measured it. Neither does no mover at all — the
    ``twins`` case, where the moved winner became downstream of the branch and was refused.

    On a repository whose branches are cut from the default branch, a commit to it moves no
    merge-base of a branch that does not hold that commit, so the winner re-ranks at the same
    distance and decides — one ranked candidate per branch instead of the whole walk.
    """
    if challenger is None:
        return None
    theirs = _rank(challenger[0], challenger[1], default_branch)
    if theirs <= _rank(recorded.parent, recorded.hops, default_branch):
        return challenger
    return None


def _rank(name: str, hops: int, default_branch: str) -> tuple[int, int, str]:
    """The full walk's rank tuple — distance, the default branch first, then the name."""
    return hops, 0 if name == default_branch else 1, name
