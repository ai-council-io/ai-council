"""What a branch sweep may reuse from the pass before it, and what it must ask git again.

## Why a cache at all

Parent inference is the sweep's whole cost. On `big-crm` it was 1 526 s before the
reachability index and 252 s after; on `huge-crm` (2 590 branches) even the indexed form does not
finish inside the activity's budget, and an unfinished pass leaves NOTHING — the branch graph is
absent rather than stale.

The hourly sweep re-derives the same answers from the same commits. Nothing about a branch whose
tip has not moved, against a candidate whose tip has not moved, can have changed: the merge-base
is the same two commits, so the distance is the same integer. Reuse here is exact, not an
approximation, and that is the only reason it is allowed to decide a parent.

## What decides that a recorded answer may be reused

Three conditions, and each of the three has a way of being wrong that produces a CORRECT-LOOKING
parent for the wrong reason:

* **the branch's own tip** — a moved branch has a new merge-base with everything;
* **every candidate's tip** — a candidate that moved may now win or lose, so it is re-ranked;
* **the conditions the answer was computed under** — the default branch (it is the tie-break AND
  the downstream exemption), whether the clone is shallow (a truncated history answers a
  merge-base question differently), and the inference recipe (the ranking itself changed).

The third is the one nothing else would catch: a recipe change moves no SHA, so without it the
cache reports "nothing moved" for answers today's code would not produce again — and the fix that
changed the ranking never reaches the data. Same axis, same reason, as `OVERLAY_RECIPE`.

## What this file does not prove

That the narrowed walk finds the same parent as the full one. That is a statement about git, and
it is measured against real repositories in `test_infer_parent_incremental.py`.
"""

from __future__ import annotations

import pytest
from ai_council_shared.branch_inference import (
    INFERENCE_RECIPE,
    InferenceConditions,
    RecordedInference,
    answer_after_the_winner_moved,
    better_guess,
    plan_inference,
)
from ai_council_shared.git_branches.refs import BranchRef


def _ref(name: str, tip: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=tip)


def _rec(
    name: str, tip: str, parent: str, hops: int = 3, *, answered_at: int = 1, tip_since: int = 1,
) -> RecordedInference:
    """A record as the sweep writes it; by default answered in pass 1, its tip known since 1."""
    return RecordedInference(
        name=name, branch_tip=tip, parent=parent, hops=hops,
        answered_at=answered_at, tip_since=tip_since,
    )


def _snapshot_only(name: str, tip: str, *, tip_since: int = 1) -> RecordedInference:
    """A record with no answer — the default branch, a FACT, or a branch the pass never reached.

    Every branch the sweep sees gets a record, the default included: the records ARE the refs
    snapshot, so a fixture that leaves one out describes a repository in which that branch just
    appeared."""
    return RecordedInference(
        name=name, branch_tip=tip, parent="", hops=0, answered_at=0, tip_since=tip_since,
    )


def _conditions(**overrides: object) -> InferenceConditions:
    return InferenceConditions(
        default_branch=str(overrides.get("default_branch", "main")),
        shallow=bool(overrides.get("shallow", False)),
        recipe=str(overrides.get("recipe", INFERENCE_RECIPE)),
        landed=bool(overrides.get("landed", True)),
    )


NOW = [_ref("main", "m1"), _ref("feat/x", "x1"), _ref("feat/y", "y1")]
RECORDED = {
    "main": _snapshot_only("main", "m1"),
    "feat/x": _rec("feat/x", "x1", "main"),
    "feat/y": _rec("feat/y", "y1", "main"),
}


class TestNothingMoved:
    def test_every_branch_is_reused_and_git_is_not_asked(self) -> None:
        plan = plan_inference(
            refs=NOW,
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main",
            shallow=False,
        )

        assert plan.full == []
        assert plan.narrowed == {}
        assert set(plan.reuse) == {"feat/x", "feat/y"}
        assert plan.unchanged_repository is True

    def test_the_default_branch_needs_no_record(self) -> None:
        """It has no parent by construction, so its absence from the cache is not a miss."""
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )
        assert "main" not in plan.full
        assert "main" not in plan.reuse


