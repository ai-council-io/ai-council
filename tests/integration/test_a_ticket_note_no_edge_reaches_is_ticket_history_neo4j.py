"""On a real Neo4j: a ticket note no `DISTILLED_FROM` edge reaches is still named ticket history.

The ticket reconciler stamps `provenance_source = distill` along the `DISTILLED_FROM` edge, and
knowledge review leaves entries carrying it alone (R-KR-46). Measured 2026-10-07 on the dev stand:
96 entries titled `Ticket #<id>: …`, with that id as their one `ticket_id=` tag and the ticket in
their project, had no edge — so they were reviewed against today's code as if a person had written
them about it.

The reconciler now claims such a note only when its title and its tags name ONE ticket, the same
one, and that ticket exists in the note's project. Each way of failing that is a control here: an
assembly with two ticket tags, a title naming another number, a ticket that is not there, a ticket
of the same number in another project.

WHAT TURNS THESE RED: the reconciler not reading notes without an edge; reading the first of
several ticket tags; trusting the title or the tag alone; matching the ticket outside the project.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import SweepClaimReviewsRequest
from graph_service.domain import repo_roots
from graph_service.domain.claim_reviews import CAUSE_TICKET_HISTORY, REASON_CODE_CHANGED
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.domain.ticket_links import reconcile_ticket_mentions
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRIES_STORED_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-46")]

PID = "p-history"
OTHER = "p-other"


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


async def _ticket(repo: Neo4jRepository, pid: str, external_id: str) -> str:
    fqn = f"{pid}::ticket/{external_id}"
    await repo.query(
        "CREATE (:Ticket {fqn: $f, project_id: $pid, external_id: $id, url: $url})",
        f=fqn, pid=pid, id=external_id, url=f"https://tracker.example/{pid}/{external_id}",
    )
    return fqn


async def _note(
    repo: Neo4jRepository, name: str, title: str, tags: list[str], *, pid: str = PID,
    source: str = "session",
) -> str:
    fqn = f"{pid}::knowledge/note/{name}"
    await repo.query(
        "CREATE (:KnowledgeEntry {fqn: $f, project_id: $pid, title: $t, tags: $tags, "
        "type: 'note', content: 'x', content_hash: 'h1', provenance_source: $src})",
        f=fqn, pid=pid, t=title, tags=json.dumps(tags), src=source,
    )
    return fqn


async def _provenance(repo: Neo4jRepository, fqn: str) -> tuple[str, str]:
    [row] = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $f}) "
        "RETURN coalesce(k.provenance_source, '') AS src, coalesce(k.provenance_work_ref, '') AS ref",
        f=fqn,
    )
    return str(row["src"]), str(row["ref"])


async def test_a_note_naming_one_existing_ticket_is_stamped_and_every_doubtful_one_is_not(
    graph: Neo4jRepository,
) -> None:
    await _ticket(graph, PID, "7")
    await _ticket(graph, PID, "9")
    await _ticket(graph, OTHER, "11")
    claimed = await _note(graph, "claimed", "Ticket #7: login loops", ["ticket_id=7", "auth"])
    assembly = await _note(graph, "assembly", "Ticket #7: login and logout", ["ticket_id=7", "ticket_id=9"])
    renumbered = await _note(graph, "renumbered", "Ticket #9: logout", ["ticket_id=7"])
    no_ticket = await _note(graph, "no-ticket", "Ticket #8: lost", ["ticket_id=8"])
    elsewhere = await _note(graph, "elsewhere", "Ticket #11: other project", ["ticket_id=11"])
    untitled = await _note(graph, "untitled", "Login loops", ["ticket_id=7"])

    first = await reconcile_ticket_mentions(graph, PID)

    assert await _provenance(graph, claimed) == (SOURCE_DISTILL, "https://tracker.example/p-history/7")
    for doubtful in (assembly, renumbered, no_ticket, elsewhere, untitled):
        assert (await _provenance(graph, doubtful))[0] == "session", doubtful
    assert first["provenance_stamped"] == 1
    again = await reconcile_ticket_mentions(graph, PID)
    assert again["provenance_stamped"] == 0, "a stamped note is not stamped again"


async def test_a_note_with_its_edge_is_stamped_once_and_counted_with_the_unlinked(
    graph: Neo4jRepository,
) -> None:
    """The edge road and this one stamp disjoint notes, and the report counts both."""
    linked_ticket = await _ticket(graph, PID, "3")
    await _ticket(graph, PID, "4")
    linked = await _note(graph, "linked", "Ticket #3: cache", ["ticket_id=3"], source="")
    unlinked = await _note(graph, "unlinked", "Ticket #4: queue", ["ticket_id=4"], source="")
    await graph.query(
        "MATCH (k:KnowledgeEntry {fqn: $k}), (t:Ticket {fqn: $t}) CREATE (k)-[:DISTILLED_FROM]->(t)",
        k=linked, t=linked_ticket,
    )

    report = await reconcile_ticket_mentions(graph, PID)

    assert (await _provenance(graph, linked))[0] == SOURCE_DISTILL
    assert (await _provenance(graph, unlinked))[0] == SOURCE_DISTILL
    assert report["provenance_stamped"] == 2


async def test_review_sweep_repairs_ticket_history_without_a_ticket_source_poll(
    graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the repair before the sweep, copied ticket notes keep their session provenance."""
    async def no_roots(_host: str, _project_id: str) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(repo_roots, "repo_roots", no_roots)
    await graph.query(
        "UNWIND range(1, $entries) AS i "
        "CREATE (:KnowledgeEntry {fqn: $pid + '::knowledge/note/control-' + toString(i), "
        "project_id: $pid, title: 'Session note', provenance_source: 'session'})",
        pid=PID, entries=HEADROOM * KNOWLEDGE_ENTRIES_STORED_LARGEST,
    )
    linked_ticket = await _ticket(graph, PID, "53079")
    unlinked_ticket = await _ticket(graph, PID, "50981")
    linked = await _note(graph, "linked", "Ticket #53079: copied history", ["ticket_id=53079"])
    unlinked = await _note(graph, "unlinked", "Ticket #50981: copied history", ["ticket_id=50981"])
    await graph.query(
        "UNWIND $rows AS row "
        "MATCH (k:KnowledgeEntry {fqn: row.entry}), (t:Ticket {fqn: row.ticket}) "
        "SET t.distill_state = 'pending', t.knowledge_fqn = k.fqn "
        "FOREACH (_ IN CASE WHEN row.linked THEN [1] ELSE [] END | CREATE (k)-[:DISTILLED_FROM]->(t)) "
        "CREATE (:ClaimReviewRequest {fqn: k.fqn + '/review', project_id: k.project_id, "
        "entry_fqn: k.fqn, status: 'pending', reasons: [$reason]})",
        reason=REASON_CODE_CHANGED,
        rows=[
            {"entry": linked, "ticket": linked_ticket, "linked": True},
            {"entry": unlinked, "ticket": unlinked_ticket, "linked": False},
        ],
    )

    await GraphServiceImpl(repository=graph).sweep_claim_reviews(SweepClaimReviewsRequest(project_id=PID))

    assert await _provenance(graph, linked) == (SOURCE_DISTILL, "https://tracker.example/p-history/53079")
    assert await _provenance(graph, unlinked) == (SOURCE_DISTILL, "https://tracker.example/p-history/50981")
    assert await _provenance(graph, f"{PID}::knowledge/note/control-1") == ("session", "")
    requests = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) RETURN r.status AS status, r.cause AS cause",
        pid=PID,
    )
    assert requests == [{"status": "obsolete", "cause": CAUSE_TICKET_HISTORY}] * 2
