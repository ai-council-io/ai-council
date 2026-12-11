"""A Jira ticket is found on the Tickets page by its key — and by the number people say aloud.

A Jira ticket's id is its key (`KC-12`). Before Jira, the page read a search as a NUMBER only
when it was digits (`53368`, `#53368`); `kc-12` went to the text search over subjects and
assignees and found nothing, and `12` found Redmine's and GitHub's #12 but never `KC-12`. Pinned
here on a real Neo4j, beside a ticket of another tracker numbered 12 (the control: the number
search must keep finding it):

* `KC-12` / `kc-12` / `#KC-12` finds KC-12 first, then the keys it is a prefix of (`KC-120`);
* `12` finds every ticket numbered 12 — `12` itself, `KC-12`, `OPS-12` — first, then numbers
  starting with 12; `KC-112` is not a twelve.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.tickets import list_tickets
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "cccccccc-5333-4444-8555-666666666666"
TICKETS = [
    ("jira", "KC-12"), ("jira", "KC-120"), ("jira", "KC-112"), ("jira", "OPS-12"),
    ("jira", "KC-7"), ("redmine", "12"), ("redmine", "125"),
]

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n:Ticket {project_id: $pid}) DETACH DELETE n", pid=PID)
        await repo.query(
            "UNWIND $rows AS row "
            "CREATE (:Ticket:Entity {fqn: $pid + '::ticket/' + row[0] + '/' + row[1], "
            "  project_id: $pid, source_id: row[0], external_id: row[1], "
            "  subject: CASE row[1] WHEN 'KC-7' THEN 'Login loops after SSO' ELSE 'A ticket' END, "
            "  status: 'Open', "
            "  updated_on: '2026-10-22T10:00:00+00:00', created_on: '2026-10-22T10:00:00+00:00'})",
            rows=[list(t) for t in TICKETS], pid=PID,
        )
        try:
            yield repo
        finally:
            await repo.query("MATCH (n:Ticket {project_id: $pid}) DETACH DELETE n", pid=PID)
            await repo.close()


def _ids(out: dict[str, Any]) -> list[str]:
    return [t["external_id"] for t in out["tickets"]]


@pytest.mark.parametrize("typed", ["KC-12", "kc-12", "#KC-12", " kc-12 "])
async def test_a_key_finds_its_ticket_first_then_the_keys_it_begins(
    graph: Neo4jRepository, typed: str,
) -> None:
    found = _ids(await list_tickets(graph, PID, query=typed))
    assert found[0] == "KC-12"
    assert sorted(found) == ["KC-12", "KC-120"]


async def test_a_number_finds_every_ticket_numbered_so_first(graph: Neo4jRepository) -> None:
    found = _ids(await list_tickets(graph, PID, query="12"))
    assert sorted(found[:3]) == ["12", "KC-12", "OPS-12"]
    assert sorted(found[3:]) == ["125"]
    assert "KC-112" not in found


async def test_text_still_reaches_the_subject(graph: Neo4jRepository) -> None:
    # The control on the other branch: words are not keys. No subject carries a key, so only
    # reading `kc-12` as an id can find KC-12.
    found = _ids(await list_tickets(graph, PID, query="loops after"))
    assert found == ["KC-7"]
