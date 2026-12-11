"""A model that declined to look is not a review, and the report must say so.

This is the acceptance the whole of step 4a exists for, stated as the thing that
must NOT happen: the model refuses, and the run reports the units as checked.

The failure is not hypothetical here. `agent_job_worker` shipped that exact
inversion once — a refused mentor WATCH reached `_watch_evals += 1`, parsed to no
steer, and closed the turn with "Mentor watched this turn — no concerns". A
mentor that declined to look, rendered as a clean review. A review run has the
same shape and a bigger blast radius, because its output goes on a merge request.

So one judgement, at one choke point, before anything counts::

    refusal / no text   ->  every unit of the group FAILED, with the CAUSE
    a usable reply      ->  every unit CHECKED, findings returned
"""

from __future__ import annotations

import pytest
from claude_bridge.llm_output import NO_TEXT_REASON, REFUSED_REASON
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.turn import TurnReading, record_turn
from review_service.domain.unit_identity import DiffFile, select_units


def _ledger(count: int = 3) -> Ledger:
    return Ledger(select_units(
        [DiffFile(operation="modified", path=f"src/f{i}.py") for i in range(count)]))


def _one_finding(_reply: str) -> TurnReading:
    return TurnReading(findings=(ReviewFinding(
        rule="convention/no-smart-gateway", judgement="reaches the database directly",
        places=(Place(file_path="src/f0.py", line=3),)),))


def _explodes(_reply: str) -> TurnReading:
    raise AssertionError("the reply was parsed for findings before it was judged")


def _unreadable(_reply: str) -> TurnReading:
    return TurnReading(unreadable_reason="the reply carried no findings array")


# --- the acceptance -----------------------------------------------------------


def test_a_refusal_leaves_every_unit_failed_and_moves_no_checked_counter() -> None:
    """The tracker's own acceptance, verbatim: the unit lands in "failed" and the
    checked counter does not move."""
    ledger = _ledger(3)
    keys = [u.key for u in ledger.selected]

    findings = record_turn(
        ledger, keys, reply="I'm sorry, I can't help with that.", read=_explodes)

    coverage = ledger.finalise(reach=None)
    assert findings == ()
    assert (coverage.checked, coverage.failed) == (0, 3)
    assert coverage.verdict == "partial"


def test_a_refusal_is_not_parsed_for_findings() -> None:
    """The discriminating input for the ORDER of the two steps.

    An implementation that parses first and judges afterwards passes every other
    test in this file — and turns "I'm sorry, I can't help with that" into review
    comments on somebody's merge request. `_explodes` is what notices.
    """
    ledger = _ledger(1)
    record_turn(ledger, [ledger.selected[0].key],
                reply="I cannot assist with that request.", read=_explodes)
    assert ledger.finalise(reach=None).failed == 1


def test_the_cause_travels_into_the_reason() -> None:
    """"Not reviewed" with no cause sends the reader to the logs. The two causes
    ask different things of them: a refusal is about the model's judgement, an
    empty reply is about the run."""
    refused, empty = _ledger(1), _ledger(1)
    record_turn(refused, [refused.selected[0].key],
                reply="I'm sorry, I can't help with that.", read=_explodes)
    record_turn(empty, [empty.selected[0].key], reply="   ", read=_explodes)

    assert REFUSED_REASON in " ".join(refused.finalise(reach=None).reasons)
    assert NO_TEXT_REASON in " ".join(empty.finalise(reach=None).reasons)


def test_the_two_causes_are_told_apart() -> None:
    """The positive control for the pair above: an implementation reporting one
    constant for both would satisfy each assertion taken alone."""
    assert NO_TEXT_REASON != REFUSED_REASON


# --- a usable reply -----------------------------------------------------------


def test_a_usable_reply_checks_every_unit_of_the_group() -> None:
    ledger = _ledger(2)
    keys = [u.key for u in ledger.selected]

    findings = record_turn(ledger, keys, reply="f0 reaches the DB directly", read=_one_finding)

    coverage = ledger.finalise(reach=None)
    assert len(findings) == 1
    assert (coverage.checked, coverage.failed) == (2, 0)
    assert coverage.verdict == "covered"


