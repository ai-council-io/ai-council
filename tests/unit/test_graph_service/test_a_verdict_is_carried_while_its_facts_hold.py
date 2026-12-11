"""A code verdict holds while what it read holds — the rules the sweep carries it by (KR-12, ADR-195).

The model is the source of facts, the system is the judge: a verdict read some symbols
(``checked_symbols``) and quoted some code (``grounds``). While none of those symbols moved and the
quotes are still in the code (the orchestrator reads the files), asking the model again buys an
answer already known. These tests pin the pure half — which shift is carryable, what a carry writes,
which shift is a holdout, when the comparison with the holdouts pauses carrying — on inputs where a
broken rule answers differently.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from ai_council_shared.agent_job_contract import TIER_CARRY
from graph_service.domain.claim_carry import (
    CARRY_AGREEMENT_FLOOR,
    CARRY_AGREEMENT_WINDOW,
    CARRY_HOLDOUT_EVERY,
    CARRY_MEASURABLE_AT,
    CarryAgreement,
    agreement_share,
    carried_content,
    carry_candidate,
    carry_paused,
    holdout,
    plan_carry,
    still_holds_of,
)
from graph_service.domain.claims import (
    ClaimContent,
    CodeCheck,
    Ground,
    Provenance,
    StoredClaim,
    content_of,
    is_outdated,
)

READ = "python_function/m.read_it"
OTHER = "python_function/m.not_read"
REQUEST = "p::claim-review/abc"


def _claim(**overrides: object) -> StoredClaim:
    fields: dict[str, object] = {
        "fqn": "p::claim/a/b", "entry_fqn": "p::knowledge/note/e", "line_fqn": "p::branch/r/main",
        "kind": "code_description", "entry_hash": "h1", "outdated": False,
        "check": CodeCheck(commit="c1", fingerprints={READ: "fp-read", OTHER: "fp-other"}),
        "measured_at": "", "diverges_since": "", "divergence": "",
        "code_committed_at": "2026-10-20T10:00:00+00:00", "written_at": "2026-10-19T10:00:00+00:00",
        "archived_at": "", "archive_reason": "",
        "provenance": Provenance(review_run="run-1", model="claude-x", passes=({"passes": "1"},)),
        "state_hash": "state-1", "updated_at": "2026-10-20T10:00:00+00:00", "checked_whole": True,
        "checked_symbols": (READ,), "grounds": (Ground("code", "m.py:3", "return read_it()"),),
        "grounds_cut": False,
    }
    fields.update(overrides)
    return StoredClaim(**fields)  # type: ignore[arg-type]


MOVED_OUTSIDE = {READ: "fp-read", OTHER: "fp-other-2"}


class TestWhichShiftIsCarried:
    """`carry_candidate`: every condition of the rule, each on an input where only it decides."""

    def test_a_shift_outside_what_the_verdict_read_is_a_candidate(self) -> None:
        candidate = carry_candidate(_claim(), MOVED_OUTSIDE)
        assert candidate is not None
        assert candidate.moved_outside == (OTHER,)
        assert candidate.grounds == (Ground("code", "m.py:3", "return read_it()"),)

    def test_a_symbol_gone_that_the_verdict_did_not_read_is_a_shift_outside(self) -> None:
        candidate = carry_candidate(_claim(), {READ: "fp-read"})
        assert candidate is not None and candidate.moved_outside == (OTHER,)

    @pytest.mark.parametrize(("claim", "now_code"), [
        pytest.param(_claim(), {READ: "fp-read-2", OTHER: "fp-other"}, id="read-symbol-moved"),
        pytest.param(_claim(), {OTHER: "fp-other-2"}, id="read-symbol-gone"),
        pytest.param(_claim(), {READ: None, OTHER: "fp-other-2"}, id="read-symbol-unmeasured"),
        pytest.param(_claim(checked_symbols=()), MOVED_OUTSIDE, id="nothing-read"),
        pytest.param(
            _claim(grounds=(Ground("entry", "", "the entry says so"),)), MOVED_OUTSIDE, id="no-code-ground",
        ),
        pytest.param(
            _claim(grounds=(Ground("code", "m.py", "   "),)), MOVED_OUTSIDE, id="an-empty-quote-is-no-ground",
        ),
        pytest.param(_claim(grounds_cut=True), MOVED_OUTSIDE, id="grounds-cut"),
        pytest.param(_claim(kind="decision"), MOVED_OUTSIDE, id="a-decision"),
        pytest.param(_claim(kind=""), MOVED_OUTSIDE, id="no-verdict"),
    ])
    def test_otherwise_it_is_asked_again(self, claim: StoredClaim, now_code: dict[str, str | None]) -> None:
        """Which REASON is carried (only `code_changed` alone) is the sweep's to judge, before this
        rule — `test_a_decision_is_not_checked_against_code.py`."""
        assert carry_candidate(claim, now_code) is None

    def test_a_diff_ground_is_a_ground_in_the_code(self) -> None:
        claim = _claim(grounds=(Ground("diff", "", "+    return read_it()"),))
        candidate = carry_candidate(claim, MOVED_OUTSIDE)
        assert candidate is not None and candidate.grounds == claim.grounds


class TestWhatACarryWrites:
    def test_only_the_code_it_was_checked_on_moves(self) -> None:
        claim = _claim()
        carried = carried_content(claim, MOVED_OUTSIDE, "c2", "2026-10-22T08:00:00+00:00")
        assert carried == replace(
            content_of(claim),
            check=CodeCheck(commit="c2", fingerprints=MOVED_OUTSIDE),
            code_committed_at="2026-10-22T08:00:00+00:00",
        )

    def test_a_symbol_gone_leaves_the_check(self) -> None:
        carried = carried_content(_claim(), {READ: "fp-read"}, "c2", "")
        assert dict(carried.check.fingerprints) == {READ: "fp-read"}

    def test_the_operation_is_the_same_verdict_on_the_new_commit(self) -> None:
        claim = _claim()
        op = plan_carry(claim, REQUEST, MOVED_OUTSIDE, "c2", "2026-10-22T08:00:00+00:00")
        assert not isinstance(op, str)
        assert (op.op, op.entry_fqn, op.entry_hash_read, op.claim_hash_read) == (
            "change", claim.entry_fqn, "h1", "state-1",
        )
        assert op.provenance == claim.provenance
        assert (op.tier, op.request_fqn) == (TIER_CARRY, REQUEST)
        assert op.verdict == {"carried": {
            "from": "c1", "to": "c2", "moved_outside": [OTHER], "grounds_found": 1,
        }}
        assert op.evidence == ({"source": "code", "ref": "m.py:3", "quote": "return read_it()"},)
        assert op.content is not None and op.content.check.commit == "c2"

    def test_a_carry_never_sets_or_lifts_a_mark(self) -> None:
        """A divergence found on code older than the entry is no mark; on code newer than the entry
        it would be «outdated». The sweep does not carry such a shift (`code_caught_up`), and the rule
        holds by itself anyway: the carry is refused rather than turn the mark on."""
        claim = _claim(
            diverges_since="c0", divergence="it does something else",
            code_committed_at="2026-10-18T10:00:00+00:00", written_at="2026-10-19T10:00:00+00:00",
        )
        assert not is_outdated(content_of(claim))
        refused = plan_carry(claim, REQUEST, MOVED_OUTSIDE, "c2", "2026-10-22T08:00:00+00:00")
        assert isinstance(refused, str) and "mark" in refused

    def test_a_mark_that_stands_is_carried_as_it_stands(self) -> None:
        claim = _claim(diverges_since="c1", divergence="it does something else")
        op = plan_carry(claim, REQUEST, MOVED_OUTSIDE, "c2", "2026-10-22T08:00:00+00:00")
        assert not isinstance(op, str) and op.content is not None
        assert (op.content.diverges_since, op.content.divergence) == ("c1", "it does something else")
        assert is_outdated(op.content) and is_outdated(content_of(claim))

    def test_a_position_no_longer_carryable_is_refused_with_why(self) -> None:
        refused = plan_carry(_claim(), REQUEST, {READ: "fp-read-2", OTHER: "fp-other"}, "c2", "")
        assert isinstance(refused, str) and READ in refused


class TestTheHoldout:
    def test_the_same_shift_is_always_the_same_answer(self) -> None:
        assert [holdout(f"k{i}") for i in range(50)] == [holdout(f"k{i}") for i in range(50)]

    def test_about_one_shift_in_ten_goes_to_the_model(self) -> None:
        held = sum(holdout(f"p::knowledge/note/{i}|line#1|h|sig{i}") for i in range(10_000))
        assert CARRY_HOLDOUT_EVERY == 10
        assert 850 <= held <= 1_150


class TestThePause:
    @pytest.mark.parametrize(("answered", "agreed", "paused", "share"), [
        pytest.param(CARRY_MEASURABLE_AT - 1, 0, False, None, id="too-few-to-judge"),
        pytest.param(40, 35, True, 35 / 40, id="40-answered-below-the-floor"),
        pytest.param(40, 36, False, 0.9, id="40-answered-at-the-floor"),
        pytest.param(100, 95, False, 0.95, id="a-full-window-above"),
        pytest.param(100, 80, True, 0.8, id="a-full-window-below"),
    ])
    def test_carrying_pauses_below_the_floor_on_a_measurable_window(
        self, answered: int, agreed: int, paused: bool, share: float | None,  # noqa: FBT001
    ) -> None:
        agreement = CarryAgreement(answered=answered, agreed=agreed)
        assert carry_paused(agreement) is paused
        assert agreement_share(agreement) == share

    def test_the_numbers_are_the_decided_ones(self) -> None:
        assert (CARRY_AGREEMENT_WINDOW, CARRY_MEASURABLE_AT, CARRY_AGREEMENT_FLOOR) == (100, 40, 0.90)


class TestWhatAHoldoutAnswered:
    @pytest.mark.parametrize(("answer", "expected"), [
        pytest.param(json.dumps({"still_holds": "yes"}), "yes", id="yes"),
        pytest.param(json.dumps({"still_holds": "no"}), "no", id="no"),
        pytest.param(json.dumps({"still_holds": "not_checkable"}), "", id="not-checkable-is-no-answer"),
        pytest.param(json.dumps({"relation": "alongside"}), "", id="a-pair-answer"),
        pytest.param(json.dumps(["yes"]), "", id="not-an-object"),
        pytest.param("not json", "", id="not-json"),
        pytest.param("", "", id="empty"),
    ])
    def test_only_yes_or_no_is_an_answer_to_compare(self, answer: str, expected: str) -> None:
        assert still_holds_of(answer) == expected


def test_a_carried_content_is_still_a_content() -> None:
    assert isinstance(carried_content(_claim(), MOVED_OUTSIDE, "c2", ""), ClaimContent)
