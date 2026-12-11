"""A project's measurement of the reviewer reaches the wire field for field (R-KR-20, R-KR-51, KC-2.6).

`claim_review_rpcs._calibration_message` copies `claim_review_queue.CalibrationStanding` into the proto message
by hand, and a field it forgets is dropped with no error — the gateway's schema then has nothing to
declare, and System Health shows the measurement without it. The population is DERIVED from the
producer: every field of the dataclass, set off its default, and every property it answers with,
must come out under the same name.

WHAT TURNS THIS RED: a field or property of the standing the message does not carry, or carries
under a value other than the standing's.
"""

from __future__ import annotations

import dataclasses
import inspect

import pytest
from graph_service.claim_review_rpcs import _calibration_message
from graph_service.domain.claim_review_queue import CODE_HOLDS_WRITTEN_WITH_CODE, CalibrationStanding

pytestmark = pytest.mark.requirement("R-KR-51")


def _off_default() -> CalibrationStanding:
    values: dict[str, object] = {}
    for index, f in enumerate(dataclasses.fields(CalibrationStanding)):
        kind = str(f.type)
        if "float" in kind:
            values[f.name] = 7.25 + index
        elif "int" in kind:
            values[f.name] = 7 + index
        else:
            values[f.name] = f"{f.name}-value"
    return CalibrationStanding(**values)  # type: ignore[arg-type]


#: The standing's draw-time record, not a number a page reads (KR-18): a set keeps the fingerprint of
#: each prompt part to decide what a new set may carry, and the wire carries none of it.
NOT_ON_THE_WIRE = {"prompt_parts"}


def _properties() -> list[str]:
    return [
        name for name, member in inspect.getmembers(CalibrationStanding)
        if isinstance(member, property) and name != "measures_the_live_reviewer"
    ]


def test_every_field_and_property_of_the_standing_reaches_the_message() -> None:
    standing = _off_default()

    message = _calibration_message(standing)

    assert message is not None
    for f in dataclasses.fields(CalibrationStanding):
        if f.name in NOT_ON_THE_WIRE:
            assert not hasattr(message, f.name), f"{f.name} is internal and must not reach the wire"
            continue
        assert getattr(message, f.name) == getattr(standing, f.name), f"{f.name} does not reach the wire"
    for name in _properties():
        assert getattr(message, name) == getattr(standing, name), f"{name} does not reach the wire"
    assert _properties() == [
        "code_task_not_judged", "diff_split_per_100", "fixture_control", "fixture_grown_per_100",
        "fixture_grown_upper", "fixture_wrong_per_100", "fixture_wrong_upper", "judges_the_diff",
        "more_code_is_not_outdated", "second_opinion_needed",
    ], "a new property is a new field the wire must carry"


@pytest.mark.parametrize(("per_100", "drawn", "why"), [
    (None, CODE_HOLDS_WRITTEN_WITH_CODE, ""),
    (28.9, CODE_HOLDS_WRITTEN_WITH_CODE, "11 of 11"),
    (11.6, "", "17 of 17"),
], ids=["not-measured", "written-with-code", "drawn-by-position-alone"])
def test_the_rule_s_verdict_and_why_it_is_not_judged_travel_as_the_standing_decides_them(
    per_100: float | None, drawn: str, why: str,
) -> None:
    message = _calibration_message(CalibrationStanding(wrong_marks_per_100=per_100, code_holds_drawn=drawn))

    assert message is not None
    assert message.second_opinion_needed is None, "no known answer «holds» is judged by today"
    assert (why in message.code_task_not_judged) if why else message.code_task_not_judged == ""


@pytest.mark.parametrize(("split", "hidden", "judged"), [
    (0, None, None), (1, 1, False), (0, 11, True), (3, 0, True),
], ids=["scored-one-way", "five", "hidden-by-the-diff", "marked-only-with-the-diff"])
@pytest.mark.requirement("R-KR-08")
def test_r_kr_08_s_verdict_travels_as_the_standing_decides_it(
    split: int, hidden: int | None, judged: bool | None,
) -> None:
    message = _calibration_message(CalibrationStanding(
        diff_pairs=40 if hidden is not None and split + hidden == 2 else 38, diff_pairs_split=split,
        diff_pairs_hidden=hidden, code_holds_drawn=CODE_HOLDS_WRITTEN_WITH_CODE,
    ))

    assert message is not None
    assert message.diff_pairs_hidden == hidden
    assert message.judges_the_diff is judged