class TestSomethingMoved:
    def test_a_branch_whose_own_tip_moved_is_inferred_from_scratch(self) -> None:
        plan = plan_inference(
            refs=[_ref("main", "m1"), _ref("feat/x", "MOVED"), _ref("feat/y", "y1")],
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.full == ["feat/x"]
        assert "feat/x" not in plan.reuse

    def test_a_branch_that_stood_still_re_ranks_only_what_moved(self) -> None:
        """``feat/y`` did not move, so its distance to every OTHER motionless candidate is the
        same integer as last time. Only the moved one can change the answer — and it is asked,
        because a candidate that moved CLOSER now wins."""
        plan = plan_inference(
            refs=[_ref("main", "m1"), _ref("feat/x", "MOVED"), _ref("feat/y", "y1")],
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.narrowed["feat/y"] == ["feat/x"]
        assert plan.unchanged_repository is False

    def test_a_branch_nobody_knew_is_inferred_in_full(self) -> None:
        plan = plan_inference(
            refs=[*NOW, _ref("feat/new", "n1")],
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert "feat/new" in plan.full

    def test_an_added_branch_is_a_candidate_for_everyone_else(self) -> None:
        """A branch that did not exist last pass is a candidate that MOVED, from nothing to a
        commit. Leaving it out of the re-rank is how a new branch's own children keep pointing
        at whatever they were cut from before it appeared."""
        plan = plan_inference(
            refs=[*NOW, _ref("feat/new", "n1")],
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.narrowed["feat/x"] == ["feat/new"]

    def test_a_branch_whose_recorded_parent_is_gone_is_inferred_in_full(self) -> None:
        """Re-ranking the movers against a winner that no longer exists would compare against a
        rank nothing can be measured from, and the branch would keep a parent the repository
        does not have."""
        plan = plan_inference(
            refs=[_ref("main", "m1"), _ref("feat/x", "x1")],
            recorded={"feat/x": _rec("feat/x", "x1", "feat/gone")},
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.full == ["feat/x"]

    def test_a_vanished_branch_is_not_planned_at_all(self) -> None:
        plan = plan_inference(
            refs=[_ref("main", "m1")],
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )
        assert "feat/x" not in plan.full
        assert "feat/x" not in plan.reuse
        assert "feat/x" not in plan.narrowed


class TestTheConditionsTheAnswerWasComputedUnder:
    """Each of these moves no SHA. Without them the cache reports "nothing changed" for answers
    today's code would not produce again — the failure mode a stamped recipe exists to prevent,
    and the one direction of this axis that fails silently."""

    def test_a_changed_recipe_re_infers_everything(self) -> None:
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(recipe="older",
            ),
            default_branch="main", shallow=False,
        )

        assert sorted(plan.full) == ["feat/x", "feat/y"]
        assert "recipe" in plan.reason

    def test_a_changed_default_branch_re_infers_everything(self) -> None:
        """It is the tie-break AND the exemption from the downstream refusal, so every rank in
        the cache was computed against a different rule."""
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(default_branch="master",
            ),
            default_branch="main", shallow=False,
        )

        assert sorted(plan.full) == ["feat/x", "feat/y"]
        assert "default" in plan.reason

    def test_a_clone_that_became_shallow_re_infers_everything(self) -> None:
        """A truncated history answers a merge-base question differently while every tip stands
        still — the answer changes and nothing about the refs says so."""
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(shallow=True,
            ),
            default_branch="main", shallow=False,
        )

        assert sorted(plan.full) == ["feat/x", "feat/y"]
        assert "shallow" in plan.reason

    def test_a_first_pass_has_nothing_to_reuse(self) -> None:
        plan = plan_inference(
            refs=NOW, recorded={}, previous=None,
            default_branch="main", shallow=False,
        )

        assert sorted(plan.full) == ["feat/x", "feat/y"]
        assert plan.unchanged_repository is False
        assert "no previous pass" in plan.reason


class TestAnswersOfAPassThatDidNotLand:
    """A pass that ran out of budget leaves ANSWERS, and not a graph — the two are apart now.

    One stamp used to say both "these answers were computed under these conditions" and "the graph
    received the write they belong to", and only a pass that reached the graph write could set
    it. A repository too large for one pass therefore never set it, and every pass threw its
    predecessor's answers away. Production, 2026-09-22 (orchestrator log, every hourly pass):
    ``branch inference for huge-crm: 0 reused, 0 re-ranked, 2597 inferred in full — no previous pass
    recorded for this repository``.

    Apart, the answers are reused — they are exact whatever happened to the write — while the
    one decision that is about the GRAPH, skipping the merge passes because nothing moved since
    the graph was written, still waits for a pass that landed.
    """

    def test_its_answers_are_reused(self) -> None:
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(landed=False),
            default_branch="main", shallow=False,
        )

        assert set(plan.reuse) == {"feat/x", "feat/y"}
        assert plan.full == []

    def test_the_repository_is_not_called_unchanged(self) -> None:
        """What "unchanged" licenses is skipping the merge passes, on the grounds that the graph
        already holds their answers. After a pass that never wrote the graph, it does not."""
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(landed=False),
            default_branch="main", shallow=False,
        )

        assert plan.unchanged_repository is False
        assert "did not land" in plan.reason, plan.reason

    def test_the_control_a_landed_pass_is_unchanged(self) -> None:
        """Without it, a planner that never called anything unchanged would pass the test above
        and read as the fix."""
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(landed=True),
            default_branch="main", shallow=False,
        )

        assert plan.unchanged_repository is True


