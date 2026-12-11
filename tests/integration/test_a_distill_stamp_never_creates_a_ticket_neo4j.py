"""On a real Neo4j: the ticket sweep's distillation stamp never creates the ticket it stamps.

`advance_ticket_distill` and the sweep's reconcile write `distill_state` / `knowledge_fqn` onto a
`:Ticket` node the projection wrote. Until 2026-10-01 they did it with a MERGE of a partial node,
and on the stand 16 tickets whose projection had never landed (the 2026-09-30 batch-write skew)
were stamped into existence as husks — `{project_id, distill_state, fqn, knowledge_fqn}` and
nothing else — which the Tickets page listed first, as "(no subject)", badged "Distilled".

Both writers are real here: the orchestrator's builders, the graph-service servicer's
`BatchUpsert`, the store. The control is the old shape of the same stamp — a MERGE row — which must
still leave the husk behind; without it a store that drops every stamp would pass this file.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.ticketing.v1 import Ticket
from ai_council_shared.graph_batch import batch_upsert_requests
from graph_service.domain.tickets import get_ticket_detail
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from orchestrator_service.ticket_graph import (
    build_distilled_from_edge,
    build_ticket_distill_state_node,
    build_ticket_graph,
    ticket_fqn,
)

if TYPE_CHECKING:
    from ai_council_shared.graph_batch import EdgeRow, NodeRow
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

_PID = "p-stamps"
_PROVIDER = "github"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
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


async def _write(
    repo: Neo4jRepository, nodes: list[NodeRow], edges: list[EdgeRow] | None = None,
) -> int:
    """Through the requests the senders build and the servicer the service runs."""
    servicer = GraphServiceImpl(repository=repo)
    written = 0
    for request in batch_upsert_requests(nodes=nodes, edges=edges or []):
        written += (await servicer.batch_upsert(request)).upserted_nodes
    return written


def _ticket(external_id: str) -> Ticket:
    return Ticket(
        external_id=external_id,
        subject=f"issue {external_id}",
        status="Open",
        status_id=1,
        web_url=f"https://github.com/o/r/issues/{external_id}",
        updated_on=Timestamp(seconds=1_790_000_000),
        fingerprint=f"sha256:{external_id}",
    )


async def _tickets(repo: Neo4jRepository) -> list[dict[str, object]]:
    return await repo.query(
        "MATCH (t:Ticket) WHERE t.project_id = $pid "
        "RETURN t.fqn AS fqn, t.external_id AS external_id, t.subject AS subject, "
        "t.distill_state AS distill_state, t.knowledge_fqn AS knowledge_fqn ORDER BY fqn",
        pid=_PID,
    )


async def test_a_stamp_on_a_ticket_the_graph_does_not_hold_creates_nothing(
    graph_repo: Neo4jRepository,
) -> None:
    fqn = ticket_fqn(_PID, _PROVIDER, "22")
    note = f"{_PID}::knowledge/note/abc"
    await graph_repo.query(
        "CREATE (:KnowledgeEntry:Entity {fqn: $fqn, project_id: $pid})", fqn=note, pid=_PID,
    )

    written = await _write(
        graph_repo,
        [build_ticket_distill_state_node(fqn, "distilled", note)],
        [build_distilled_from_edge(note, fqn)],
    )

    assert written == 0
    assert await _tickets(graph_repo) == []
    assert (await get_ticket_detail(graph_repo, _PID, "22"))["ticket"] is None


async def test_a_stamp_on_a_projected_ticket_lands_and_keeps_the_body(
    graph_repo: Neo4jRepository,
) -> None:
    nodes, edges = build_ticket_graph(_PID, _PROVIDER, _PROVIDER, "https://github.com", _ticket("25"))
    await _write(graph_repo, nodes, edges)
    fqn = ticket_fqn(_PID, _PROVIDER, "25")

    written = await _write(
        graph_repo, [build_ticket_distill_state_node(fqn, "distilled", f"{_PID}::knowledge/note/n25")],
    )

    assert written == 1
    assert await _tickets(graph_repo) == [{
        "fqn": fqn, "external_id": "25", "subject": "issue 25",
        "distill_state": "distilled", "knowledge_fqn": f"{_PID}::knowledge/note/n25",
    }]


async def test_control_the_old_merge_stamp_leaves_the_husk(graph_repo: Neo4jRepository) -> None:
    fqn = ticket_fqn(_PID, _PROVIDER, "27")
    old_shape = replace(build_ticket_distill_state_node(fqn, "distilled", ""), existing_only=False)

    await _write(graph_repo, [old_shape])

    (husk,) = await _tickets(graph_repo)
    assert husk["fqn"] == fqn
    assert husk["external_id"] is None, "a MERGE stamp creates a ticket with no body — the defect"
