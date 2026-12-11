"""AF-139 — a mentor reply that is not an ANSWER never reaches the worker or the reader as one.

The live mentor is the sharpest machine-input site in this product: its AUGMENT notes are pasted
into the WORKER's prompt, and its verdicts decide what the person is told about the turn. Before
this block it guarded exactly one failure — an ``error`` frame with no text — and two shapes went
straight through:

* **an empty reply with no error frame** parsed as "no notes" / "no steer", indistinguishable
  from a clean verdict;
* **a refusal** parsed the same way for WATCH and REVIEW, and became the notes themselves for
  AUGMENT.

The second one is what made the supervision card lie. A refused WATCH still reached
``_watch_evals += 1``; ``parse_watch`` found no ``STEER:`` in it; and the turn closed with
«Mentor watched this turn — no concerns.» — printed on the strength of a mentor that had
declined to look.

The check lives in ``MentorSession.ask`` — the one point every job passes through — so the
policies below are the EXISTING ones, unchanged. That is the whole design: the choke point names
the fact, and each caller's policy decides what to do about it.
"""
from __future__ import annotations

import pytest
from council_agent.mentor_supervisor import (
    MentorSession,
    MentorSupervisor,
    MentorTurnError,
)

from tests.unit.model_output_corpus import (
    INVENTED_CLASSICS,
    MEASURED_REFUSALS,
    REAL_ANSWERS,
)

REFUSALS = MEASURED_REFUSALS + INVENTED_CLASSICS


def _replying(reply: str) -> MentorSession:
    async def _ask(session_id: str, message: str) -> tuple[str, str]:  # noqa: ARG001
        return reply, "sid-1"

    return MentorSession(_ask)


class TestTheChokePointNamesTheFact:
    @pytest.mark.parametrize("refusal", REFUSALS)
    async def test_a_refusal_fails_the_turn_with_its_cause(self, refusal: str) -> None:
        with pytest.raises(MentorTurnError, match="refused"):
            await _replying(refusal).ask("JOB: WATCH\n…")

    @pytest.mark.parametrize("empty", ["", "   ", "\n\t\n"])
    async def test_an_empty_reply_is_not_no_notes(self, empty: str) -> None:
        """No error frame, no text. This is the shape that used to read as agreement."""
        with pytest.raises(MentorTurnError, match="no text"):
            await _replying(empty).ask("JOB: AUGMENT\n…")

    @pytest.mark.parametrize("answer", REAL_ANSWERS)
    async def test_a_real_answer_passes_through_unchanged(self, answer: str) -> None:
        assert await _replying(answer).ask("JOB: WATCH\n…") == answer

    async def test_the_session_id_survives_an_unusable_reply(self) -> None:
        """The conversation DID advance. Dropping the id would start the next job on a fresh
        mentor with none of the task's context — a second failure caused by the first."""
        session = _replying("I'm sorry, I can't help with that.")

        with pytest.raises(MentorTurnError):
            await session.ask("JOB: WATCH\n…")

        assert session.session_id == "sid-1"


class TestEachPolicyAppliesUnchanged:
    async def test_augment_propagates_so_the_turn_halts_instead_of_running_on_a_refusal(
        self,
    ) -> None:
        """``run_prompt`` retries with a fresh mentor session and then HALTS with a visible
        error. What must never happen is the third outcome: the refusal returned as notes."""
        sup = MentorSupervisor(session=_replying("Не могу — придётся выдумывать."))

        with pytest.raises(MentorTurnError, match="refused"):
            await sup.augment("почини карточку входа")

    async def test_triage_escalates_and_says_what_went_wrong(self) -> None:
        """Escalation was already the policy; the CAUSE is what the person needs to decide
        between re-running the mentor and reviewing the plan by hand."""
        sup = MentorSupervisor(session=_replying("I'm sorry, I can't help with that."))

        verdict = await sup.triage_plan("1. do the thing")

        assert verdict.action == "escalate"
        assert "refused" in verdict.reason
        assert "review it manually" in verdict.reason

    async def test_a_refused_watch_is_not_counted_as_supervision(self) -> None:
        """The defect this block exists for. ``watch_eval_count`` is what the handler reads to
        decide whether it may print «Mentor watched this turn — no concerns.»"""
        sup = MentorSupervisor(session=_replying("I don't have a way to judge that."))

        sup.observe_file_write("Write", {"file_path": "x.py"})
        await sup.settle()

        assert sup.watch_eval_count == 0, (
            "a refused evaluation counted as one performed — the turn would then report "
            "'watched, no concerns' over a mentor that declined to look"
        )
        assert sup.pending_steer == ""  # fails toward silence, as WATCH always has

    async def test_a_refused_review_stays_silent_and_invents_nothing(self) -> None:
        sup = MentorSupervisor(session=_replying("I'm sorry, I can't help with that."))

        await sup.review_changes("diff --git a/x b/x\n+1")

        assert sup.pending_steer == ""
        assert sup.watch_eval_count == 0

    async def test_a_refused_final_review_reports_the_turn_as_unchecked(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The closing gate fails toward silence for the WORKER and toward LOUD for the reader:
        ``final_error`` is what turns into «this turn closed UNCHECKED»."""
        import council_agent.mentor_supervisor as ms

        monkeypatch.setattr(ms, "_FINAL_RETRY_DELAY_S", 0.0)
        sup = MentorSupervisor(session=_replying("Не могу — нечего сказать."))
        sup._trajectory = ["worker did things"]  # noqa: SLF001

        await sup.final_review()

        assert "refused" in sup.final_error
        assert sup.watch_eval_count == 0