def test_a_reply_with_no_findings_is_still_a_review() -> None:
    """"I looked and found nothing" is an ANSWER. Filing it as failed would make
    a clean file indistinguishable from a file nobody reviewed — and this run's
    whole value is that the difference is visible."""
    ledger = _ledger(2)
    record_turn(ledger, [u.key for u in ledger.selected],
                reply="Nothing to raise here.", read=lambda _r: TurnReading())
    assert ledger.finalise(reach=None).verdict == "covered"


# --- the judge is the shared one, not a copy ---------------------------------


def test_the_judgement_comes_from_the_shared_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """The project forbids a second copy of this rule, and a copy would pass every
    test above. This one fails on a copy: it replaces the SHARED judge and requires
    the behaviour to follow.

    Refusal detection is a list of observed openers that grows; a private copy
    would silently stop growing with it, and the site would start accepting
    refusals nobody taught it about.
    """
    monkeypatch.setattr(
        "review_service.domain.turn.unusable_reason",
        lambda _text: "the shared judge was consulted",
    )
    ledger = _ledger(1)
    record_turn(ledger, [ledger.selected[0].key], reply="an ordinary answer",
                read=_explodes)
    assert "shared judge" in " ".join(ledger.finalise(reach=None).reasons)


# --- accounting ---------------------------------------------------------------


def test_a_turn_over_no_units_records_nothing() -> None:
    """A group with no units is a defect in whatever grouped them, not a turn to
    record. Recording nothing keeps the buckets summing to the denominator."""
    ledger = _ledger(2)
    record_turn(ledger, [], reply="anything", read=_one_finding)
    assert ledger.finalise(reach=None).failed == 2  # both swept, none recorded by the turn


def test_recording_the_same_unit_twice_is_refused() -> None:
    """Two turns over one unit would make the buckets sum to more than selected —
    the invariant read backwards."""
    ledger = _ledger(1)
    key = ledger.selected[0].key
    record_turn(ledger, [key], reply="fine", read=lambda _r: TurnReading())
    with pytest.raises(ValueError, match="already"):
        record_turn(ledger, [key], reply="fine again", read=lambda _r: TurnReading())


# --- the third outcome: an answer nobody could read ---------------------------


def test_an_unreadable_answer_fails_the_group_rather_than_clearing_it() -> None:
    """The gap the two-outcome version could not express.

    A caller holding only "findings or not" had to file an unreadable reply as
    CHECKED with an empty findings tuple — which reads as "reviewed, no concerns"
    over an answer nobody could parse. The refusal branch above prevents exactly
    that through a different door; this is the door prose comes in by.
    """
    ledger = _ledger(2)
    keys = [u.key for u in ledger.selected]

    findings = record_turn(
        ledger, keys, reply="Sure, here are my thoughts on the change...",
        read=_unreadable)

    coverage = ledger.finalise(reach=None)
    assert findings == ()
    assert (coverage.checked, coverage.failed) == (0, 2), (
        "an unreadable answer was recorded as a completed review"
    )


def test_the_reader_s_own_sentence_travels_not_the_refusal_wording() -> None:
    """Because they send whoever opens the coverage report to different places.

    "The model refused" is about the model; "the reply carried no findings array"
    is about the CONTRACT, and the second is a prompt or a parser problem. One
    shared sentence for both would tell half the readers the wrong thing.
    """
    ledger = _ledger(1)
    record_turn(ledger, [ledger.selected[0].key],
                reply="a perfectly polite paragraph", read=_unreadable)

    _key, outcome, reason = ledger.results()[0]
    assert outcome is Outcome.FAILED
    assert "no findings array" in reason
    assert "refused" not in reason


def test_a_refusal_is_judged_before_the_reader_ever_sees_it() -> None:
    """Order, again, and it is the file's founding property.

    A refusal is ALSO shapeless, so a reader running first would report it as
    "no findings array" — true, useless, and it would bury the fact that the model
    declined. `_explodes` proves `read` is not reached at all.
    """
    ledger = _ledger(1)
    record_turn(ledger, [ledger.selected[0].key],
                reply="I'm sorry, I can't help with that.", read=_explodes)

    _key, _outcome, reason = ledger.results()[0]
    assert "refused" in reason