class TestAPassThatStoppedHalfWay:
    """What the next pass may take from a pass that ran out of budget — why records carry numbers.

    The records such a pass leaves are a MIX: the branches it reached carry its answers, the
    ones it never reached carry only their snapshot tip, and a branch it re-inferred may carry a
    new tip that its dependents were never re-ranked against. Read as one snapshot, the mix goes
    wrong in both directions — the first two tests are the ways it does.
    """

    def test_a_branch_it_never_reached_is_inferred_and_challenges_nobody(self) -> None:
        """Pass 1 wrote the snapshot of every tip, answered ``feat/x`` and stopped before
        ``feat/y``. ``feat/x`` was ranked against ``feat/y`` at this very tip, so there is
        nothing to re-rank; a snapshot-only reading would call ``feat/y`` new and redo
        ``feat/x`` — on huge-crm, the whole of the previous pass's work, every pass."""
        recorded = {
            "main": _snapshot_only("main", "m1"),
            "feat/x": _rec("feat/x", "x1", "main"),
            "feat/y": _snapshot_only("feat/y", "y1"),
        }
        plan = plan_inference(
            refs=NOW, recorded=recorded, previous=_conditions(landed=False),
            default_branch="main", shallow=False,
        )

        assert plan.full == ["feat/y"]
        assert set(plan.reuse) == {"feat/x"}
        assert plan.narrowed == {}

    def test_a_winner_moved_by_a_pass_that_stopped_still_sends_its_dependent_back(self) -> None:
        """Pass 1 answered ``d`` against ``w`` at ``w1``. Pass 2 saw ``w`` move, wrote its new
        tip and stopped before reaching ``d``. The records now carry ``w2`` — a snapshot-only
        reading says ``w`` did not move and REUSES ``d``'s distance to a commit ``w`` no longer
        points at. That is a wrong parent, not a slow pass. So ``d`` re-ranks ``w`` again, and
        its recorded answer is no longer a baseline that may decide on its own."""
        refs = [_ref("main", "m1"), _ref("w", "w2"), _ref("d", "d1")]
        recorded = {
            "main": _snapshot_only("main", "m1"),
            "w": _rec("w", "w2", "main", answered_at=2, tip_since=2),
            "d": _rec("d", "d1", "w", hops=1, answered_at=1),
        }
        plan = plan_inference(
            refs=refs, recorded=recorded, previous=_conditions(landed=False),
            default_branch="main", shallow=False,
        )

        assert "d" not in plan.reuse
        assert "w" in plan.narrowed["d"]
        assert plan.winner_moved == {"d"}

    def test_the_control_a_winner_that_stood_still_is_kept(self) -> None:
        """Same records, except ``w``'s tip is the one ``d`` was ranked against. Without this,
        a planner that sent every dependent to the full walk would pass the test above."""
        refs = [_ref("main", "m1"), _ref("w", "w1"), _ref("d", "d1")]
        recorded = {
            "main": _snapshot_only("main", "m1"),
            "w": _rec("w", "w1", "main", answered_at=2, tip_since=1),
            "d": _rec("d", "d1", "w", hops=1, answered_at=1),
        }
        plan = plan_inference(
            refs=refs, recorded=recorded, previous=_conditions(landed=False),
            default_branch="main", shallow=False,
        )

        assert set(plan.reuse) == {"w", "d"}

    def test_a_candidate_that_moved_after_an_answer_challenges_it(self) -> None:
        """``c`` moved in pass 2 and the records already carry its new tip; ``d`` was answered in
        pass 1 against the old one. The move is younger than the answer, so ``c`` is ranked
        against ``d``'s recorded winner — whatever the records say about ``c`` today."""
        refs = [_ref("main", "m1"), _ref("c", "c2"), _ref("d", "d1")]
        recorded = {
            "main": _snapshot_only("main", "m1"),
            "c": _rec("c", "c2", "main", answered_at=2, tip_since=2),
            "d": _rec("d", "d1", "main", answered_at=1),
        }
        plan = plan_inference(
            refs=refs, recorded=recorded, previous=_conditions(landed=False),
            default_branch="main", shallow=False,
        )

        assert plan.narrowed == {"d": ["c"]}

    def test_this_pass_is_numbered_after_the_newest_record(self) -> None:
        recorded = {
            **RECORDED,
            "feat/x": _rec("feat/x", "x1", "main", answered_at=3, tip_since=2),
        }
        plan = plan_inference(
            refs=NOW, recorded=recorded, previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.epoch == 4

    def test_the_snapshot_names_every_tip_no_record_carries(self) -> None:
        """Written before the first answer, so a pass killed after it still leaves the whole
        candidate set it ranked against."""
        refs = [_ref("main", "m1"), _ref("feat/x", "x1"), _ref("feat/y", "Y2"), _ref("feat/z", "z1")]
        plan = plan_inference(
            refs=refs, recorded=RECORDED, previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.snapshot == ["feat/y", "feat/z"]
        assert plan.tip_since == {"main": 1, "feat/x": 1, "feat/y": 2, "feat/z": 2}

    def test_new_conditions_snapshot_every_branch(self) -> None:
        """Every record is dropped as computed under other conditions, so every tip is new."""
        plan = plan_inference(
            refs=NOW, recorded=RECORDED, previous=_conditions(recipe="older"),
            default_branch="main", shallow=False,
        )

        assert plan.snapshot == ["feat/x", "feat/y", "main"]
        assert set(plan.tip_since.values()) == {plan.epoch}


class TestBetterGuess:
    """The min of the recorded rank and the new ones, compared the way the full walk compares:
    ``(distance, default branch first, name)``. Comparing distances alone loses the tie-break,
    and a tie-break that differs between the full and the incremental path is a sweep whose
    answers depend on how it got there."""

    def test_a_nearer_candidate_wins(self) -> None:
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "main", hops=5),
            challenger=("feat/near", 2), default_branch="main",
        )
        assert kept == ("feat/near", 2)

    def test_a_farther_candidate_loses(self) -> None:
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "main", hops=2),
            challenger=("feat/far", 5), default_branch="main",
        )
        assert kept == ("main", 2)

    def test_an_equal_distance_breaks_toward_the_default_branch(self) -> None:
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "feat/a", hops=3),
            challenger=("main", 3), default_branch="main",
        )
        assert kept == ("main", 3)

    def test_an_equal_distance_off_the_default_breaks_by_name(self) -> None:
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "feat/b", hops=3),
            challenger=("feat/a", 3), default_branch="main",
        )
        assert kept == ("feat/a", 3)

    def test_the_default_branch_keeps_a_tie_it_already_holds(self) -> None:
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "main", hops=3),
            challenger=("feat/a", 3), default_branch="main",
        )
        assert kept == ("main", 3)

    def test_a_record_with_no_parent_loses_to_any_answer(self) -> None:
        """An empty parent is not distance zero — it is "nothing was found". Treating its hops
        as a number would let it beat a real candidate."""
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "", hops=0),
            challenger=("main", 9), default_branch="main",
        )
        assert kept == ("main", 9)

    def test_a_record_with_no_parent_survives_no_challenger(self) -> None:
        kept = better_guess(
            recorded=_rec("feat/x", "x1", "", hops=0),
            challenger=None, default_branch="main",
        )
        assert kept == ("", 0)


