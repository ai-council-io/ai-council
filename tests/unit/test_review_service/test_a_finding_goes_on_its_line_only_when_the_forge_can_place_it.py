"""Which findings can hang on their line of the merge request, and why the rest cannot (ADR-162).

One rule, in the review-service domain, read by BOTH surfaces: the review state carries
its answer per finding (`not_on_a_line_because`), so the page's publish plan offers a
line comment exactly where the publisher will accept one, and the publisher re-applies
it to the STORED review before posting. A second copy of the rule in the page would
drift, and the drift would show as a preview the server refuses.

A finding goes on a line only when all of these hold:

    one located place       a finding about several places is ONE judgement, and one
                            comment on the merge request says so; per-place copies
                            would read as several problems
    its code was kept       the excerpt is the only record of which lines the change
                            ADDED; without it, "is this line new" cannot be told
    the line was added      GitLab places a comment on an unchanged line by its OLD
                            number too, and the review keeps only the new side
"""

from __future__ import annotations

import pytest
from review_service.domain.excerpt import Excerpt, ExcerptLine
from review_service.domain.finding import NO_PLACE_RECORDED, Place, ReviewFinding, Unplaceable
from review_service.domain.line_placement import line_place, not_on_a_line_because


def _excerpt(start: int, added: list[bool]) -> Excerpt:
    return Excerpt(
        start_line=start,
        lines=tuple(ExcerptLine(text=f"line {start + i}", added=a) for i, a in enumerate(added)),
        focus_first=start,
        focus_last=start,
        omitted=0,
    )


def _finding(**overrides: object) -> ReviewFinding:
    fields: dict[str, object] = {
        "rule": "correctness", "judgement": "j", "fingerprint": "ab" * 32,
        "places": (Place(file_path="export_report.py", line=8),),
        "excerpt": _excerpt(5, [True, True, True, True, True]),
    }
    fields.update(overrides)
    return ReviewFinding(**fields)  # type: ignore[arg-type]


def test_a_finding_on_an_added_line_goes_on_that_line() -> None:
    finding = _finding()

    assert not_on_a_line_because(finding) == ""
    assert line_place(finding) == Place(file_path="export_report.py", line=8)


@pytest.mark.parametrize("cause", list(Unplaceable), ids=lambda cause: cause.name)
def test_a_finding_with_no_place_says_why_in_its_own_cause(cause: Unplaceable) -> None:
    """Every cause is its own sentence, and it is the cause's (ADR-171).

    Until 2026-09-27 every finding the reviewer's quote could not be placed for read, in
    the publish window and in the merge request, "the files it pointed at no longer differ
    from the base" — true of none of the four causes. A quote of a REMOVED line (probably
    right) and a quote found nowhere (probably wrong) say opposite things to the person
    deciding whether to publish, and one sentence for both said neither.
    """
    finding = _finding(places=(), excerpt=None, unplaceable=cause)

    assert not_on_a_line_because(finding) == cause.value
    assert line_place(finding) is None


def test_a_finding_whose_cause_was_never_recorded_claims_none() -> None:
    """A finding stored before the cause was kept has no place and no cause. It says
    exactly that — not "about the change as a whole", which would be a claim about the
    reviewer's intent nobody recorded (every model finding quotes code)."""
    finding = _finding(places=(), excerpt=None)

    assert not_on_a_line_because(finding) == NO_PLACE_RECORDED
    assert line_place(finding) is None


def test_a_finding_with_several_places_stays_one_comment() -> None:
    finding = _finding(places=(
        Place(file_path="a.py", line=1), Place(file_path="b.py", line=2),
    ))

    assert "several places" in not_on_a_line_because(finding)


def test_a_place_with_no_line_has_no_line_to_hang_on() -> None:
    finding = _finding(places=(Place(file_path="a.py"),), excerpt=None)

    assert "no line" in not_on_a_line_because(finding)


def test_a_finding_whose_code_was_not_kept_cannot_say_its_line_is_new() -> None:
    finding = _finding(excerpt=None)

    assert "code was not kept" in not_on_a_line_because(finding)


def test_a_line_the_change_did_not_add_is_refused() -> None:
    # Line 8 is the fourth of the excerpt starting at 5 — a context line here.
    finding = _finding(excerpt=_excerpt(5, [True, True, True, False, True]))

    assert "did not add" in not_on_a_line_because(finding)
    assert line_place(finding) is None


def test_a_line_outside_its_excerpt_is_not_guessed_new() -> None:
    finding = _finding(excerpt=_excerpt(20, [True, True]))

    assert "did not add" in not_on_a_line_because(finding)
