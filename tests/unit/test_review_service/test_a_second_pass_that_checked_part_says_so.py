"""A second pass that could check only PART of a run removes what it refuted and vouches for
nothing (ADR-169).

Since ADR-169 the pass is asked in bounded parts, and a part can fail — or a comment can point at
more material than one ask may carry. What the pass then did is a third state between "performed"
and "did not answer": it judged some comments and not others. Three rules, each held below on an
input where the wrong version answers differently:

* a refutation from a part that WAS judged removes its finding — the judgement was made, and
  keeping a demonstrably wrong comment because a neighbour's part failed would publish it;
* the pass is NOT_PERFORMED, and the reason counts what stands unchecked — a publisher reading
  "performed" would publish unchecked comments without a person confirming them;
* the model's drop count stays ABSENT, not a number: it is the field a publisher reads as "was
  this checked", and a partial pass did not check the run.

And the verdict type refuses the incoherent shapes: a whole-pass refusal carrying refutations, a
partial pass with no reason, a comment both refuted and unchecked.

Each FINDING says whether the pass judged it (ADR-170): the run is not vouched for, but a comment a
judged part kept was checked, and a comment an unanswered part carried was not. Stamping every
comment with the run's outcome made the checked ones read as unchecked — and, since a stored
verdict with an unconfirmed finding is judged again, sent units nothing was wrong with back to the
reviewer.
"""

from __future__ import annotations

import pytest
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.second_pass import (
    Ground,
    PassOutcome,
    SecondPassVerdict,
    apply_second_pass,
    finding_stamps,
)


def _finding(n: int) -> ReviewFinding:
    return ReviewFinding(
        rule="layering", judgement=f"comment {n} about the handler",
        places=(Place(file_path=f"src/f{n}.py", line=3),),
    )


FINDINGS = tuple(_finding(n) for n in range(4))


def test_a_refutation_from_a_judged_part_removes_its_finding() -> None:
    verdict = SecondPassVerdict(
        refuted=frozenset({0}), unchecked=frozenset({2, 3}),
        unreadable_reason="one part of the pass did not answer",
    )

    kept, report = apply_second_pass(FINDINGS, verdict=verdict)

    assert [f.judgement for f in kept] == [f.judgement for f in FINDINGS[1:]]
    assert report.by_ground == {Ground.REFUTED_BY_A_LINE: 1}


def test_a_partial_pass_vouches_for_nothing() -> None:
    verdict = SecondPassVerdict(
        refuted=frozenset({0}), unchecked=frozenset({2, 3}),
        unreadable_reason="one part of the pass did not answer",
    )

    _kept, report = apply_second_pass(FINDINGS, verdict=verdict)

    assert report.outcome is PassOutcome.NOT_PERFORMED
    assert report.may_publish_unconfirmed is False
    assert "2 of the 4" in report.reason
    assert "one part of the pass did not answer" in report.reason
    assert report.dropped_by_model is None, "a partial pass is not a count of a checked run"


@pytest.mark.parametrize(("verdict", "expected"), [
    (
        SecondPassVerdict(unchecked=frozenset({1, 3}), unreadable_reason="a part did not answer"),
        ("performed", "not_performed", "performed", "not_performed"),
    ),
    (SecondPassVerdict(unreadable_reason="the judge refused"), ("not_performed",) * 4),
    (SecondPassVerdict(), ("performed",) * 4),
    (None, ("skipped",) * 4),
])
def test_each_finding_is_stamped_by_whether_the_pass_judged_it(
    verdict: SecondPassVerdict | None, expected: tuple[str, ...],
) -> None:
    assert tuple(s.value for s in finding_stamps(verdict, total=len(FINDINGS))) == expected


def test_a_pass_that_answered_nothing_still_removes_nothing() -> None:
    """The old whole-pass refusal is unchanged: no verdict, no removals."""
    _kept, report = apply_second_pass(
        FINDINGS, verdict=SecondPassVerdict(unreadable_reason="the judge refused"),
    )

    assert report.outcome is PassOutcome.NOT_PERFORMED
    assert report.by_ground == {}


@pytest.mark.parametrize(
    ("kwargs", "words"),
    [
        ({"refuted": frozenset({1}), "unreadable_reason": "x"}, "refutations"),
        ({"unchecked": frozenset({1})}, "why"),
        (
            {"refuted": frozenset({1}), "unchecked": frozenset({1}), "unreadable_reason": "x"},
            "both",
        ),
    ],
)
def test_the_incoherent_verdicts_are_refused(kwargs: dict, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        SecondPassVerdict(**kwargs)
