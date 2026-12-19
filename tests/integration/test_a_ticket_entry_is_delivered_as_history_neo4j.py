"""On a real Neo4j: an entry distilled from a ticket reaches its reader as history (R-KR-47, KC-2.22).

A note the ticket distillation wrote records what was done for a ticket on a date. Delivered like
any other entry it reads as a description of the code now — the class of error the knowledge-currency
program exists for: what was true then taken for what is true today. So every delivery names it as
history beside the entry: the ticket's number and its date.

The producer is `claim_delivery`, the one place that says what a reader is told beside an entry, on
both of its roads: `deliver` (the Read/Edit hook and the brief) and `with_claims` (`get_knowledge`
and `list_knowledge`).

WHAT TURNS THESE RED: a distilled entry delivered with nothing beside it; the number read from the
first of several tickets; an entry a person wrote named history; a ticket of another project named;
a road that does not attach it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import visibility
from graph_service.domain.claim_delivery import deliver, with_claims
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.domain.tickets import get_ticket_detail
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-47")]

PID = "p-ticket-history"
OTHER = "p-elsewhere"


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _ticket(repo: Neo4jRepository, number: str, *, updated_on: str = "", pid: str = PID) -> str:
    fqn = f"{pid}::ticket/s1/{number}"
    await repo.query(
        "CREATE (t:Ticket:Entity {fqn: $f, project_id: $pid, source_id: 's1', external_id: $n, "
        "url: 'https://tracker/issues/' + $n}) "
        "SET t.updated_on = CASE WHEN $u = '' THEN null ELSE datetime($u) END",
        f=fqn, pid=pid, n=number, u=updated_on,
    )
    return fqn


async def _entry(
    repo: Neo4jRepository, name: str, *, source: str = SOURCE_DISTILL, title: str = "",
    tags: str = "[]", distilled_from: tuple[str, ...] = (),
) -> dict[str, Any]:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.query(
        "CREATE (:KnowledgeEntry:Entity {fqn: $f, project_id: $pid, title: $t, type: 'note', "
        "content: 'body', content_hash: 'h1', tags: $tags, provenance_source: $s, "
        "created_at: '2026-09-20T08:00:00+00:00'})",
        f=fqn, pid=PID, t=title or name, tags=tags, s=source,
    )
    for ticket in distilled_from:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (t:Ticket {fqn: $t}) MERGE (k)-[:DISTILLED_FROM]->(t)",
            k=fqn, t=ticket,
        )
    return {"fqn": fqn, "title": title or name}


async def _delivered(repo: Neo4jRepository, *entries: dict[str, Any]) -> dict[str, dict[str, Any]]:
    delivery = await deliver(repo, list(entries), project_id=PID, line=visibility.NO_LINE, apply_branch_scope=True)
    return {str(e["fqn"]): e for e in delivery.entries}


async def test_a_distilled_entry_is_delivered_with_its_ticket_and_date(graph: Neo4jRepository) -> None:
    ticket = await _ticket(graph, "4412", updated_on="2026-09-14T10:30:00Z")
    entry = await _entry(graph, "fix", distilled_from=(ticket,))

    got = (await _delivered(graph, entry))[entry["fqn"]]

    assert got["history"] == {
        "tickets": [{"number": "4412", "url": "https://tracker/issues/4412", "date": "2026-09-14"}],
        "written_at": "2026-09-20",
    }


async def test_history_distinguishes_a_newer_ticket_and_another_primary_note(graph: Neo4jRepository) -> None:
    ticket = await _ticket(graph, "50085", updated_on="2026-11-26T14:02:18Z")
    old = await _entry(graph, "old", distilled_from=(ticket,))
    current = await _entry(graph, "primary", distilled_from=(ticket,))
    await graph.query(
        "MATCH (t:Ticket {fqn: $t}), (k:KnowledgeEntry {fqn: $k}) "
        "SET t.status = 'Closed', t.knowledge_fqn = k.fqn, t.distill_state = 'distilled', "
        "k.updated_at = datetime('2026-11-26T14:16:19Z')",
        t=ticket, k=current["fqn"],
    )
    got = await _delivered(graph, old, current)
    previous = got[old["fqn"]]["history"]["tickets"][0]
    primary = got[current["fqn"]]["history"]["tickets"][0]
    assert previous["status"] == primary["status"] == "Closed"
    assert previous["secondary"] and previous["ticket_newer"]
    assert not primary.get("secondary") and not primary.get("ticket_newer")
    assert got[current["fqn"]]["history"]["written_at"] == "2026-11-26"


async def test_a_proposed_tag_on_a_closed_ticket_is_visible_even_on_a_later_note(graph: Neo4jRepository) -> None:
    ticket = await _ticket(graph, "50168", updated_on="2026-09-10T00:00:00Z")
    old = await _entry(graph, "proposal", tags='["state=proposed"]', distilled_from=(ticket,))
    done = await _entry(graph, "done", tags='["state=done"]', distilled_from=(ticket,))
    await graph.query(
        "MATCH (t:Ticket {fqn: $t}) SET t.status = 'Closed as not planned', t.status_is_closed = 'true'",
        t=ticket,
    )
    got = await _delivered(graph, old, done)
    proposal = got[old["fqn"]]["history"]["tickets"][0]
    assert proposal["closed_with_proposed_tag"] and not proposal.get("ticket_newer")
    assert not got[done["fqn"]]["history"]["tickets"][0].get("closed_with_proposed_tag")


async def test_an_entry_a_person_wrote_carries_no_history(graph: Neo4jRepository) -> None:
    """Control: history is what a ticket's distillation wrote, not every entry."""
    entry = await _entry(graph, "design", source="session")

    got = (await _delivered(graph, entry))[entry["fqn"]]

    assert "history" not in got


