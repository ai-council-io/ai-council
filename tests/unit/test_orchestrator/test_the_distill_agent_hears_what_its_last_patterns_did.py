"""AF-146 — the distillation loop had a signal and no path back into the next prompt.

Measured 2026-08-19 on a CORRECTLY bound project: 20 distilled notes named no code at
all, and another 18 named patterns that resolved to nothing (`examplepay` — a subsystem
word dropped by the precision guard; `.*gitlab\\.example\\.com.*` — not code at all;
`northwind-dwh/airflow/...` — a path carrying a repository segment that is not in any FQN).

Every one of those facts was already computed. `linked_count=0` and the pattern warning
are returned to a MACHINE writer that does not read its own return value, and the
precision guard's rejection is logged inside graph-service where nobody looks. So the
next distillation of the same ticket repeated the same mistake, indefinitely: the signal
existed, the loop did not.

WHAT THIS CLOSES AND WHAT IT DOES NOT. The feedback now reaches the prompt. Whether the
share of unresolvable patterns actually FALLS is the item's second half and is not
measured here — it needs a live re-distillation on the host `agent-job-worker`, which is
the user's process to restart. Stated rather than implied, because "the loop is closed"
and "the loop works" are different claims and only the first is tested.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from grpclib import GRPCError, Status
from orchestrator_service.activities.ticket_source_poll import (
    _MAX_HINT_LOOKUP,
    TicketDistillItem,
    _hint_for_reason,
    _pattern_hints,
)


class TestWhatTheAgentIsTold:
    def test_patterns_that_matched_nothing_are_named_and_disowned(self) -> None:
        """The commonest repairable case. Dies on: no feedback at all."""
        hint = _hint_for_reason("no_match", ["examplepay", "payments_current"], {})
        assert "matched NOTHING" in hint
        assert "`examplepay`" in hint
        assert "search_code" in hint

    def test_a_pattern_that_matched_too_broadly_is_named_with_its_count(self) -> None:
        """`topic_word` needs a DIFFERENT correction from `no_match`, so it gets one.

        Collapsing the two into "your patterns did not work" would tell the agent to
        search harder in the case where searching is not the problem — the code was
        found, and too much of it.
        """
        hint = _hint_for_reason("topic_word", ["corefy", "dag"], {"corefy": 305, "dag": 12})
        assert "too broadly" in hint
        assert "`corefy`" in hint and "305" in hint
        assert "not the subsystem word" in hint

    def test_a_note_that_named_no_code_is_told_so_without_being_told_it_was_wrong(
        self,
    ) -> None:
        """A ticket may legitimately not be about code, and the hint says so.

        A flat "you failed to name code" would push the agent to invent patterns for a
        support ticket — manufacturing links is worse than having none.
        """
        hint = _hint_for_reason("no_patterns", [], {})
        assert "named no code at all" in hint
        assert "not about code that is the right answer" in hint

    def test_a_ticket_whose_patterns_already_resolved_is_told_nothing_at_all(self) -> None:
        """THE CONTROL THE ITEM ASKS FOR, and it is an assertion about EMPTINESS.

        «the control case — a ticket whose patterns resolved before as well — does not change
        the binding». The only way to guarantee that from here is to leave the prompt
        untouched: any sentence, including a complimentary one, changes the input the
        model sees, and a changed input has to be assumed to change the output. So the
        control is enforced by producing no text — not by producing reassuring text.
        """
        assert _hint_for_reason("linked", ["rag_service/curate.py"], {}) == ""

    def test_a_ticket_with_no_previous_distillation_is_told_nothing(self) -> None:
        """`not_distilled` — there is no previous run, so any sentence is about nothing.

        This is also the state of every ticket on a freshly bound source, so a hint here
        would greet each new binding with a complaint about work it has not done yet.
        """
        assert _hint_for_reason("not_distilled", [], {}) == ""

    def test_an_unknown_reason_is_silent_rather_than_guessed_at(self) -> None:
        """Anti-vacuity in the safe direction: a reason this code does not know about
        must not be handed a generic scolding invented on its behalf."""
        assert _hint_for_reason("something_new", ["x"], {"x": 3}) == ""


class TestTheLookup:
    @pytest.mark.asyncio
    async def test_only_tickets_with_something_to_correct_get_a_key(self) -> None:
        """The whole feature, at the seam: three tickets in, ONE hint out.

        Dies on: hinting everything (the healthy ticket's prompt would change) and on
        hinting nothing (the loop stays open).
        """

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                return SimpleNamespace(
                    json_payload=json.dumps({
                        "diagnosis": {
                            "10": {"reason": "no_match", "patterns": ["examplepay"]},
                            "11": {"reason": "linked", "patterns": ["curate.py"]},
                            "12": {"reason": "not_distilled", "patterns": []},
                        },
                    }),
                )

        items = [TicketDistillItem(external_id=str(n)) for n in (10, 11, 12)]
        hints = await _pattern_hints("p", items, _Stub())  # type: ignore[arg-type]
        assert list(hints) == ["10"]

    @pytest.mark.asyncio
    async def test_an_unreachable_graph_service_costs_the_hints_and_nothing_else(
        self,
    ) -> None:
        """Best-effort, deliberately: a hint improves a distillation, it does not gate
        one. Raising here would turn a derived nicety into a reason not to distil."""

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                raise GRPCError(Status.UNAVAILABLE, "graph-service is down")

        items = [TicketDistillItem(external_id="10")]
        assert await _pattern_hints("p", items, _Stub()) == {}  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_a_malformed_payload_yields_no_hints_rather_than_exploding(
        self,
    ) -> None:
        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                return SimpleNamespace(json_payload="{not json")

        items = [TicketDistillItem(external_id="10")]
        assert await _pattern_hints("p", items, _Stub()) == {}  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_nothing_to_distil_asks_nothing(self) -> None:
        """No RPC at all for an empty work list — the stub would raise if called."""
        assert await _pattern_hints("p", [], object()) == {}  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_the_lookup_is_bounded(self) -> None:
        """A pending re-arm can hand this 50 tickets and a batch adds more; the diagnosis
        costs a regex scan, so the ask is capped rather than however-many-there-are."""
        seen: list[int] = []

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                seen.append(len(list(request.external_ids)))  # type: ignore[attr-defined]
                return SimpleNamespace(json_payload="{}")

        items = [TicketDistillItem(external_id=str(n)) for n in range(500)]
        await _pattern_hints("p", items, _Stub())  # type: ignore[arg-type]
        assert seen == [_MAX_HINT_LOOKUP]


class TestTheWireAndThePrompt:
    def test_the_payload_carries_the_key_only_when_there_is_a_hint(self) -> None:
        """An older HOST worker reads `external_id`/`subject` by name, so an extra key is
        inert there — but a healthy ticket should not even carry one. This pins the
        omission, which is what keeps the pre-AF-146 payload byte-identical."""
        from orchestrator_service.workflows.ticket_source_poll import distill_payloads

        payloads = distill_payloads([
            TicketDistillItem(external_id="10", subject="a", pattern_hint="do better"),
            TicketDistillItem(external_id="11", subject="b"),
        ])
        assert payloads[0]["pattern_hint"] == "do better"
        assert "pattern_hint" not in payloads[1]

    def test_the_prompt_renders_the_hint_under_its_own_ticket(self) -> None:
        """The last hop. A hint computed and not rendered is this project's own
        'a computed signal must be rendered where it is read', one seam over."""
        from agent_job_worker.activities.ticket_distill import build_ticket_distill_prompt

        prompt = build_ticket_distill_prompt(
            project_id="p",
            provider="redmine",
            tickets=[
                {"external_id": "10", "subject": "broken dag", "pattern_hint": "PATTERNS DIED"},
                {"external_id": "11", "subject": "fine one"},
            ],
        )
        assert "PATTERNS DIED" in prompt
        # And the healthy ticket's line is untouched — no empty NOTE, no stray marker.
        after_eleven = prompt.split("external_id=11")[1]
        assert "NOTE:" not in after_eleven.split("\n\n")[0]
