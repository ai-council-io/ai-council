"""The distillation prompt carries the lifecycle verdict, and names its source (ADR-112).

The prompt already tells the agent to judge "DONE or only PROPOSED" from the ticket's
`status`. That instruction is the defect this closes: a status NAME means whatever the
installation decided it means, so the agent was guessing — and two guesses are systematically
wrong. A REJECTED ticket is closed, so it reads as done and the note records a feature nobody
built; a ticket awaiting acceptance is open, so shipped work is filed as pending.

Two things are pinned here, and the second is why the line is worth its characters:

1. the verdict reaches the prompt at all;
2. a verdict the OPERATOR decided and a verdict derived from the tracker's own bit do not
   read alike. A default presented in the same words as a decision is the shape this project
   keeps paying for — the omitted convention rendered as a delivered one, the unmeasured row
   rendered as a healthy zero.
"""

from __future__ import annotations

from typing import Any

from agent_job_worker.activities.ticket_distill import build_ticket_distill_prompt


def _prompt(*tickets: dict[str, Any]) -> str:
    return build_ticket_distill_prompt(
        project_id="pid", provider="redmine", tickets=list(tickets),
    )


class TestWhatTheAgentIsTold:
    def test_a_verdict_the_operator_decided_is_stated_as_theirs(self) -> None:
        out = _prompt(
            {
                "external_id": "10704",
                "subject": "Add a DAG",
                "lifecycle": "rejected",
                "lifecycle_decided_by": "mapping",
            },
        )

        assert "STANDS: rejected" in out
        assert "this project's own status mapping" in out

    def test_a_verdict_from_the_tracker_alone_says_what_it_cannot_see(self) -> None:
        """The load-bearing half. "done" from `is_closed` and "done" from the operator's
        classification are different claims, and only one of them survives a rejected
        ticket — so the weaker one arrives carrying its own limits."""
        out = _prompt(
            {
                "external_id": "10705",
                "subject": "Fix the poll",
                "lifecycle": "done",
                "lifecycle_decided_by": "tracker",
            },
        )

        assert "STANDS: done" in out
        assert "cannot tell DONE from REJECTED" in out
        assert "this project's own status mapping" not in out

    def test_a_verdict_the_trackers_close_reason_gave_is_stated_as_the_trackers(self) -> None:
        """ADR-173. GitHub closes an issue as not planned or duplicate: the tracker's own
        record, stronger than the bit and weaker than the operator's mapping — and it must
        not read as either."""
        out = build_ticket_distill_prompt(
            project_id="pid", provider="github", tickets=[{
                "external_id": "4711",
                "subject": "SAML: support encrypted assertions",
                "lifecycle": "rejected",
                "lifecycle_decided_by": "tracker_reason",
            }],
        )

        assert "STANDS: rejected" in out
        assert "record of how the ticket was closed" in out
        assert "cannot tell DONE from REJECTED" not in out
        assert "this project's own status mapping" not in out
        assert "source=github" in out, "the note is tagged with the ticket's own tracker"

    def test_a_ticket_nothing_could_decide_gets_no_line(self) -> None:
        """A ticket whose status id the tracker never reported. Printing "open" for it
        would hand the agent an unmeasured row as a fact — and `is_closed` is False on
        every such row, so the wrong answer would look like the common one."""
        out = _prompt(
            {
                "external_id": "10706",
                "subject": "Old ticket",
                "lifecycle": "",
                "lifecycle_decided_by": "unknown",
            },
        )

        assert "STANDS:" not in out
        assert "external_id=10706" in out, "the ticket is still queued"

    def test_a_queue_of_several_carries_one_verdict_each(self) -> None:
        out = _prompt(
            {"external_id": "1", "subject": "a", "lifecycle": "done",
             "lifecycle_decided_by": "mapping"},
            {"external_id": "2", "subject": "b", "lifecycle": "awaiting_acceptance",
             "lifecycle_decided_by": "mapping"},
        )

        assert out.count("STANDS:") == 2
        assert "STANDS: awaiting_acceptance" in out


class TestWhatDoesNotChange:
    def test_a_payload_from_an_older_orchestrator_is_unchanged(self) -> None:
        """THE CONTROL. The field is absent from every dispatch an orchestrator that
        predates it produced, and those keep arriving until the stack is redeployed. The
        prompt must be exactly what it was, not "open" and not an empty STANDS line."""
        out = _prompt({"external_id": "9", "subject": "legacy"})

        assert "STANDS" not in out
        assert "  - external_id=9: legacy" in out

    def test_the_verdict_does_not_displace_the_pattern_hint(self) -> None:
        """Both are judgements about one queued ticket and both are per-ticket lines;
        a reader must get both, in a fixed order, rather than whichever was added last."""
        out = _prompt(
            {
                "external_id": "3",
                "subject": "c",
                "lifecycle": "done",
                "lifecycle_decided_by": "mapping",
                "pattern_hint": "its patterns matched nothing last time",
            },
        )

        assert "STANDS: done" in out
        assert "NOTE: its patterns matched nothing last time" in out
        assert out.index("STANDS: done") < out.index("NOTE: its patterns")