async def test_editing_a_duplicate_cannot_displace_the_visible_primary_note(graph: Neo4jRepository) -> None:
    ticket = await _ticket(graph, "50085")
    other = await _entry(graph, "duplicate", distilled_from=(ticket,))
    primary = await _entry(graph, "primary", distilled_from=(ticket,))
    await graph.query(
        "MATCH (t:Ticket {fqn: $t}), (k:KnowledgeEntry)-[:DISTILLED_FROM]->(t) "
        "SET t.knowledge_fqn = $primary, k.updated_at = "
        "CASE WHEN k.fqn = $primary THEN '2026-10-10' ELSE '2026-11-26' END",
        t=ticket, primary=primary["fqn"],
    )
    detail = await get_ticket_detail(graph, PID, "50085")
    assert detail["ticket"]["knowledge_fqn"] == primary["fqn"]
    await graph.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.deleted_at = datetime()", k=primary["fqn"])
    visible = await get_ticket_detail(graph, PID, "50085")
    assert visible["ticket"]["knowledge_fqn"] == other["fqn"]


async def test_a_ticket_note_with_no_edge_names_the_number_its_title_and_tag_agree_on(
    graph: Neo4jRepository,
) -> None:
    """A note the reconciler stamped without an edge (`stamp_unlinked_ticket_notes`): the number is
    read the way the stamp read it; the date of a ticket not reached is not known."""
    entry = await _entry(graph, "unlinked", title="Ticket #77: the import job", tags='["ticket_id=77"]')

    got = (await _delivered(graph, entry))[entry["fqn"]]

    assert got["history"]["tickets"] == [{"number": "77", "url": "", "date": ""}]


async def test_an_assembly_names_each_of_its_tickets_and_no_ticket_of_another_project(
    graph: Neo4jRepository,
) -> None:
    first = await _ticket(graph, "10", updated_on="2026-08-01T00:00:00Z")
    second = await _ticket(graph, "12", updated_on="2026-08-03T00:00:00Z")
    foreign = await _ticket(graph, "99", pid=OTHER)
    entry = await _entry(graph, "assembly", distilled_from=(second, first, foreign))

    got = (await _delivered(graph, entry))[entry["fqn"]]

    assert [t["number"] for t in got["history"]["tickets"]] == ["10", "12"]


async def test_the_reads_that_name_entries_carry_it_too(graph: Neo4jRepository) -> None:
    """`get_knowledge` and `list_knowledge` take `with_claims`, not `deliver`."""
    ticket = await _ticket(graph, "5", updated_on="2026-07-07T00:00:00Z")
    distilled = await _entry(graph, "named", distilled_from=(ticket,))
    written = await _entry(graph, "written", source="session")

    got = {
        str(e["fqn"]): e for e in await with_claims(
            graph, [distilled, written], project_id=PID, line=visibility.NO_LINE, apply_branch_scope=True,
            keep_archived=True,
        )
    }

    assert got[distilled["fqn"]]["history"]["tickets"][0]["number"] == "5"
    assert "history" not in got[written["fqn"]]
