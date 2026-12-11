"""A mark stands on its second opinion where the project names one (ADR-195, KC-2.6, KC-2.18, KC-2.19).

A verdict sets marks beside an entry (R-KR-48) — outdated, the code diverges, replaced, disputed —
and never hides it. Marks apply on their own; where a project names a second opinion (R-KR-51), a
pass by ANOTHER model, blind to the first verdict, is asked, and a mark it does not confirm waits
for a person (`unconfirmed_hold`). A second opinion that disagrees calls no third (KC-2.18).

Pinned here as pure rules, read by the run (orchestrator) and nowhere restated:

* which models may give another opinion — never the family that gave the first;
* what stands after the first pass and the second opinion, and why nothing does;
* why a verdict that stands is held for a person, or "" when it applies on its own;
* the order of code and claim: a claim written after the commit it was checked at may describe work
  not yet committed, and every older commit "diverges" from it while it is true (measured
  2026-10-01: each code divergence on ai_council's stand was a claim about uncommitted files,
  checked at a tip two days older than the claim).
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.knowledge_review import (
    MARK_OUTDATED,
    SECOND_OPINION_SETTING,
    PassReading,
    code_predates_claim,
    confirmation_models,
    settle,
    unconfirmed_hold,
)

pytestmark = pytest.mark.requirement("R-KR-48", "R-KR-51")

PID = "11111111-2222-3333-4444-555555555555"


def _answer(
    *, kind: str = "code_description", verdict: str = "agrees", divergence: str = "",
    relations: list[tuple[str, str]] = (),  # type: ignore[assignment]
) -> str:
    return json.dumps({
        "entry_fqn": f"{PID}::knowledge/note/x",
        "outcome": "reviewed",
        "position": {"text": "what the entry says", "kind": kind},
        "code_check": {"verdict": verdict, "divergence": divergence, "what": "w" if divergence else ""},
        "relations": [
            {"target_fqn": target, "relation": relation, "grounds": "g"} for relation, target in relations
        ],
        "grounds": [{"source": "entry", "ref": "", "quote": "q"}],
    })


# --- code as new as the claim --------------------------------------------------------------------


@pytest.mark.parametrize(("committed_at", "written_at", "predates"), [
    ("2026-10-01T10:48:23Z", "2026-09-29T08:00:00+00:00", False),
    ("2026-09-29T17:00:36Z", "2026-10-01T09:00:29.398279+00:00", True),
    ("", "2026-10-01T09:00:00Z", None),
    ("not a time", "2026-10-01T09:00:00Z", None),
])
def test_code_older_than_a_claim_is_known_or_said_to_be_unknown(
    committed_at: str, written_at: str, predates: bool | None,
) -> None:
    """The label a reader is given (ADR-195 §6) tells "the code checked is older than the entry"
    from "nobody knows which is older"."""
    assert code_predates_claim(committed_at, written_at) is predates


# --- who gives the second opinion ---------------------------------------------------------------


@pytest.mark.parametrize(("first", "expected"), [
    (["claude-sonnet-5"], ["opus", "haiku"]),
    (["claude-opus-5-5"], ["sonnet", "haiku"]),
    (["claude-haiku-4-5-20251001"], ["opus", "sonnet"]),
    (["Claude-Sonnet-5", "claude-haiku-4-5"], ["opus"]),
    ([], ["opus", "sonnet", "haiku"]),
])
def test_another_opinion_comes_from_a_family_that_has_not_answered(
    first: list[str], expected: list[str],
) -> None:
    assert confirmation_models(["opus", "sonnet", "haiku"], first) == expected


def test_a_full_model_id_in_the_preference_is_excluded_by_itself() -> None:
    assert confirmation_models(["claude-opus-5-5", "haiku"], ["claude-opus-5-5"]) == ["haiku"]


def test_a_context_qualifier_does_not_make_another_model() -> None:
    """``deepseek-flash[1m]`` and ``deepseek-flash`` are one model asking itself.

    The bracketed suffix asks the CLI for a larger context window; the endpoint answers
    with the base id. A second opinion must still come from another family.
    """
    assert confirmation_models(
        ["deepseek-flash", "qwen3-max"], ["deepseek-flash[1m]"],
    ) == ["qwen3-max"]
    assert confirmation_models(["deepseek-flash[1m]"], ["deepseek-flash"]) == []


# --- what stands --------------------------------------------------------------------------------

MARK = frozenset({"superseded_by knowledge/note/c"})
OTHER = frozenset({MARK_OUTDATED})


def _pass(by: str, marks: frozenset[str] = frozenset(), *, problem: str = "") -> PassReading:
    return PassReading(
        model=by.split("-")[1] if "-" in by else by, answered_by=(by,) if by else (),
        answer_json="" if problem else json.dumps({"by": by}), problem=problem, marks=marks,
    )


def test_a_verdict_that_marks_nothing_stands_on_one_pass() -> None:
    settled = settle([_pass("claude-sonnet-5")])

    assert (settled.stands, settled.needs_another, settled.confirmed_by, settled.agreed) == (
        0, False, (), None,
    )


def test_a_verdict_that_marks_waits_for_a_second_opinion() -> None:
    settled = settle([_pass("claude-sonnet-5", MARK)])

    assert (settled.stands, settled.needs_another) == (None, True)


def test_a_second_pass_naming_the_same_marks_confirms_the_first() -> None:
    settled = settle([_pass("claude-sonnet-5", MARK), _pass("claude-opus-5-5", MARK)])

    assert (settled.stands, settled.confirmed_by, settled.agreed, settled.needs_another) == (
        0, ("claude-opus-5-5",), True, False,
    )


def test_a_second_pass_naming_other_marks_calls_no_third_and_leaves_the_first_unconfirmed() -> None:
    settled = settle([_pass("claude-sonnet-5", MARK), _pass("claude-opus-5-5", OTHER)])

    assert (settled.stands, settled.needs_another, settled.agreed) == (None, True, False)


def test_a_second_pass_that_marks_nothing_is_a_disagreement_too() -> None:
    settled = settle([_pass("claude-sonnet-5", MARK), _pass("claude-opus-5-5")])

    assert (settled.needs_another, settled.agreed) == (True, False)


def test_a_second_pass_without_an_answer_leaves_nothing_standing_and_names_why() -> None:
    settled = settle([
        _pass("claude-sonnet-5", MARK), _pass("claude-opus-5-5", problem="refused instead of answering"),
    ])

    assert (settled.stands, settled.needs_another, settled.agreed) == (None, False, None)
    assert "refused instead of answering" in settled.cause
    assert "claude-opus-5-5" in settled.cause


def test_a_second_pass_by_the_same_model_proves_nothing() -> None:
    settled = settle([_pass("claude-sonnet-5", MARK), _pass("claude-sonnet-5", MARK)])

    assert (settled.stands, settled.agreed) == (None, None)
    assert "same model" in settled.cause and SECOND_OPINION_SETTING in settled.cause


def test_a_second_pass_that_does_not_say_who_answered_proves_nothing() -> None:
    settled = settle([_pass("claude-sonnet-5", MARK), _pass("", MARK)])

    assert (settled.stands, settled.agreed) == (None, None)
    assert "which model" in settled.cause


def test_without_the_first_pass_s_model_no_later_pass_can_be_shown_to_be_another() -> None:
    settled = settle([_pass("", MARK), _pass("claude-opus-5-5", MARK)])

    assert (settled.stands, settled.agreed) == (None, None)
    assert "which model" in settled.cause


# --- held for a person, or applied on its own (KC-2.19) -----------------------------------------


def test_a_verdict_that_marks_nothing_is_never_held() -> None:
    assert unconfirmed_hold([_pass("claude-sonnet-5")], second_opinion="opus") == ""


def test_with_no_second_opinion_named_a_mark_applies_on_its_own() -> None:
    """The project chose to trust the one model: nothing holds the mark (R-KR-51)."""
    assert unconfirmed_hold([_pass("claude-sonnet-5", MARK)], second_opinion="") == ""


def test_a_second_opinion_that_confirms_holds_nothing() -> None:
    passes = [_pass("claude-sonnet-5", MARK), _pass("claude-opus-5-5", MARK)]

    assert unconfirmed_hold(passes, second_opinion="opus") == ""


def test_a_second_opinion_that_disagrees_holds_the_mark_for_a_person_and_says_who_said_what() -> None:
    passes = [_pass("claude-sonnet-5", MARK), _pass("claude-opus-5-5", OTHER)]

    held = unconfirmed_hold(passes, second_opinion="opus")

    assert held.startswith("the second opinion disagreed")
    for words in ("claude-sonnet-5", "superseded_by knowledge/note/c", "claude-opus-5-5", "outdated"):
        assert words in held


def test_a_second_opinion_of_the_family_that_answered_holds_the_mark_and_says_where_to_change_it() -> None:
    held = unconfirmed_hold([_pass("claude-opus-5-5", MARK)], second_opinion="opus")

    assert "could not be asked" in held and SECOND_OPINION_SETTING in held
