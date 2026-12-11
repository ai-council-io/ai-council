"""AF-148 — a ticket binding that points at the wrong repositories must say so.

A source is bound to a project by hand. Nothing checks that the tickets and the code are
about the same system, and when they are not the failure is completely silent: every
ticket syncs, every ticket distils, the poll status reads `OK`, and not one distilled note
reaches a line of code. Measured on the live stand 2026-08-24 — project `a9000000` held
102 tickets against `git_test`/`git_test2` repositories, and 102 of 102 notes linked to
nothing.

WHY THE ITEM'S OWN CRITERION IS NOT WHAT IS TESTED HERE. AF-148 asks that
`AddProjectTicketSource` "check the share of resolved patterns after the first
distillation". That handler only writes a row: at the moment a source is bound no
distillation has happened and none can have, so the check cannot live there. It lives in
the sweep instead, immediately after the `MENTIONS` reconcile — the first point at which
the evidence exists AND is settled.

AND THE MEASUREMENT IS NOT NEW. `GetTicketCodeLinks(diagnose=True)` already classifies
every link-less ticket into four reasons, and one of them is literally this item's subject:
`no_match` is documented as "the ticket source is bound to a project whose repositories do
not contain this code". So what was missing was never the measurement — it was a TRIGGER
and an ADDRESSEE. The diagnosis answered only when a person asked about one ticket, and
nobody asks.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from grpclib import GRPCError, Status
from orchestrator_service.activities.ticket_source_poll import (
    CODE_MISMATCH_STATUS,
    TicketSourceToPoll,
    _check_code_resolution,
    _ResolutionVerdict,
    _tally_reasons,
)


def _diagnosis(**reasons: int) -> dict[str, dict[str, str]]:
    """A diagnosis payload holding `n` tickets of each named reason."""
    out: dict[str, dict[str, str]] = {}
    ticket = 0
    for reason, count in reasons.items():
        for _ in range(count):
            ticket += 1
            out[str(ticket)] = {"reason": reason}
    return out


class TestThePredicate:
    """`linked == 0 AND no_match > 0`, and both halves are load-bearing."""

    def test_a_source_whose_tickets_reach_no_code_at_all_is_flagged(self) -> None:
        """The subject. Dies on: no check at all."""
        verdict = _tally_reasons(_diagnosis(no_match=12))
        assert verdict.mismatched
        assert "12 of 12" in verdict.message()

    def test_a_correctly_bound_source_is_not_flagged_though_it_has_no_match_tickets(
        self,
    ) -> None:
        """THE CONTROL THE ITEM ASKS FOR, and it is not hypothetical.

        Measured on the live stand 2026-08-24, project `a5000000` (northwind-dwh, code
        present): 65 tickets linked, 38 not, and 18 of those 38 were `no_match` —
        patterns that were ClickHouse table names, host names, domain words.

        So a HEALTHY source has `no_match` tickets. "Warn whenever a pattern resolves to
        nothing" would have fired on the correctly bound project, and a warning that fires
        on correct work is a warning somebody switches off. `linked` is the half that
        discriminates; this test is the reason it is in the predicate.
        """
        verdict = _tally_reasons(_diagnosis(linked=65, no_match=18, no_patterns=20))
        assert not verdict.mismatched

    def test_one_linked_ticket_is_enough_to_clear_the_source(self) -> None:
        """The boundary of the control above, so the rule is pinned rather than the data.

        Evidence that the code IS reachable from this source is what the check is looking
        for, and one instance of it is evidence. A threshold ("at least 10% linked")
        would be a number nobody could defend and would drift with corpus size.
        """
        assert not _tally_reasons(_diagnosis(linked=1, no_match=99)).mismatched

    def test_patterns_that_matched_too_much_are_not_evidence_of_a_wrong_binding(
        self,
    ) -> None:
        """`topic_word` PROVES the code is here — it matched more than the guard allows.

        Counting it as a mismatch would invert the signal: the loudest possible evidence
        that the repositories are right would be reported as evidence they are wrong.
        """
        assert not _tally_reasons(_diagnosis(topic_word=30)).mismatched

    def test_tickets_that_are_simply_not_about_code_are_not_evidence(self) -> None:
        """`no_patterns` — the note named no code. A support ticket, a process question.

        The binding is not implicated: nothing was ever claimed about code.
        """
        assert not _tally_reasons(_diagnosis(no_patterns=40)).mismatched

    def test_a_source_that_has_not_distilled_yet_is_not_accused(self) -> None:
        """`not_distilled` is absence of evidence, and this is the false alarm that matters.

        Every source is in this state between being bound and its first distillation. A
        check that fired here would greet every new binding with a warning — the shape
        that teaches an operator the signal is noise before it has ever been right once.
        """
        assert not _tally_reasons(_diagnosis(not_distilled=50)).mismatched

    def test_the_verdict_counts_what_it_saw_rather_than_asserting_totals(self) -> None:
        """Anti-vacuity: the tally must actually read the reasons, not return a constant."""
        verdict = _tally_reasons(
            _diagnosis(linked=2, no_match=3, topic_word=1, no_patterns=1, not_distilled=1),
        )
        assert (verdict.sampled, verdict.linked, verdict.no_match) == (8, 2, 3)
        assert (verdict.topic_word, verdict.no_patterns, verdict.not_distilled) == (1, 1, 1)


class TestWhatTheOperatorReads:
    def test_the_message_names_the_count_the_sample_and_the_action(self) -> None:
        """A status a person reads at 2am names what broke and who fixes it.

        The sample size is in the text deliberately: `50 of 50` and `102 of 102` are
        different claims, and the first must not be readable as the second.
        """
        message = _ResolutionVerdict(sampled=50, no_match=50).message()
        assert "50 of 50" in message
        assert "repositories" in message
        assert "bind the source to another one" in message


class _Records:
    """state-service's ``ListTicketRecords`` for one source: status filter and limit, as
    ``StateRepository.list_ticket_records`` applies them (pinned on PostgreSQL in
    ``tests/integration/test_a_ticket_source_is_read_by_slices_postgres.py``)."""

    def __init__(self, records: list[SimpleNamespace], *, error: Exception | None = None) -> None:
        self._records = records
        self._error = error
        self.asked: list[object] = []

    async def list_ticket_records(self, request: object) -> object:
        self.asked.append(request)
        if self._error is not None:
            raise self._error
        rows = [
            r for r in self._records
            if not request.distill_status or r.distill_status == request.distill_status  # type: ignore[attr-defined]
        ]
        if request.limit:  # type: ignore[attr-defined]
            rows = rows[: request.limit]  # type: ignore[attr-defined]
        return SimpleNamespace(records=rows)


_SOURCE = TicketSourceToPoll(
    source_id="s1", project_id="p", owner_id="u1", provider="redmine",
    base_url="http://redmine", project_identifier="corefy",
)


class TestTheCheckItself:
    @pytest.mark.asyncio
    async def test_it_asks_only_about_tickets_that_actually_distilled(self) -> None:
        """A `pending` ticket has no note, so asking about it buys a `not_distilled` row
        and a wasted regex scan. The sample is the distilled records, nothing else — and
        it is asked of state-service as that slice, not filtered out of the whole source."""
        captured: list[list[str]] = []

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                captured.append(list(request.external_ids))  # type: ignore[attr-defined]
                return SimpleNamespace(
                    json_payload=json.dumps({"diagnosis": _diagnosis(no_match=1)}),
                )

        state = _Records([
            SimpleNamespace(external_id="10", distill_status="distilled"),
            SimpleNamespace(external_id="11", distill_status="pending"),
            SimpleNamespace(external_id="12", distill_status="failed"),
        ])
        verdict = await _check_code_resolution(_SOURCE, state, _Stub())  # type: ignore[arg-type]
        assert captured == [["10"]]
        assert [r.distill_status for r in state.asked] == ["distilled"]  # type: ignore[attr-defined]
        assert verdict is not None

    @pytest.mark.asyncio
    async def test_nothing_distilled_yet_returns_none_rather_than_a_clean_bill(
        self,
    ) -> None:
        """`None` means "not asked", and the caller must not read it as "fine".

        This is the same distinction the curation report draws between an empty axis and
        an unread one: a source mid-first-sweep has not been checked, and stamping it OK
        would be a claim nobody made.
        """
        state = _Records([SimpleNamespace(external_id="10", distill_status="pending")])
        assert await _check_code_resolution(_SOURCE, state, object()) is None  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_an_unreachable_graph_service_returns_none_and_does_not_raise(
        self,
    ) -> None:
        """Best-effort, for the reason its neighbour `_reconcile_ticket_mentions` is: a
        derived signal that cannot be refreshed must not sink the sync that produced the
        tickets. The next sweep asks again."""

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                raise GRPCError(Status.UNAVAILABLE, "graph-service is down")

        state = _Records([SimpleNamespace(external_id="10", distill_status="distilled")])
        assert await _check_code_resolution(_SOURCE, state, _Stub()) is None  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_an_unreadable_sample_returns_none_and_does_not_raise(self) -> None:
        """The same best-effort for the state read that picks the sample."""
        state = _Records([], error=GRPCError(Status.UNAVAILABLE, "state-service is down"))
        assert await _check_code_resolution(_SOURCE, state, object()) is None  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_a_malformed_payload_returns_none_rather_than_exploding(self) -> None:
        """A real server answering with something unparseable. Narrow on purpose: a
        `TypeError` from our own code stays loud, because that is a defect and not a
        degradation."""

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                return SimpleNamespace(json_payload="{not json")

        state = _Records([SimpleNamespace(external_id="10", distill_status="distilled")])
        assert await _check_code_resolution(_SOURCE, state, _Stub()) is None  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_the_sample_is_bounded_and_the_bound_is_visible_in_the_verdict(
        self,
    ) -> None:
        """The cap is never silent: `sampled` carries it into the message, so `50 of 50`
        cannot be mistaken for a statement about all 400 tickets."""
        seen: list[int] = []

        class _Stub:
            async def get_ticket_code_links(self, request: object) -> object:
                ids = list(request.external_ids)  # type: ignore[attr-defined]
                seen.append(len(ids))
                return SimpleNamespace(
                    json_payload=json.dumps(
                        {"diagnosis": {i: {"reason": "no_match"} for i in ids}},
                    ),
                )

        state = _Records([
            SimpleNamespace(external_id=str(n), distill_status="distilled")
            for n in range(400)
        ])
        verdict = await _check_code_resolution(_SOURCE, state, _Stub())  # type: ignore[arg-type]
        assert seen == [50]
        assert verdict is not None
        assert "50 of 50" in verdict.message()


class TestTheStatusItReaches:
    def test_the_status_value_is_its_own_state_not_an_error(self) -> None:
        """`CODE_MISMATCH` sits beside OK/PARTIAL/UNREACHABLE rather than among them.

        The sync WORKED — credential fine, tickets arrived, notes written. Calling it a
        failure would send the operator to check a connection that is healthy, which is
        the "Next step names the wrong owner" trap this project already paid for once.
        """
        assert CODE_MISMATCH_STATUS == "CODE_MISMATCH"
        assert CODE_MISMATCH_STATUS not in {"OK", "PARTIAL", "UNREACHABLE", "FAILED"}
