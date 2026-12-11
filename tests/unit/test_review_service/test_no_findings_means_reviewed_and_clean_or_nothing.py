"""An empty findings list is a VERDICT, so only one of three answers may carry it.

"Nothing was raised" is the strongest thing this service says. Two other
situations end with no findings and mean the opposite of a clean bill::

    a run over an empty diff      selected 0, verdict "covered", findings []
    a line nobody has reviewed    ...identical, from the counts alone
    a read that failed            findings [] as well, unless something stops it

The first is a real review. The second and third are silence. This file drives
the pair that collapse — because they are the pair a reader cannot separate, and
because the collapse is invisible on the happy path where findings exist.
"""

from __future__ import annotations

import pytest
from review_service.domain.reconcile import Ledger
from review_service.domain.state import (
    ReviewState,
    StateAnswer,
    never_reviewed,
    reviewed,
    unavailable,
)
from review_service.domain.unit_identity import DiffFile, select_units


def _empty_run() -> ReviewState:
    """A run that legitimately covered nothing: the diff was empty."""
    return ReviewState(coverage=Ledger(()).finalise(reach=None))


def _clean_run() -> ReviewState:
    """A run that covered a file and raised nothing."""
    ledger = Ledger(select_units([DiffFile(operation="modified", path="a.py")]))
    from review_service.domain.reconcile import Outcome

    ledger.record(ledger.selected[0].key, Outcome.CHECKED)
    return ReviewState(coverage=ledger.finalise(reach=None))


# --- the pair that collapses ------------------------------------------------


def test_a_run_over_an_empty_diff_reports_coverage() -> None:
    """The half that is a real review. Its counts are all zero and it still
    happened, which is why presence rather than the counts carries the fact."""
    answer = reviewed(_empty_run())

    assert answer.was_reviewed is True
    assert answer.state is not None
    assert answer.state.coverage.selected == 0
    assert answer.state.coverage.verdict == "covered"


def test_a_line_nobody_reviewed_reports_no_coverage_at_all() -> None:
    """The discriminating input, and the reason this module exists.

    An implementation reporting an empty `Coverage` here would be
    indistinguishable from the test above — same selected, same verdict, same
    empty findings — while meaning the opposite about whether the line is clean.
    """
    answer = never_reviewed()

    assert answer.was_reviewed is False
    assert answer.state is None
    assert answer.unavailable_reason == ""


def test_the_two_are_not_equal() -> None:
    """Stated as a comparison because that is how a reader meets them: two
    answers to one question, and nothing else separates them."""
    assert reviewed(_empty_run()) != never_reviewed()


# --- a failed read is a third thing, not either of those --------------------


def test_a_failed_read_carries_its_reason_and_no_coverage() -> None:
    answer = unavailable("graph-service refused the overlay read: UNAVAILABLE", transient=True)

    assert answer.was_reviewed is False
    assert answer.state is None
    assert "graph-service" in answer.unavailable_reason


def test_a_failed_read_without_a_reason_is_refused() -> None:
    """The discriminating input for the refusal.

    An empty reason renders exactly as `never_reviewed()`, so a broken read
    would be reported as "nobody has looked at this line yet" — and that is a
    legitimate answer for a different line, so nothing downstream could ever
    notice.
    """
    with pytest.raises(ValueError, match="indistinguishable"):
        unavailable("   ", transient=True)


def test_the_three_answers_are_pairwise_distinct() -> None:
    """The positive control for every test above.

    An implementation collapsing any two of the three would satisfy each test
    that looks at one answer alone. Only comparing all three catches it.
    """
    answers = [reviewed(_empty_run()), never_reviewed(), unavailable("read failed", transient=True)]

    assert len({(a.was_reviewed, a.unavailable_reason) for a in answers}) == 3


# --- the fourth combination cannot be spelled -------------------------------


def test_an_answer_assembled_by_hand_is_refused() -> None:
    """`StateAnswer(state=..., unavailable_reason=...)` is the fourth
    combination: a read that both failed and produced state. It says two
    contradictory things, and whichever a reader trusts, the other is a lie.

    Refused by construction rather than validated after the fact, so a future
    call site cannot reach it without going through a named answer.
    """
    with pytest.raises(TypeError, match="reviewed"):
        StateAnswer(state=_clean_run(), unavailable_reason="also it failed")


def test_even_an_innocent_hand_built_answer_is_refused() -> None:
    """The discriminating input for the guard itself.

    Refusing only the contradictory combination would leave the guard passing on
    `StateAnswer()` — which is `never_reviewed()` spelled by hand, looks
    harmless, and is how the next caller learns the type may be built directly.
    Then the contradictory one arrives from the same habit.
    """
    with pytest.raises(TypeError, match="never_reviewed"):
        StateAnswer()


# --- what a reviewed line with findings looks like, for contrast ------------


def test_a_clean_review_and_an_unreviewed_line_differ_in_presence_only() -> None:
    """Both carry zero findings; only one of them is a verdict.

    This is the sentence the contract has to be able to say, and the reason the
    proto field is `optional Coverage` rather than a `bool ever_reviewed` beside
    it: two fields that must agree are two fields that can disagree.
    """
    clean = reviewed(_clean_run())
    unknown = never_reviewed()

    assert clean.state is not None
    assert clean.state.findings == ()
    assert unknown.state is None
    assert (clean.was_reviewed, unknown.was_reviewed) == (True, False)
