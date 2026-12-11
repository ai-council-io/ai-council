"""Retrieval metrics for the benchmark harness (AM-8.1.a).

Acceptance for the parent block: a run prints numbers and needs no manual interpretation.
That is only true if the numbers cannot be quietly wrong, so the arithmetic is pinned here
against hand-computed values rather than against whatever the implementation happens to do.

## The decisions these tests fix, and why each one is a place benchmarks lie

* **Empty gold raises.** A question with no correct answer is not a hard question, it is a
  broken corpus row. Returning 0.0 makes the system look worse than it is; returning 1.0
  makes it look perfect. Both are numbers a reader would believe. The loader refuses such a
  row (see `test_corpus.py`), and the scorer refuses it again because a pure function that
  can be called from anywhere must not have a plausible wrong answer.
* **Duplicates are measured, not absorbed.** `[A, A, B]` at k=2 gave the reader A and A.
  Silently de-duplicating would credit the retriever for B it never showed. So the list is
  scored as given, and duplicates are counted separately so a retriever padding its page is
  visible rather than flattered.
* **Ids match exactly.** Substring or case-insensitive matching in a scorer is how a
  benchmark becomes unfalsifiable. Hand-written gold is verified once, at load.
* **A mean is never reported without n.** `knowledge/note/1591c8d133cb478dbace1fe32264dd84` §8 is in the plan
  precisely because the upstream project's honesty about corpus size is the useful part.
"""

from __future__ import annotations

import pytest
from ai_council_eval.scoring import (
    QuestionScore,
    aggregate,
    mrr,
    precision_at_k,
    recall_at_k,
    score_question,
)


class TestRecallAtK:
    def test_all_gold_in_the_window(self) -> None:
        assert recall_at_k(["a", "b", "c"], {"a", "b"}, k=3) == 1.0

    def test_half_the_gold_in_the_window(self) -> None:
        assert recall_at_k(["a", "x", "y"], {"a", "b"}, k=3) == 0.5

    def test_gold_below_the_window_does_not_count(self) -> None:
        """The whole point of @k: a hit the caller never saw is not a hit."""
        assert recall_at_k(["x", "y", "a"], {"a"}, k=2) == 0.0

    def test_a_short_result_list_is_not_padded(self) -> None:
        """k=10 against 2 results scores the 2, and does not divide by 10."""
        assert recall_at_k(["a", "x"], {"a", "b"}, k=10) == 0.5

    def test_an_empty_result_list_scores_zero(self) -> None:
        assert recall_at_k([], {"a"}, k=5) == 0.0

    def test_empty_gold_raises_rather_than_inventing_a_number(self) -> None:
        """0.0 would understate and 1.0 would overstate — both look like results."""
        with pytest.raises(ValueError, match="gold"):
            recall_at_k(["a"], set(), k=5)

    def test_k_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="k"):
            recall_at_k(["a"], {"a"}, k=0)

    def test_duplicates_occupy_their_slots(self) -> None:
        """`[a, a, b]` at k=2 showed the reader a and a. b was never on the page.

        De-duplicating first would return 1.0 here — credit for a result that was not
        displayed. This is the single most tempting silent fix in a scorer.
        """
        assert recall_at_k(["a", "a", "b"], {"a", "b"}, k=2) == 0.5

    def test_matching_is_exact(self) -> None:
        """Case and substring matching would make the metric unfalsifiable."""
        assert recall_at_k(["Repo/Foo"], {"repo/foo"}, k=1) == 0.0
        assert recall_at_k(["services/graph/foo.py"], {"foo.py"}, k=1) == 0.0


class TestPrecisionAtK:
    def test_every_result_relevant(self) -> None:
        assert precision_at_k(["a", "b"], {"a", "b"}, k=2) == 1.0

    def test_half_the_window_relevant(self) -> None:
        assert precision_at_k(["a", "x"], {"a"}, k=2) == 0.5

    def test_the_denominator_is_what_was_returned_not_k(self) -> None:
        """One relevant result out of one returned is precision 1.0, not 0.2 at k=5.

        Dividing by k would punish a retriever for being asked for more than exists,
        which is the caller's choice rather than the retriever's error.
        """
        assert precision_at_k(["a"], {"a"}, k=5) == 1.0

    def test_no_results_is_zero_not_undefined(self) -> None:
        """Nothing returned means nothing relevant was shown; that is a real 0."""
        assert precision_at_k([], {"a"}, k=5) == 0.0


