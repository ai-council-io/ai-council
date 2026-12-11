"""An edge written into the graph is a fact from then on, so it takes the stronger predicate.

`MENTIONS` edges are derived from distilled notes, and both read queries return `m.via` —
which IS the note's FQN. So the edge is a durable, unfiltered projection of the note's
existence, and until 2026-08-24 the derivation filtered on `deleted_at` alone: a private or
unreviewed draft could materialise a permanent edge that anyone reading the project's ticket
links could see (AF-311).

## What actually leaked, stated at its real size

The FQN is opaque — no title, no body — and `get_knowledge` still refuses the entry itself. So
what escaped is the EXISTENCE of somebody else's unpublished work, not its content. Small, and
still exactly what the provisional layer exists to prevent: an unreviewed machine draft must
not become trusted structure.

## Why the fix is on the write and not the read

A reader can be filtered afterwards. An edge cannot: it is already there, and the two readers
of it have no identity to filter by — `TicketCodeLinksRequest` carries no `caller_user_id`.

## The correction this file also records

The first version of the comment above `_ADD_MENTIONS_CYPHER` argued the narrow predicate was
sufficient, on the grounds that "an edge is not the note". That was written before `via` was
measured, and the measurement reverses it. Kept here because the reasoning failed in a way
worth recognising: it was about the abstraction rather than about what the query returns.
"""

from __future__ import annotations

import re
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.ticket_links import (
    _ADD_MENTIONS_CYPHER,
    _LINKS_FOR_TICKETS_CYPHER,
    _PRUNE_MENTIONS_CYPHER,
    _TICKETS_FOR_ENTITIES_CYPHER,
    reconcile_ticket_mentions,
)


class TestBothHalvesCarryTheFullPredicate:
    @pytest.mark.parametrize(
        ("name", "cypher"),
        [("add", _ADD_MENTIONS_CYPHER), ("prune", _PRUNE_MENTIONS_CYPHER)],
    )
    def test_it_is_the_delivery_predicate(self, name: str, cypher: str) -> None:
        assert delivery_visibility_filter("k") in cypher, name

    def test_the_two_halves_justify_the_same_set(self) -> None:
        """The file's own invariant, and it has an incident behind it: an edge the add half
        would no longer create but the prune half still justifies survives forever, and the
        stored set stops equalling the derived one — which is the entire argument for storing
        it.

        Derived by extracting the justification clause from each constant rather than by
        asserting a string somebody typed twice.
        """
        def _justification(cypher: str) -> str:
            match = re.search(r"WHERE\s+(k\.is_draft.*?|k\.deleted_at.*?)\s+MATCH", cypher, re.S)
            assert match, f"no justification clause found in: {cypher[:120]}"
            return " ".join(match.group(1).split())

        assert _justification(_ADD_MENTIONS_CYPHER) == _justification(_PRUNE_MENTIONS_CYPHER)


class TestTheReadIsWhyTheWriteIsStrict:
    """Pinned so the next reader cannot repeat the reasoning that failed here."""

    @pytest.mark.parametrize(
        "cypher", [_LINKS_FOR_TICKETS_CYPHER, _TICKETS_FOR_ENTITIES_CYPHER],
    )
    def test_the_read_returns_the_notes_identity(self, cypher: str) -> None:
        assert "m.via AS via" in cypher

    @pytest.mark.parametrize(
        "cypher", [_LINKS_FOR_TICKETS_CYPHER, _TICKETS_FOR_ENTITIES_CYPHER],
    )
    def test_and_applies_no_predicate_of_its_own(self, cypher: str) -> None:
        """Not a defect to fix on this side — it is the reason the write side must be strict.
        These queries have no caller identity to filter by."""
        assert "k.is_draft" not in cypher
        assert "k.deleted_at" not in cypher


@pytest.mark.asyncio
async def test_the_sweep_binds_an_empty_identity_on_both_halves() -> None:
    """`$uid` unbound makes the draft term an error rather than a filter. Empty is the correct
    VALUE, not a missing one: with no identity the term admits published entries only, which
    is what a pass materialising public structure should derive from."""
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[])

    await reconcile_ticket_mentions(repo, "p-1")

    # Selected by what the query NEEDS, not by its name: a cypher carrying the draft term is
    # exactly the set that must bind `$uid`. Filtering on "MENTIONS" instead swept in
    # `_COUNT_MENTIONS_CYPHER`, which has no `k` alias and needs no identity — the test was
    # wrong, not the code, and the distinction is the point of this comment.
    bound = [
        call.kwargs
        for call in repo.query.await_args_list
        if call.args and "k.is_draft" in call.args[0]
    ]
    assert len(bound) == 2, (
        f"expected the add and prune halves to carry the draft term, saw {len(bound)}"
    )
    for kwargs in bound:
        assert kwargs.get("uid") == "", kwargs