class TestTheRecipeIsDeclared:
    def test_it_is_a_non_empty_constant(self) -> None:
        """An empty recipe would compare equal to a record written before the stamp existed,
        which is exactly the reading this axis exists to refuse."""
        assert INFERENCE_RECIPE

    def test_a_record_written_before_the_stamp_reads_as_stale(self) -> None:
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(recipe=""),
            default_branch="main", shallow=False,
        )
        assert sorted(plan.full) == ["feat/x", "feat/y"]


@pytest.mark.parametrize("missing", ["feat/x", "feat/y"])
def test_a_branch_with_no_record_is_inferred_even_when_nothing_moved(missing: str) -> None:
    """The cache is not a statement that a branch HAS no parent: a pass killed mid-way leaves
    records for the branches it reached and none for the rest, and the next pass must finish
    the job rather than declare the missing ones parentless."""
    plan = plan_inference(
        refs=NOW,
        recorded={k: v for k, v in RECORDED.items() if k != missing},
        previous=_conditions(),
        default_branch="main", shallow=False,
    )

    assert plan.full == [missing]


class TestABranchWhoseParentIsAFact:
    """A workspace task carries the branch it was cut from (ADR-061 §7). That is a FACT, not a
    guess, so it is neither inferred nor cached as an answer — but the branch's TIP still has to
    reach the refs snapshot, or every other branch reads it as having moved on every pass."""

    def test_it_is_not_planned_at_all(self) -> None:
        plan = plan_inference(
            refs=NOW, recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
            known_parents={"feat/x"},
        )

        assert "feat/x" not in plan.full
        assert "feat/x" not in plan.reuse
        assert "feat/x" not in plan.narrowed

    def test_the_walk_returns_the_moment_the_fact_stops_being_supplied(self) -> None:
        """Its recorded parent is empty because nothing inferred it. Reusing that would leave
        the branch parentless — blind to the default branch's knowledge — on the pass where the
        task's record goes away."""
        plan = plan_inference(
            refs=NOW,
            recorded={
                "main": _snapshot_only("main", "m1"),
                "feat/x": _snapshot_only("feat/x", "x1"),
                "feat/y": _rec("feat/y", "y1", "main"),
            },
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.full == ["feat/x"]
        assert "feat/y" in plan.reuse

    def test_its_tip_still_counts_as_standing_still(self) -> None:
        """The control. If the record did not carry the tip, ``feat/x`` would read as moved and
        every other branch would be re-ranked against it on every single pass — a cache that
        never saves anything, quietly."""
        plan = plan_inference(
            refs=NOW,
            recorded={
                "main": _snapshot_only("main", "m1"),
                "feat/x": _snapshot_only("feat/x", "x1"),
                "feat/y": _rec("feat/y", "y1", "main"),
            },
            previous=_conditions(),
            default_branch="main", shallow=False,
            known_parents={"feat/x"},
        )

        assert plan.unchanged_repository is True
        assert set(plan.reuse) == {"feat/y"}


class TestARecordedRankThatStoppedDescribingAnything:
    """The narrowed walk compares a mover against the RECORDED distance. That comparison is only
    meaningful while the recorded distance still describes something.

    Found by ``test_infer_parent_incremental.py`` on a real repository, not by reading: the
    planner's first cut re-ranked movers against a winner that had itself moved."""

    def test_a_winner_that_moved_is_re_ranked_and_may_not_be_kept_as_it_was(self) -> None:
        """Measured on the ``twins`` shape. ``twin`` sits on ``a``'s commit, so ``a`` wins at
        distance 0. ``a`` then commits once — which makes it DOWNSTREAM of ``twin`` and refused
        outright — and the recorded 0 is a distance to a commit nothing points at any more.
        Keeping it as a baseline answers ``a`` where the full walk answers ``main``: the branch
        reads a sibling's knowledge and loses the default's.

        So the branch re-ranks its moved winner among the movers, and the plan marks it: the
        recorded answer may not win by default, and a mover that ranks worse than it sends the
        branch to the full walk (``answer_after_the_winner_moved``)."""
        plan = plan_inference(
            refs=[_ref("main", "m1"), _ref("a", "MOVED"), _ref("twin", "x1")],
            recorded={
                "main": _snapshot_only("main", "m1"),
                "a": _rec("a", "a1", "main"),
                "twin": _rec("twin", "x1", "a", hops=0),
            },
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.full == ["a"]
        assert plan.narrowed == {"twin": ["a"]}
        assert plan.winner_moved == {"twin"}

    def test_a_branch_whose_winner_stood_still_is_still_narrowed(self) -> None:
        """The control. Without it the rule above would be satisfied by a planner that marked
        every narrowed branch, which turns every re-rank into a possible full walk."""
        plan = plan_inference(
            refs=[_ref("main", "m1"), _ref("a", "MOVED"), _ref("twin", "x1")],
            recorded={
                "main": _snapshot_only("main", "m1"),
                "a": _rec("a", "a1", "main"),
                "twin": _rec("twin", "x1", "main", hops=2),
            },
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.full == ["a"]
        assert plan.narrowed == {"twin": ["a"]}
        assert plan.winner_moved == set()

    def test_the_default_branch_moving_re_ranks_its_children_instead_of_walking_them(
        self,
    ) -> None:
        """The case that made the cold road the price of every commit to the default branch:
        on huge-crm ``develop`` is the recorded winner of most of ~800 branches, and each commit to
        it sent every one of them to the full walk (2026-10-30, 11-06, 11-25, 12-02 — 20 to 30
        minutes each, against 13–16 s between those commits)."""
        plan = plan_inference(
            refs=[_ref("main", "MOVED"), _ref("feat/x", "x1"), _ref("feat/y", "y1")],
            recorded=RECORDED,
            previous=_conditions(),
            default_branch="main", shallow=False,
        )

        assert plan.full == []
        assert plan.narrowed == {"feat/x": ["main"], "feat/y": ["main"]}
        assert plan.winner_moved == {"feat/x", "feat/y"}


class TestAnAnswerAfterTheWinnerMoved:
    """``answer_after_the_winner_moved``: the best mover — the moved winner among them — decides
    only when it ranks no worse than the recorded answer.

    Why that is exact: every candidate that did NOT move ranked strictly worse than the recorded
    answer when it was made (the rank is a total order over unique names), and its rank has not
    changed since — neither tip moved. A mover at or below the recorded rank therefore beats all
    of them. A mover above it may lose to one of them, and only the full walk can say."""

    REC = _rec("feat/x", "x1", "main", hops=3)

    def _settle(self, challenger: tuple[str, int] | None) -> tuple[str, int] | None:
        return answer_after_the_winner_moved(
            recorded=self.REC, challenger=challenger, default_branch="main",
        )

    def test_the_winner_at_the_same_distance_keeps_it(self) -> None:
        assert self._settle(("main", 3)) == ("main", 3)

    def test_the_winner_closer_than_before_keeps_it(self) -> None:
        assert self._settle(("main", 0)) == ("main", 0)

    def test_another_mover_nearer_than_the_recorded_answer_takes_it(self) -> None:
        assert self._settle(("feat/z", 2)) == ("feat/z", 2)

    def test_the_winner_farther_than_before_cannot_decide(self) -> None:
        """A candidate that stood still at distance 4 lost to ``main`` at 3 — and now beats
        ``main`` at 5. Only the full walk sees it."""
        assert self._settle(("main", 5)) is None

    def test_a_tie_off_the_default_ranks_worse_and_cannot_decide(self) -> None:
        """Same distance, but ``feat/z`` is not the default branch: its rank is worse than the
        recorded one, so a candidate that stood still between the two might hold the place."""
        assert self._settle(("feat/z", 3)) is None

    def test_no_mover_ranks_at_all_and_cannot_decide(self) -> None:
        """The ``twins`` case: the moved winner became downstream and is refused outright."""
        assert self._settle(None) is None
