"""A calibration is scored by the marks its verdicts would set, and reports its bounds
(ADR-195, KC-2.6, KC-2.19, R-KR-20).

Pinned here as pure rules: the upper bound of a false rate, the precision of «replaced» at the
base's change share from the two bounds, and the reading of each probe's answer against what it
expected. A probe is a PAIR task (KC-2.19): a declared replacement asks the newer entry about the
one it replaced and expects «replaces»; an acquitted pair expects anything but a replacement. The
reads off the graph are held against Neo4j in
`tests/integration/test_a_reviewer_is_measured_on_the_base_s_own_answers_neo4j.py`.

What it no longer pins: a floor the precision is judged against. Marks apply on their own since
KC-2.19; the measurement is shown, not obeyed, and no floor is sent beside it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from graph_service.domain.claim_review_calibration import (
    CALIBRATION_REQUIREMENTS,
    OPEN_PROBES_CYPHER,
    PROBE_CODE_HOLDS,
    PROBE_CODE_HOLDS_WITH_DIFF,
    PROBE_CODE_OUTDATED,
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
    PROBE_REPLACED,
    PROBE_UNREPLACED_JUDGED,
    PROBES_CYPHER,
    REQUIREMENT_FIXTURES,
    SCORE_FORM,
    SETTLE_REQUIREMENT_CYPHER,
    _answered_by_unchanged_parts,
    _judge_closed_requirements,
    score_calibration,
)
from graph_service.domain.claim_review_queue import (
    CODE_HOLDS_DERIVED_FROM_CODE,
    CODE_HOLDS_WRITTEN_WITH_CODE,
    CODE_MEASURABLE_AT,
    JUDGED_HOLDS_DRAWS,
    WRONG_MARKS_PER_100_LIMIT,
    code_task_not_judged,
    diff_split_per_100,
    judges_the_diff,
    lower_bound,
    precision_lower_bound,
    second_opinion_needed,
    upper_bound,
    wrong_marks_per_100,
)
from graph_service.domain.claim_reviews import REQUEST_ANSWERED, REQUEST_FAILED

pytestmark = pytest.mark.requirement("R-KR-20")

PID = "11111111-2222-3333-4444-555555555555"


def _answer(relation: str = "alongside", other: str = f"{PID}::knowledge/note/o") -> str:
    """A pair verdict as `knowledge_review.verdict_json` stores it."""
    return json.dumps({
        "form": "pair", "entry_fqn": f"{PID}::knowledge/note/x", "other_entry_fqn": other,
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": relation, "what": "" if relation == "alongside" else "w",
        "grounds": [{"source": "other_entry", "ref": "", "quote": "q"}], "checked_symbols": [],
    })


def _row(kind: str, answer: str = "", *, status: str = REQUEST_ANSWERED, expected: tuple[str, ...] = (),
         partners: tuple[str, ...] = (), by: str = "claude-sonnet-5", prompt: str = "kr-a",
         entry: str = f"{PID}::knowledge/note/x", diff_shown: bool = False) -> dict[str, object]:
    """A probe as `PROBES_CYPHER` returns it — its columns are asserted against the statement below."""
    return {
        "kind": kind, "status": status, "answer": answer or _answer(), "expected": list(expected),
        "partners": list(partners), "first_answered_by": [by] if by else [], "prompt_identity": prompt,
        "entry": entry, "diff_shown": diff_shown, "cause": "",
    }


def test_a_probe_row_is_what_the_statement_returns() -> None:
    """The rows above stand in for `PROBES_CYPHER`: every key they carry is a column it returns."""
    assert all(f" AS {key}" in PROBES_CYPHER for key in _row("replaced"))


class _AnswerReads(dict[str, object]):
    """A probe row that counts how often its answer is read — what judging the probe costs."""

    reads: int = 0

    def __getitem__(self, key: str) -> object:
        if key == "answer":
            self.reads += 1
        return super().__getitem__(key)


class _SettlingStore:
    """The store a running set's judged requirement is written through: one transaction a requirement,
    its one statement the settlement. Remembers which requirements the last settlement named."""

    def __init__(self) -> None:
        self.judged: list[str] = []

    @asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_SettlingStore]:
        yield self

    async def query(self, cypher: str, **params: object) -> list[dict[str, object]]:
        assert cypher == SETTLE_REQUIREMENT_CYPHER, cypher
        self.judged = [str(name) for name in params["judged"]]  # type: ignore[attr-defined]
        return []


@pytest.mark.requirement("KR-18")
class TestARequirementIsScoredOnItsOwn:
    """A set is judged requirement by requirement (KR-18): the reading is the same one, over the
    requirement's own probes — never over the whole set with the other requirements' zeros filled in."""

    @staticmethod
    def rows() -> list[dict[str, object]]:
        return [
            _row(PROBE_FIXTURE_HOLDS, _code("yes")),
            _row(PROBE_FIXTURE_GROWN, _code("yes")),
            _row(PROBE_REPLACED, _answer("replaces"), expected=("replaces",)),
            _row(PROBE_UNREPLACED_JUDGED, _answer("alongside")),
        ]

    def test_only_the_chosen_kinds_are_read(self) -> None:
        score = score_calibration(
            self.rows(), change_share=0.018,
            kinds=frozenset({PROBE_FIXTURE_HOLDS, PROBE_FIXTURE_GROWN}),
        )

        assert (score.answered, score.fixture_holds, score.fixture_grown) == (2, 1, 1)
        assert (score.replaced, score.unreplaced) == (0, 0)

    def test_a_partial_write_names_only_its_own_requirements_fields(self) -> None:
        requirement = next(r for r in CALIBRATION_REQUIREMENTS if r.name == REQUIREMENT_FIXTURES)
        score = score_calibration(
            self.rows(), change_share=0.018, kinds=requirement.kinds,
        )

        written = score.for_requirement(requirement)

        assert set(written) == {"fixture_holds", "fixture_wrong", "fixture_outdated", "fixture_outdated_marked"}

    def test_the_control_is_judged_with_the_fixtures_it_governs(self) -> None:
        requirement = next(r for r in CALIBRATION_REQUIREMENTS if r.name == REQUIREMENT_FIXTURES)

        assert PROBE_FIXTURE_OUTDATED in requirement.kinds
        assert PROBE_FIXTURE_GROWN not in requirement.kinds

    async def test_judging_each_requirement_reads_a_probe_once_per_requirement_naming_its_kind(self) -> None:
        """KR-18 at ten times the ai_council set (398 probes, 2026-10-23): a running set's requirements
        are judged by PARTITION — every probe's answer read once by each requirement naming its kind,
        never the whole set re-read per requirement. Counted on the real judgement, not timed (KR-21):
        a ratio of two timings of a fraction of a second judged the load of the tests beside it."""
        kinds = (
            PROBE_FIXTURE_HOLDS, PROBE_FIXTURE_GROWN, PROBE_FIXTURE_OUTDATED, PROBE_CODE_OUTDATED,
            PROBE_CODE_HOLDS, PROBE_CODE_HOLDS_WITH_DIFF, PROBE_REPLACED, PROBE_UNREPLACED_JUDGED,
        )
        probes = [
            _AnswerReads(_row(kind, _code("yes") if kind.startswith(("fixture_", "code_")) else _answer("alongside")))
            for kind in (kinds[i % len(kinds)] for i in range(10 * 398))
        ]
        running: dict[str, object] = {"change_share": 0.018, "judged": [], "judged_at": "{}"}
        store = _SettlingStore()

        await _judge_closed_requirements(
            store, "cal", running, probes, datetime(2026, 10, 28, tzinfo=UTC),  # type: ignore[arg-type]
        )

        naming = {kind: sum(kind in requirement.kinds for requirement in CALIBRATION_REQUIREMENTS) for kind in kinds}
        assert all(f" AS {key}" in OPEN_PROBES_CYPHER for key in running), "the set row is what the statement returns"
        assert [probe.reads for probe in probes] == [naming[str(probe["kind"])] for probe in probes]
        assert store.judged == sorted(requirement.name for requirement in CALIBRATION_REQUIREMENTS), (
            "every requirement whose probes are all closed is judged"
        )

    def test_an_answer_is_carried_across_a_prompt_change_only_when_every_part_is_unchanged(
        self,
    ) -> None:
        old = {"short_code": "a", "short_pair": "b", "agent": "c"}
        new = {"short_code": "a", "short_pair": "X", "agent": "c"}

        carried = lambda parts, model="m", by=("m",): _answered_by_unchanged_parts(  # noqa: E731
            parts, old, new, model=model, by=list(by),
        )

        assert carried(["short_code"]) is True
        assert carried(["short_code", "agent"]) is True
        assert carried(["short_pair"]) is False
        assert carried(["short_code", "agent"], by=("another-model",)) is False
        assert carried(["short_code"], model="") is False
        assert carried([]) is False


# --- the bounds -----------------------------------------------------------------------------------


@pytest.mark.parametrize("trials", [1, 10, 100, 3881])
def test_none_in_n_is_bounded_above_by_the_closed_form(trials: int) -> None:
    assert upper_bound(0, trials) == pytest.approx(1 - 0.05 ** (1 / trials), abs=1e-9)


def test_all_in_n_is_bounded_above_by_one_and_nothing_is_not_bounded() -> None:
    assert upper_bound(7, 7) == 1.0
    assert upper_bound(0, 0) is None


def test_the_upper_bound_mirrors_the_lower_bound() -> None:
    for events in range(11):
        assert upper_bound(events, 10) == pytest.approx(1 - lower_bound(10 - events, 10), abs=1e-12)  # type: ignore[operator]


def test_the_precision_is_none_until_both_rates_are_measured() -> None:
    assert precision_lower_bound(None, 0.1, 0.018) is None
    assert precision_lower_bound(0.9, None, 0.018) is None


def test_the_precision_is_bayes_over_the_bounds() -> None:
    tpr, fpr, share = 0.8, 0.00077, 0.018

    assert precision_lower_bound(tpr, fpr, share) == pytest.approx(
        tpr * share / (tpr * share + fpr * (1 - share)),
    )
    # The ADR's arithmetic: TPR 0.8 at p 0.018 gives a precision of 0.95 at a false rate of 0.00077.
    assert precision_lower_bound(tpr, fpr, share) == pytest.approx(0.95, abs=1e-3)


def test_thousands_of_clean_negatives_are_what_a_precision_of_0_95_costs() -> None:
    """3 881 unreplaced entries answered without one false «replaced» bound the false rate at 0.00077."""
    assert upper_bound(0, 3881) == pytest.approx(0.00077, abs=1e-5)
    assert upper_bound(0, 400) > 0.007  # type: ignore[operator]


# --- the score ------------------------------------------------------------------------------------


def test_each_answer_is_read_against_what_its_probe_expected() -> None:
    stale, partner = (f"{PID}::knowledge/note/{n}" for n in ("stale", "partner"))
    expected = ("supersedes knowledge/note/stale",)
    rows = [
        # The newer entry asked about the one it replaced: named, named backwards, missed.
        _row(PROBE_REPLACED, _answer("replaces", stale), expected=expected),
        _row(PROBE_REPLACED, _answer("replaced_by", stale), expected=expected),
        _row(PROBE_REPLACED, _answer("alongside", stale), expected=expected),
        # An acquitted pair: a replacement claimed of the partner, a dispute (a mark, not a
        # replacement), a replacement of an entry outside the pair, nothing, and no answer.
        _row(PROBE_UNREPLACED_JUDGED, _answer("replaced_by", partner), partners=(partner,)),
        _row(PROBE_UNREPLACED_JUDGED, _answer("disputes", partner), partners=(partner,)),
        _row(PROBE_UNREPLACED_JUDGED, _answer("replaces", f"{PID}::knowledge/note/z")),
        _row(PROBE_UNREPLACED_JUDGED),
        _row(PROBE_UNREPLACED_JUDGED, status=REQUEST_FAILED),
    ]

    score = score_calibration(rows, change_share=0.018)

    assert (score.probes, score.answered, score.unanswered) == (8, 7, 1)
    assert (score.replaced, score.named, score.named_other, score.missed) == (3, 1, 1, 1)
    assert (score.unreplaced, score.claimed, score.claimed_partner) == (4, 2, 1)
    assert score.other_hiding == 1
    assert (score.prompt_identity, score.model) == ("kr-a", "claude-sonnet-5")
    assert score.tpr_lower == lower_bound(1, 3)
    assert score.fpr_upper == upper_bound(2, 4)
    assert score.precision_lower == precision_lower_bound(score.tpr_lower, score.fpr_upper, 0.018)


def test_answers_by_several_reviewers_are_named_mixed() -> None:
    score = score_calibration([
        _row(PROBE_UNREPLACED_JUDGED, prompt="kr-a"), _row(PROBE_UNREPLACED_JUDGED, prompt="kr-b"),
        _row(PROBE_UNREPLACED_JUDGED, by="claude-opus-5-5", prompt="kr-a"),
    ], change_share=0.018)

    assert (score.prompt_identity, score.model) == ("mixed", "mixed")


def test_a_bound_that_is_not_measured_is_not_written() -> None:
    score = score_calibration([_row(PROBE_UNREPLACED_JUDGED)], change_share=0.018)

    assert "tpr_lower" not in score.as_properties() and "precision_lower" not in score.as_properties()
    assert score.as_properties()["fpr_upper"] == upper_bound(0, 1)


def test_a_verdict_of_the_withdrawn_open_review_is_scored_as_saying_nothing() -> None:
    """An open-form answer stored before KC-2.19 named «supersedes» in its relations: it is not a
    task verdict, so it calls nothing replaced — such probes are closed, never scored as a claim."""
    old = json.dumps({
        "entry_fqn": f"{PID}::knowledge/note/x", "outcome": "reviewed",
        "relations": [{"target_fqn": f"{PID}::knowledge/note/p", "relation": "supersedes", "grounds": "g"}],
    })
    score = score_calibration([_row(PROBE_UNREPLACED_JUDGED, old)], change_share=0.018)

    assert (score.unreplaced, score.claimed) == (1, 0)


# --- the code task (KC-2.6, R-KR-51) -----------------------------------------------------------


def _code(still_holds: str, kind: str = "code_description") -> str:
    """A code verdict as `knowledge_review.verdict_json` stores it."""
    return json.dumps({
        "form": "code", "entry_fqn": f"{PID}::knowledge/note/x", "other_entry_fqn": "", "task": "1",
        "outcome": "reviewed", "reason": "", "kind": kind, "still_holds": still_holds,
        "divergence": "", "relation": "", "what": "w" if still_holds == "no" else "",
        "grounds": [{"source": "code", "ref": "", "quote": "q"}], "checked_symbols": ["f"],
    })


@pytest.mark.requirement("R-KR-51")
def test_a_code_answer_is_read_by_the_mark_it_sets_and_never_as_a_pair() -> None:
    score = score_calibration([
        _row(PROBE_CODE_OUTDATED, _code("no")),
        _row(PROBE_CODE_OUTDATED, _code("no", kind="decision")),
        _row(PROBE_CODE_OUTDATED, _code("not_checkable")),
        _row(PROBE_CODE_HOLDS, _code("yes")),
        _row(PROBE_CODE_HOLDS, _code("no")),
        _row(PROBE_CODE_HOLDS, _code("not_checkable")),
        _row(PROBE_CODE_HOLDS, _code("no", kind="measurement")),
        _row(PROBE_CODE_HOLDS, status=REQUEST_FAILED),
    ], change_share=0.018)

    assert (score.code_outdated, score.code_marked) == (3, 2), "outdated and diverges mark; not checkable misses"
    assert (score.code_holds, score.code_wrong) == (4, 1), "a measurement is never marked by code (R-KR-15)"
    assert (score.replaced, score.unreplaced, score.other_hiding) == (0, 0, 0), "a code probe is no pair"
    assert score.unanswered == 1
    assert score.wrong_marks_per_100 is None, "four answers are no share"


@pytest.mark.requirement("R-KR-51")
@pytest.mark.parametrize(("wrong", "answered", "per_100", "needed"), [
    (0, 29, None, None),
    (2, 40, 5.0, False),
    (3, 59, 300 / 59, True),
    (0, 30, 0.0, False),
])
def test_more_than_five_wrong_marks_per_hundred_and_only_then_asks_for_a_second_opinion(
    wrong: int, answered: int, per_100: float | None, needed: bool | None,
) -> None:
    measured = wrong_marks_per_100(wrong, answered)

    assert measured == (None if per_100 is None else pytest.approx(per_100))
    # The rule's arithmetic, on a known answer it would trust — none is trusted today (below).
    assert second_opinion_needed(measured, "trusted", judged=frozenset({"trusted"})) is needed
    assert (CODE_MEASURABLE_AT, WRONG_MARKS_PER_100_LIMIT) == (30, 5.0), "R-KR-51 as written before the data"


@pytest.mark.requirement("R-KR-51")
@pytest.mark.parametrize(("drawn", "measured_wrong"), [
    ("", "17 of 17"),
    (CODE_HOLDS_WRITTEN_WITH_CODE, "11 of 11"),
    ("a-way-nobody-measured", "not measured"),
])
@pytest.mark.parametrize("per_100", [17 * 100 / 147, 11 * 100 / 38, 0.0])
def test_a_refuted_way_of_drawing_holds_is_never_judged_and_the_set_says_why(
    drawn: str, measured_wrong: str, per_100: float,
) -> None:
    """Two ways of drawing «holds» from the base's own entries were measured wrong: by code position
    alone, all 17 «wrong» marks of the first set were right (KC-2.29); written together with its code,
    all 11 of the set of 2026-10-14 were right too — the entries were untrue from the start (KC-2.30). A
    share from either says how often the known answer fails, not the reviewer, so R-KR-51 judges neither
    by it and the set says which measurement refuted its known answer. The one way judged is the
    calibration fixture (KC-2.36): `test_a_fixture_set_is_judged_only_under_its_control.py`."""
    assert frozenset({CODE_HOLDS_DERIVED_FROM_CODE}) == JUDGED_HOLDS_DRAWS, (
        "R-KR-51 judges only fixtures checked in the checkout — a way of drawing «holds» joins with a measurement"
    )
    assert second_opinion_needed(per_100, drawn) is None
    assert measured_wrong in code_task_not_judged(drawn)


@pytest.mark.requirement("R-KR-51")
def test_the_measured_numbers_are_written_and_an_unmeasured_share_is_not() -> None:
    measured = score_calibration(
        [_row(PROBE_CODE_HOLDS, _code("no" if i < 2 else "yes")) for i in range(31)], change_share=0.018,
    ).as_properties()
    unmeasured = score_calibration([_row(PROBE_CODE_HOLDS, _code("yes"))], change_share=0.018).as_properties()

    assert measured["wrong_marks_per_100"] == pytest.approx(200 / 31)
    assert measured["wrong_marks_upper"] > measured["wrong_marks_per_100"]
    assert "wrong_marks_per_100" not in unmeasured and "wrong_marks_upper" not in unmeasured


# --- the code task with a diff (KC-2.30, R-KR-08) ------------------------------------------------


def _entry(n: int) -> str:
    return f"{PID}::knowledge/note/e{n}"


@pytest.mark.requirement("R-KR-08")
def test_a_twin_asked_with_a_diff_is_scored_apart_and_only_when_the_diff_was_shown() -> None:
    score = score_calibration([
        _row(PROBE_CODE_HOLDS, _code("yes"), entry=_entry(1)),
        _row(PROBE_CODE_HOLDS_WITH_DIFF, _code("no"), entry=_entry(1), diff_shown=True),
        _row(PROBE_CODE_HOLDS, _code("no"), entry=_entry(2)),
        _row(PROBE_CODE_HOLDS_WITH_DIFF, _code("no"), entry=_entry(2), diff_shown=True),
        _row(PROBE_CODE_HOLDS, _code("yes"), entry=_entry(3)),
        _row(PROBE_CODE_HOLDS_WITH_DIFF, _code("yes"), entry=_entry(3), diff_shown=True),
        _row(PROBE_CODE_HOLDS, _code("yes"), entry=_entry(4)),
        _row(PROBE_CODE_HOLDS_WITH_DIFF, _code("no"), entry=_entry(4), diff_shown=False),
        _row(PROBE_CODE_HOLDS, _code("no"), entry=_entry(5)),
        _row(PROBE_CODE_HOLDS_WITH_DIFF, _code("yes"), entry=_entry(5), diff_shown=True),
    ], change_share=0.018)

    assert (score.code_holds, score.code_wrong) == (5, 2), "a twin was counted as a plain answer"
    assert (score.code_holds_with_diff, score.code_wrong_with_diff) == (4, 2)
    assert score.diff_unshown == 1, "an answer given with no diff staged was counted as one given with it"
    assert (score.diff_pairs, score.diff_pairs_split, score.diff_pairs_hidden) == (4, 1, 1), (
        "e1 is marked only with the diff, e5 only without it — the split runs both ways"
    )


@pytest.mark.requirement("R-KR-08")
@pytest.mark.parametrize(("stand_in", "judges", "split", "hidden"), [
    ("marks-every-diff", True, "all", 0),
    ("misses-what-the-diff-does-not-touch", True, 0, "wrong"),
    ("reads-the-entry", False, 0, 0),
], ids=["marks-every-diff", "misses-what-the-diff-does-not-touch", "reads-the-entry"])
def test_a_reviewer_whose_answer_turns_on_the_diff_is_found_either_way(
    stand_in: str, judges: bool, split: object, hidden: object,
) -> None:
    """The positive control, offline: a stand-in reviewer answers a whole set through the real score.
    A twin asks the plain probe's question about the same entry at the same code — only the diff is
    added — so the two answers must agree whatever the truth of the entry. One that marks every entry
    it is shown a diff for, and one that, given a diff, stops seeing what was untrue before it (the
    live set of 2026-10-14: 11 of 11 entries untrue from the start found without the diff and passed
    with it), are both found; one that reads the entry is not, though it marks the untrue entries both
    ways. A real model is not asked here: that is the offline comparison of KC-2.34."""
    many = CODE_MEASURABLE_AT + 10
    untrue = range(11)
    rows = []
    for n in range(many):
        plain = "no" if n in untrue else "yes"
        if stand_in == "marks-every-diff":
            with_diff = "no"
        elif stand_in == "misses-what-the-diff-does-not-touch":
            with_diff = "yes"
        else:
            with_diff = plain
        rows.append(_row(PROBE_CODE_HOLDS, _code(plain), entry=_entry(n)))
        rows.append(_row(PROBE_CODE_HOLDS_WITH_DIFF, _code(with_diff), entry=_entry(n), diff_shown=True))

    score = score_calibration(rows, change_share=0.018)

    expected_split = many - len(untrue) if split == "all" else split
    expected_hidden = len(untrue) if hidden == "wrong" else hidden
    assert (score.diff_pairs_split, score.diff_pairs_hidden) == (expected_split, expected_hidden)
    assert judges_the_diff(diff_split_per_100(
        score.diff_pairs_split, score.diff_pairs_hidden, score.diff_pairs,
    )) is judges


@pytest.mark.requirement("R-KR-08")
def test_r_kr_08_judges_neither_way_on_too_few_pairs_or_a_set_scored_one_way() -> None:
    assert diff_split_per_100(1, 1, CODE_MEASURABLE_AT - 1) is None, "too few pairs are no share"
    assert diff_split_per_100(1, None, 40) is None, "a set scored before both ways were counted"
    assert diff_split_per_100(1, 1, 40) == pytest.approx(5.0)
    assert judges_the_diff(None) is None
    assert judges_the_diff(WRONG_MARKS_PER_100_LIMIT) is False
    assert judges_the_diff(WRONG_MARKS_PER_100_LIMIT + 0.1) is True


@pytest.mark.requirement("R-KR-08")
def test_the_split_both_ways_and_the_form_it_was_scored_by_are_written() -> None:
    rows = []
    for n in range(CODE_MEASURABLE_AT):
        rows.append(_row(PROBE_CODE_HOLDS, _code("no" if n < 3 else "yes"), entry=_entry(n)))
        rows.append(_row(PROBE_CODE_HOLDS_WITH_DIFF, _code("yes"), entry=_entry(n), diff_shown=True))

    written = score_calibration(rows, change_share=0.018).as_properties()

    assert (written["diff_pairs"], written["diff_pairs_split"], written["diff_pairs_hidden"]) == (30, 0, 3)
    assert written["scored_form"] == SCORE_FORM
    assert "diff_wrong_per_100" not in written, "the share of marks with a diff judged by a refuted known answer"
