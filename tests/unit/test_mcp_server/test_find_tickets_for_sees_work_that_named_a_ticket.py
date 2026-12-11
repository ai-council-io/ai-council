"""AF-160 — "in which ticket was X done?" must reach work that NAMED a ticket.

A merge request that says "closes #123" produces a knowledge entry about the CHANGE. It is
not the ticket's distilled note, so it carries neither `source=<provider>` nor the
`ticket_id=` slot, and `find_tickets_for`'s layers could not see it by construction:

    layer 0  :MENTIONS          ticket -> code, derived from a DISTILLED note
    layer 1  ticket subjects    text
    layer 2  distilled notes    tagged `source=<provider>`, keyed by `ticket_id=`
    layer 3  THIS              work tagged `ticket_ref=`, keyed by the ticket it named

Measured 2026-08-26 on the live base: 388 entries carry a merge-request work reference and
**0** of them reach a `:Ticket` by any edge; the control — 115 issue-derived entries — is
115 of 115 connected, so the instrument was alive and the subject genuinely absent.

WHAT THIS LAYER RETURNS ON THAT BASE TODAY, STATED HERE BECAUSE IT IS WHERE IT IS READ:
zero, and for a reason outside this layer. All 388 of those entries are PROVISIONAL (388 of
388, 0 ever promoted; control — 117 distilled notes, 0 provisional), and `list_knowledge`
withholds the provisional layer from agents by design (AM-6.1). So layer 3 answers for work
that has been REVIEWED and stays silent about work that has not — which is the guarantee
AM-6.1 exists to give, not a filter to route around. Passing `include_drafts=True` here
would hand an agent unreviewed machine output as trusted context, and that is a product
decision, not an implementer's.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS

#: Every tracker's `source=` tag, as the listing asks for them — read off the one provider
#: list, so a tracker added there is asked for here without this test restating it.
_EVERY_SOURCE_TAG = [f"source={key}" for key in sorted(TICKET_PROVIDER_KEYS)]

def _patch(client: MagicMock) -> tuple[object, object]:
    """Patch resolve_project + get_client on the tickets tool module."""
    return (
        patch("mcp_server.tools.tickets.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.tickets.get_client", return_value=client),
    )

_TICKETS = [
    {"external_id": "42", "subject": "Corefy payout reconciliation",
     "status": "Closed", "tracker": "Bug", "distill_state": "distilled",
     "url": "https://r/issues/42", "source_id": "redmine"},
    {"external_id": "7", "subject": "Something else entirely",
     "status": "New", "tracker": "Bug", "distill_state": "pending",
     "url": "https://r/issues/7", "source_id": "redmine"},
]


def _client(entries: list[dict[str, object]]) -> MagicMock:
    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={"tickets": _TICKETS})
    client.list_knowledge = AsyncMock(return_value={"entries": entries})
    return client


async def _search(client: MagicMock, query: str) -> str:
    from mcp_server.tools.tickets import find_tickets_for

    p1, p2 = _patch(client)
    with p1, p2:  # type: ignore[attr-defined]
        return await find_tickets_for(query=query, project="ai-council")


class TestTheJoinItself:
    @pytest.mark.asyncio
    async def test_work_that_named_a_ticket_surfaces_that_ticket(self) -> None:
        """THE SUBJECT. The query matches the ENTRY's title; the ticket's own subject does
        not contain a single query word, so nothing but the reference can carry it here."""
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/changelog/mr9",
                "title": "Rate limiting on the gateway",
                "type": "changelog",
                "tags": ["ticket_ref=42"],
            }]),
            "rate limiting",
        )
        assert 'ticket_id="42"' in result
        assert "work" in result.split('match="')[1].split('"')[0]
        assert "pid::knowledge/changelog/mr9" in result

    @pytest.mark.asyncio
    async def test_the_same_entry_without_the_tag_reaches_nothing(self) -> None:
        """THE CONTROL, and it is what makes the test above a measurement.

        Identical entry, identical query, tag removed. A version that credited every entry
        it fetched — or that had stopped reading tags at all — would pass the test above
        perfectly and fail here.
        """
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/changelog/mr9",
                "title": "Rate limiting on the gateway",
                "type": "changelog",
                "tags": [],
            }]),
            "rate limiting",
        )
        assert 'ticket_id="42"' not in result

    @pytest.mark.asyncio
    async def test_a_ticket_matched_by_both_its_subject_and_by_work_says_so(self) -> None:
        """The layers compose rather than shadowing each other."""
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/changelog/mr9",
                "title": "Corefy payout reconciliation rewrite",
                "type": "changelog",
                "tags": ["ticket_ref=42"],
            }]),
            "Corefy payout",
        )
        assert 'match="ticket+work"' in result

    @pytest.mark.asyncio
    async def test_one_merge_request_may_answer_several_tickets(self) -> None:
        """`ticket_refs_from_tags` is plural on purpose — a release branch closes a batch."""
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/changelog/mr9",
                "title": "Rate limiting on the gateway",
                "type": "changelog",
                "tags": ["ticket_ref=42", "ticket_ref=7"],
            }]),
            "rate limiting",
        )
        assert 'ticket_id="42"' in result
        assert 'ticket_id="7"' in result


class TestWhatLayerThreeMustNotDo:
    @pytest.mark.asyncio
    async def test_a_ticket_note_is_still_read_as_the_ticket_s_own(self) -> None:
        """`ticket_id=` keeps its meaning. If the two vocabularies bled, a distilled note
        would be reported as WORK that mentioned its own ticket — a second, independent
        witness invented out of the one that already exists."""
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/note/aaa",
                "title": "Ticket #42: Corefy payout reconciliation",
                "type": "note",
                "tags": ["source=redmine", "ticket_id=42"],
            }]),
            "Corefy payout",
        )
        assert "work" not in result.split('match="')[1].split('"')[0]
        assert "<work_reference" not in result

    @pytest.mark.asyncio
    async def test_a_reference_to_a_ticket_outside_the_scan_invents_no_row(self) -> None:
        """The row's subject, status and url come from the scanned ticket. A reference to a
        ticket nobody fetched has none of them, and a row built from blanks would print an
        empty result that reads exactly like a real one."""
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/changelog/mr9",
                "title": "Rate limiting on the gateway",
                "type": "changelog",
                "tags": ["ticket_ref=999"],
            }]),
            "rate limiting",
        )
        assert 'ticket_id="999"' not in result

    @pytest.mark.asyncio
    async def test_the_work_reference_renders_as_its_own_element(self) -> None:
        """Not a second `<knowledge>`: "a note ABOUT this ticket" and "work that NAMED this
        ticket" are different claims, and a reader who cannot tell them apart will cite the
        weaker one as the stronger."""
        result = await _search(
            _client([{
                "fqn": "pid::knowledge/changelog/mr9",
                "title": "Rate limiting on the gateway",
                "type": "changelog",
                "tags": ["ticket_ref=42"],
            }]),
            "rate limiting",
        )
        assert "<work_reference " in result
        assert "<knowledge " not in result


class TestTheReadItAsks:
    @pytest.mark.asyncio
    async def test_both_vocabularies_travel_in_one_listing_call(self) -> None:
        """One read, not two: the tag filter is ANY-of, so the distillation's `source=` tag
        and every scanned ticket's `ticket_ref=` go together. The reference tags are bounded
        by the tickets already scanned, so this adds no cut the response does not already
        declare through `scanned_tickets`."""
        client = _client([])
        await _search(client, "rate limiting")
        client.list_knowledge.assert_awaited_once_with(
            "pid",
            tags=[*_EVERY_SOURCE_TAG, "ticket_ref=42", "ticket_ref=7"],
            limit=200,
        )
