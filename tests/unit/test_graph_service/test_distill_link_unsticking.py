"""A distilled note is the note of ONE ticket, and the sweep that asserts it says so (AF-147).

Tickets 10599 and 10622 shared an entry on the live base. That was not a leftover from
a bad write months ago: ``reconcile_ticket_mentions`` RE-ASSERTED the second
``DISTILLED_FROM`` edge on every sweep, so the contradiction was actively maintained by
the machine that was supposed to keep the projection true.

Which edge survives is decided by the note's own ``ticket_id=`` tag — the same
structured field ``align_source_title`` trusts over the number in the title, and for the
same reason: both came from a model, but only one of them is a field the rest of the
system indexes and filters on.

The case that must answer differently is a note whose tag names none of the tickets it
points at. "I cannot tell which of these is right" and "they are all wrong" are
different answers, and guessing would delete the surviving half of a pair whose other
half is already gone.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from graph_service.domain.ticket_links import (
    prune_contradictory_distill_links,
    reconcile_ticket_mentions,
)
from graph_service.repository import Neo4jRepository


def _as_repo(fake: object) -> Neo4jRepository:
    """The fake, handed over as the repository it stands in for.

    One cast in one place rather than a `type: ignore` on every call: the fake
    implements the handful of methods these functions use, and pyright cannot learn
    that from a duck.
    """
    return cast("Neo4jRepository", fake)



class _Repo:
    def __init__(self, shared: list[dict[str, Any]] | None = None) -> None:
        self.shared = shared or []
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: object) -> list[dict[str, Any]]:
        self.queries.append((cypher, dict(params)))
        if "WHERE size(tickets) > 1" in cypher:
            return self.shared
        if "DELETE d" in cypher:
            return [{"removed": 1}]
        return []

    def deletions(self) -> list[dict[str, Any]]:
        return [
            params for cypher, params in self.queries if "DELETE d" in cypher
        ]


def _shared(fqn: str, tickets: list[str], tags: list[str]) -> dict[str, Any]:
    return {"fqn": fqn, "tags": json.dumps(tags), "tickets": tickets}


@pytest.mark.asyncio
class TestPruning:
    async def test_the_tag_decides_which_ticket_keeps_the_note(self) -> None:
        repo = _Repo([_shared("note-1", ["10599", "10622"], ["ticket_id=10622"])])

        dropped = await prune_contradictory_distill_links(_as_repo(repo), "p")

        assert dropped == [{
            "knowledge_fqn": "note-1",
            "dropped_ticket": "10599",
            "kept_ticket": "10622",
        }]
        assert repo.deletions() == [{"pid": "p", "kfqn": "note-1", "eid": "10599"}]

    async def test_a_note_whose_tag_names_neither_is_left_alone(self) -> None:
        """The control case. Deleting on a guess destroys what is left of the pair."""
        repo = _Repo([_shared("note-1", ["10599", "10622"], ["ticket_id=99999"])])

        dropped = await prune_contradictory_distill_links(_as_repo(repo), "p")

        assert dropped == []
        assert repo.deletions() == []

    async def test_a_note_with_no_ticket_tag_is_left_alone(self) -> None:
        repo = _Repo([_shared("note-1", ["10599", "10622"], ["source=redmine"])])

        assert await prune_contradictory_distill_links(_as_repo(repo), "p") == []
        assert repo.deletions() == []

    async def test_an_assembly_keeps_every_edge_its_tags_name(self) -> None:
        """Found live 2026-08-20, before it could run on the real base.

        Several `DISTILLED_FROM` edges are LEGITIMATE on an entry the curator assembled
        out of several ticket notes — the union of tags says so. Reading one "owner" off
        the first tag would have deleted 61 true edges off the entry carrying 62.
        """
        repo = _Repo([_shared(
            "assembly", ["10415", "10025", "8791"],
            ["ticket_id=10415", "ticket_id=10025", "ticket_id=8791"],
        )])

        assert await prune_contradictory_distill_links(_as_repo(repo), "p") == []
        assert repo.deletions() == []

    async def test_an_assembly_still_drops_an_edge_its_tags_do_not_name(self) -> None:
        """The control case: absorbing tickets does not license every edge."""
        repo = _Repo([_shared(
            "assembly", ["10415", "10025", "99999"],
            ["ticket_id=10415", "ticket_id=10025"],
        )])

        dropped = await prune_contradictory_distill_links(_as_repo(repo), "p")

        assert [d["dropped_ticket"] for d in dropped] == ["99999"]

    async def test_a_healthy_base_deletes_nothing(self) -> None:
        assert await prune_contradictory_distill_links(_as_repo(_Repo()), "p") == []

    async def test_three_tickets_keep_one_and_drop_the_rest(self) -> None:
        repo = _Repo([_shared("note-1", ["1", "2", "3"], ["ticket_id=2"])])

        dropped = await prune_contradictory_distill_links(_as_repo(repo), "p")

        assert [d["dropped_ticket"] for d in dropped] == ["1", "3"]

    async def test_unparseable_tags_do_not_crash_the_sweep(self) -> None:
        repo = _Repo([{"fqn": "n", "tags": "not json", "tickets": ["1", "2"]}])

        assert await prune_contradictory_distill_links(_as_repo(repo), "p") == []


@pytest.mark.asyncio
class TestItRunsBeforeTheMentionsAreDerived:
    async def test_the_prune_precedes_the_add(self) -> None:
        """Every `:MENTIONS` edge is derived from a `DISTILLED_FROM` edge.

        Reconciling first would project the contradiction onto the code links as well,
        and the next pass would find them consistent with the bad evidence.
        """
        repo = _Repo([_shared("note-1", ["10599", "10622"], ["ticket_id=10622"])])

        result = await reconcile_ticket_mentions(_as_repo(repo), "p")

        order = [
            "prune_distill" if "DELETE d" in cypher
            else "add" if "MERGE (t)-[m:MENTIONS" in cypher
            else "other"
            for cypher, _ in repo.queries
        ]
        assert order.index("prune_distill") < order.index("add")
        assert result["distill_links_unstuck"], (
            "a ticket whose knowledge just vanished has to be visible in the result, "
            "not only in a log line"
        )