class TestMRR:
    def test_first_position_is_one(self) -> None:
        assert mrr(["a", "x"], {"a"}) == 1.0

    def test_second_position_is_a_half(self) -> None:
        assert mrr(["x", "a"], {"a"}) == 0.5

    def test_third_position_is_a_third(self) -> None:
        assert mrr(["x", "y", "a"], {"a"}) == pytest.approx(1 / 3)

    def test_only_the_first_hit_counts(self) -> None:
        """MRR is reciprocal rank of the FIRST relevant result, not a sum over hits."""
        assert mrr(["x", "a", "b"], {"a", "b"}) == 0.5

    def test_no_hit_is_zero(self) -> None:
        assert mrr(["x", "y"], {"a"}) == 0.0

    def test_ranks_are_one_based(self) -> None:
        """Off-by-one here silently doubles the score of every first-position hit."""
        assert mrr(["a"], {"a"}) == 1.0

    def test_empty_gold_raises(self) -> None:
        with pytest.raises(ValueError, match="gold"):
            mrr(["a"], set())


class TestScoreQuestion:
    def test_it_reports_every_k_asked_for(self) -> None:
        score = score_question(
            question_id="q1", ranked=["x", "a", "b"], gold={"a", "b"}, ks=(1, 3),
        )
        assert score.recall_at[1] == 0.0
        assert score.recall_at[3] == 1.0
        assert score.mrr == 0.5

    def test_it_counts_duplicates_so_padding_is_visible(self) -> None:
        score = score_question(
            question_id="q1", ranked=["a", "a", "a"], gold={"a"}, ks=(3,),
        )
        assert score.duplicates == 2, "a retriever padding its page must be visible"

    def test_it_records_how_many_results_came_back(self) -> None:
        """Separating "found nothing" from "found the wrong things" needs this."""
        score = score_question(question_id="q1", ranked=[], gold={"a"}, ks=(5,))
        assert score.returned == 0
        assert score.recall_at[5] == 0.0
        assert score.mrr == 0.0


class TestAggregate:
    def test_the_mean_is_over_questions(self) -> None:
        scores = [
            QuestionScore(question_id="q1", recall_at={5: 1.0}, mrr=1.0, returned=1),
            QuestionScore(question_id="q2", recall_at={5: 0.0}, mrr=0.0, returned=1),
        ]
        summary = aggregate(scores)
        assert summary.recall_at[5] == 0.5
        assert summary.mrr == 0.5

    def test_it_carries_n_because_a_mean_without_n_is_not_a_result(self) -> None:
        scores = [QuestionScore(question_id="q1", recall_at={5: 1.0}, mrr=1.0, returned=1)]
        assert aggregate(scores).questions == 1

    def test_an_empty_run_reports_zero_questions_rather_than_a_score(self) -> None:
        """A harness that prints 0.0 for an empty run reads as "the system failed"."""
        summary = aggregate([])
        assert summary.questions == 0
        assert summary.recall_at == {}
        assert summary.mrr is None

    def test_a_k_missing_from_one_question_is_refused_not_averaged_over_the_rest(
        self,
    ) -> None:
        """Averaging a k that only some questions reported would divide by the wrong n.

        This is the arithmetic slip that makes a partial run look like a better full one.
        """
        scores = [
            QuestionScore(question_id="q1", recall_at={5: 1.0, 10: 1.0}, mrr=1.0, returned=1),
            QuestionScore(question_id="q2", recall_at={5: 0.0}, mrr=0.0, returned=1),
        ]
        with pytest.raises(ValueError, match="10"):
            aggregate(scores)

    def test_it_totals_duplicates_across_the_run(self) -> None:
        scores = [
            QuestionScore(
                question_id="q1", recall_at={5: 1.0}, mrr=1.0, returned=3, duplicates=2,
            ),
            QuestionScore(
                question_id="q2", recall_at={5: 1.0}, mrr=1.0, returned=2, duplicates=1,
            ),
        ]
        assert aggregate(scores).duplicates == 3
