"""The distillation stops taking the model's word for which ticket it distilled (AF-147).

``parse_ticket_distill_results`` already refused to drop a ticket the agent forgot to
report. What it accepted without question was the agent's claim about WHICH entry a
ticket's knowledge landed in — and that claim is exactly what went wrong on the live
base: tickets 10599 and 10622 report one entry between them, because the second note was
titled with the first ticket's number and ``upsert_by_title`` overwrote it.

Nothing here trusts the model. The activity requested a specific set of ticket ids, so
two facts are checkable on its own terms — one entry claimed by two tickets, and a title
naming somebody else's ticket. A ticket failed here stays ``distill_status="pending"``
(trigger-before-advance), so neither the watermark nor the ``DISTILLED_FROM`` edge is
written for it and the next sweep retries.

Both sides of a collision fail, not one: which of them legitimately owns the surviving
entry is precisely what cannot be told from here.
"""

from __future__ import annotations

import json

from agent_job_worker.activities.ticket_distill import parse_ticket_distill_results


def _stdout(results: list[dict[str, object]]) -> str:
    """One assistant stream-json line carrying the agent's summary."""
    payload = json.dumps({"results": results})
    return json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": payload}]},
    })


def _ok(external_id: str, *, title: str = "", fqn: str = "") -> dict[str, object]:
    return {
        "external_id": external_id,
        "status": "distilled",
        "title": title or f"Ticket #{external_id}: subject",
        "entries_written": 1,
        "knowledge_fqn": fqn or f"p::knowledge/note/{external_id}",
    }


class TestOneEntryClaimedByTwoTickets:
    def test_both_sides_fail(self) -> None:
        """The live pair. Failing one would leave the other's loss unrepaired."""
        shared = "p::knowledge/note/shared"
        out = parse_ticket_distill_results(
            _stdout([_ok("10599", fqn=shared), _ok("10622", fqn=shared)]),
            ["10599", "10622"],
        )

        assert [r.status for r in out] == ["failed", "failed"]
        assert "10622" in out[0].error and "10599" in out[1].error, (
            "the error has to name the other side, or nobody can tell what happened"
        )

    def test_a_third_ticket_with_its_own_entry_is_untouched(self) -> None:
        """The control case: a collision must not fail the whole batch."""
        shared = "p::knowledge/note/shared"
        out = parse_ticket_distill_results(
            _stdout([_ok("1", fqn=shared), _ok("2", fqn=shared), _ok("3")]),
            ["1", "2", "3"],
        )

        assert [r.status for r in out] == ["failed", "failed", "distilled"]

    def test_two_tickets_that_both_failed_are_not_a_collision(self) -> None:
        """An entry FQN reported beside a failure is not a claim on that entry."""
        out = parse_ticket_distill_results(
            _stdout([
                {"external_id": "1", "status": "failed", "knowledge_fqn": "x"},
                {"external_id": "2", "status": "failed", "knowledge_fqn": "x"},
            ]),
            ["1", "2"],
        )

        assert all("cannot be the distillation of two" not in r.error for r in out)

    def test_an_empty_fqn_is_not_shared(self) -> None:
        """"The agent reported no entry" must not read as "they share one"."""
        out = parse_ticket_distill_results(
            _stdout([_ok("1", fqn=" "), _ok("2", fqn=" ")]),
            ["1", "2"],
        )
        # Whitespace is a value; genuinely absent is the case that matters.
        out_absent = parse_ticket_distill_results(
            _stdout([
                {"external_id": "1", "status": "distilled", "title": "Ticket #1: a"},
                {"external_id": "2", "status": "distilled", "title": "Ticket #2: b"},
            ]),
            ["1", "2"],
        )
        assert [r.status for r in out_absent] == ["distilled", "distilled"]
        assert [r.status for r in out] == ["failed", "failed"]


class TestATitleNamingAnotherTicket:
    def test_it_fails_that_ticket(self) -> None:
        out = parse_ticket_distill_results(
            _stdout([_ok("10622", title="Ticket #10599: Corefy")]),
            ["10622"],
        )

        assert out[0].status == "failed"
        assert "#10599" in out[0].error and "#10622" in out[0].error

    def test_a_title_that_names_no_ticket_is_left_alone(self) -> None:
        """The control case.

        Not following the naming convention is untidy; it is not a collision, and
        the stored title no longer depends on it — graph-service derives the number
        from the tag. Failing on it would re-run agents for a cosmetic complaint.
        """
        out = parse_ticket_distill_results(
            _stdout([_ok("10622", title="Corefy field mapping")]),
            ["10622"],
        )

        assert out[0].status == "distilled"

    def test_the_agreeing_case_still_passes(self) -> None:
        out = parse_ticket_distill_results(_stdout([_ok("10622")]), ["10622"])

        assert out[0].status == "distilled"
        assert out[0].error == ""


class TestTheOlderRefusalsStillHold:
    def test_an_unreported_ticket_still_fails(self) -> None:
        out = parse_ticket_distill_results(_stdout([_ok("1")]), ["1", "2"])

        assert [r.status for r in out] == ["distilled", "failed"]
        assert out[1].error == "agent did not report this ticket"

    def test_a_garbled_summary_still_fails_everything(self) -> None:
        out = parse_ticket_distill_results("no summary here", ["1", "2"])

        assert [r.status for r in out] == ["failed", "failed"]
