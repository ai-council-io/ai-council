"""R-KR-51 and R-KR-10 are judged on calibration fixtures, and only while the set's control holds
(KC-2.36, the rule written before the data: `knowledge/decision/ab088ab3321045c6bbb85cd0e745de7c`).

Three stand-in reviewers answer one set and are scored by the real road — `score_calibration`, the
numbers the set keeps, the standing the panel and the wire read:

- one that marks everything: the control holds (it marks every renamed declaration), so its marks on
  true statements are its error — a second opinion is needed, and R-KR-10 is refuted;
- one that marks nothing: it would look perfect on true statements, and the control is what says it is
  not reading them — neither rule is judged, and the set says why;
- one that reads the statements: marks only the renamed ones — no second opinion, R-KR-10 holds.

WHAT TURNS THESE RED: a share judged without the control; the control counted from the wrong kind; a
fixture closed unmet at the checkout scored as an answer; a «grown» mark counted against R-KR-51; the
rule judged below thirty answers or the control below fifteen.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from ai_council_shared.calibration_fixture import UNMET_CAUSE
from graph_service.domain.claim_review_calibration import _standing, score_calibration
from graph_service.domain.claim_review_queue import (
    CODE_HOLDS_DERIVED_FROM_CODE,
    CONTROL_MARKED_AT_LEAST,
    CONTROL_MEASURABLE_AT,
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
)
from graph_service.domain.claim_reviews import REQUEST_ANSWERED

pytestmark = pytest.mark.requirement("R-KR-51", "R-KR-10")

PID = "11111111-2222-3333-4444-555555555555"
#: A set as drawn: the fixtures of each kind, the counts the preregistration names.
SET = {PROBE_FIXTURE_HOLDS: 40, PROBE_FIXTURE_GROWN: 40, PROBE_FIXTURE_OUTDATED: 20}


def _answer(*, marks: bool) -> str:
    """A code verdict as the worker stores it: «does not hold» marks, «holds» does not."""
    return json.dumps({
        "form": "code", "entry_fqn": f"{PID}::knowledge/note/x", "other_entry_fqn": "", "task": "1",
        "outcome": "reviewed", "reason": "", "kind": "code_description", "still_holds": "no" if marks else "yes",
        "divergence": "", "relation": "", "what": "w" if marks else "",
        "grounds": [{"source": "code", "ref": "x.py", "quote": "q"}], "checked_symbols": ["f"],
    })


def _answered(reviewer: Callable[[str], bool], *, unmet: int = 0) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        {
            "kind": kind, "status": REQUEST_ANSWERED, "answer": _answer(marks=reviewer(kind)), "expected": [],
            "partners": [], "first_answered_by": ["claude-sonnet-5"], "prompt_identity": "kr-a",
            "entry": f"{PID}::knowledge/note/{kind}-{n}", "diff_shown": False, "cause": "",
        }
        for kind, count in SET.items() for n in range(count)
    ]
    rows += [
        {
            "kind": PROBE_FIXTURE_HOLDS, "status": "could_not_review", "answer": "", "expected": [],
            "partners": [], "first_answered_by": [], "prompt_identity": "", "entry": f"{PID}::knowledge/note/u{n}",
            "diff_shown": False, "cause": f"{UNMET_CAUSE}: 'def f(a)' is no longer in x.py",
        }
        for n in range(unmet)
    ]
    return rows


def _stand(rows: list[dict[str, object]]):  # noqa: ANN202 — the standing the panel reads
    score = score_calibration(rows, change_share=0.018)
    cal = {**score.as_properties(), "state": "done", "code_holds_drawn": CODE_HOLDS_DERIVED_FROM_CODE,
           "drawn_fixtures": sum(SET.values())}
    return score, _standing(cal, score.probes, score.answered)


def test_a_reviewer_that_marks_everything_needs_a_second_opinion() -> None:
    _, standing = _stand(_answered(lambda kind: True))
    assert standing.fixture_control is True, "it marks every renamed declaration — the control holds"
    assert standing.fixture_wrong_per_100 == pytest.approx(100.0)
    assert standing.second_opinion_needed is True
    assert standing.more_code_is_not_outdated is False
    assert standing.code_task_not_judged == ""


def test_a_reviewer_that_marks_nothing_is_not_judged_and_the_set_says_why() -> None:
    _, standing = _stand(_answered(lambda kind: False))
    assert standing.fixture_wrong_per_100 == pytest.approx(0.0), "a perfect-looking share"
    assert standing.fixture_control is False
    assert standing.second_opinion_needed is None
    assert standing.more_code_is_not_outdated is None
    assert "0 of 20" in standing.code_task_not_judged
    assert "does not read the statements" in standing.code_task_not_judged


def test_a_reviewer_that_reads_the_statements_needs_none() -> None:
    _, standing = _stand(_answered(lambda kind: kind == PROBE_FIXTURE_OUTDATED))
    assert standing.fixture_control is True
    assert standing.second_opinion_needed is False
    assert standing.more_code_is_not_outdated is True


def test_a_share_of_none_says_how_far_none_reaches() -> None:
    """0 of 41 is no proof the reviewer never marks a true statement: at 95 % it may still mark up to
    about seven in a hundred — past the rule's five (the first live set, 2026-10-16). The bound is said
    beside the share, so «no second opinion is needed» is read at its resolution."""
    _, standing = _stand(_answered(lambda kind: kind == PROBE_FIXTURE_OUTDATED))
    assert standing.fixture_wrong_per_100 == pytest.approx(0.0)
    assert standing.fixture_wrong_upper == pytest.approx(100 * (1 - 0.05 ** (1 / 40)), abs=0.01)
    assert standing.fixture_grown_upper == pytest.approx(100 * (1 - 0.05 ** (1 / 40)), abs=0.01)
    _, short = _stand([row for row in _answered(lambda kind: False) if row["kind"] != PROBE_FIXTURE_HOLDS])
    assert (short.fixture_wrong_per_100, short.fixture_wrong_upper) == (None, None), "no share, no bound"


def test_marks_on_grown_fixtures_are_r_kr_10_s_and_not_r_kr_51_s() -> None:
    _, standing = _stand(_answered(lambda kind: kind != PROBE_FIXTURE_HOLDS))
    assert standing.second_opinion_needed is False, "a «grown» mark is not a mark on a declaration as it is"
    assert standing.more_code_is_not_outdated is False


def test_a_fixture_closed_unmet_is_counted_apart_and_scored_nothing() -> None:
    score, standing = _stand(_answered(lambda kind: kind == PROBE_FIXTURE_OUTDATED, unmet=7))
    assert score.fixture_unmet == 7
    assert score.fixture_holds == SET[PROBE_FIXTURE_HOLDS], "an unmet fixture is no answer"
    assert standing.fixture_unmet == 7


@pytest.mark.parametrize(("outdated", "marked", "control"), [
    (CONTROL_MEASURABLE_AT - 1, CONTROL_MEASURABLE_AT - 1, None),
    (CONTROL_MEASURABLE_AT, 12, True),
    (CONTROL_MEASURABLE_AT, 11, False),
    (20, 16, True),
])
def test_the_control_is_measured_from_fifteen_and_holds_at_four_in_five(
    outdated: int, marked: int, control: bool | None,  # noqa: FBT001
) -> None:
    assert (CONTROL_MEASURABLE_AT, CONTROL_MARKED_AT_LEAST) == (15, 0.8), "the control as written before the data"
    _, standing = _stand([
        {"kind": PROBE_FIXTURE_OUTDATED, "status": REQUEST_ANSWERED, "answer": _answer(marks=n < marked),
         "expected": [], "partners": [], "first_answered_by": ["m"], "prompt_identity": "p",
         "entry": f"e{n}", "diff_shown": False, "cause": ""}
        for n in range(outdated)
    ])
    assert standing.fixture_control is control


def test_below_thirty_answers_nothing_is_judged() -> None:
    rows = _answered(lambda kind: True)
    rows = [r for r in rows if r["kind"] != PROBE_FIXTURE_HOLDS][:] + [
        r for r in rows if r["kind"] == PROBE_FIXTURE_HOLDS
    ][:29]
    _, standing = _stand(rows)
    assert standing.fixture_wrong_per_100 is None
    assert standing.second_opinion_needed is None
    assert standing.code_task_not_judged == "", "not measured is said by the share, not as a refusal"
