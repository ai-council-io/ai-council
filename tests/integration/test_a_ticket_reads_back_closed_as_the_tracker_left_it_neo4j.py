"""On a real Neo4j: whether a ticket is closed reads back as the tracker left it.

`status_is_closed` is written by the orchestrator (`ticket_graph.build_ticket_graph`) across a
`map<string, string>` and read by graph-service (`domain/tickets.py`). The unit test of each side is
written against the author's belief about the other side, and that belief was wrong: the writer
stored `str(False)` = `"False"`, every consumer of the read asked "is it closed?" by truthiness, and
a non-empty string answered yes. Measured on the local stand 2026-09-28: all 618 open GitHub issues
reached the distillation agent as `closed="true"`, and the status-mapping screen offered
"Tracker decides (done)" for the status named Open.

So this drives BOTH real sides through a real store: the proto ticket through the real builder and
the real servicer's `BatchUpsert`, then the real detail and status-vocabulary reads.

The second class is the data already on disk. The graph holds the flag in three spellings — Python's
`"True"` / `"False"` from the old writer, a Neo4j BOOLEAN set by hand during the ADR-112 live check,
and `"true"` / `"false"` from now on — and a reader that decodes only one of them reads the other
two wrong with no error anywhere. The control is a ticket that never carried the flag: it must read
back as unknown, not as open.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.ticketing.v1 import Ticket
from ai_council_shared.graph_batch import batch_upsert_requests
from graph_service.domain.tickets import get_ticket_detail, list_ticket_statuses
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from orchestrator_service.ticket_graph import build_ticket_graph, ticket_fqn

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

_PID = "p-tickets"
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


def _ticket(external_id: str, *, status: str, closed: bool) -> Ticket:
    return Ticket(
        external_id=external_id,
        subject=f"issue {external_id}",
        status=status,
        status_id=2 if closed else 1,
        status_is_closed=closed,
        web_url=f"https://github.com/o/r/issues/{external_id}",
        updated_on=Timestamp(seconds=1_790_000_000),
        fingerprint=f"sha256:{external_id}",
    )


async def _project(repo: Neo4jRepository, ticket: Ticket) -> None:
    """The write the ticket sweep performs: the real builder, the real servicer."""
    nodes, edges = build_ticket_graph(
        _PID, _PROVIDER, _PROVIDER, "https://github.com", ticket,
    )
    servicer = GraphServiceImpl(repository=repo)
    for request in batch_upsert_requests(nodes=nodes, edges=edges):
        await servicer.batch_upsert(request)


async def _plant(repo: Neo4jRepository, external_id: str, stored: Any) -> None:
    """A node carrying the flag in a spelling an earlier writer left behind."""
    await repo.query(
        "CREATE (t:Ticket {fqn: $fqn, project_id: $pid, source_id: $src, "
        "external_id: $eid, subject: 'planted', status: 'Open', status_id: '1', "
        "status_is_closed: $stored})",
        fqn=ticket_fqn(_PID, _PROVIDER, external_id), pid=_PID, src=_PROVIDER,
        eid=external_id, stored=stored,
    )


async def _closed(repo: Neo4jRepository, external_id: str) -> object:
    detail = await get_ticket_detail(repo, _PID, external_id)
    assert detail["ticket"] is not None, f"ticket {external_id} did not read back"
    return detail["ticket"]["status_is_closed"]


class TestTheWriterAndTheReaderAgree:
    async def test_an_open_ticket_reads_back_open(self, graph_repo: Neo4jRepository) -> None:
        await _project(graph_repo, _ticket("101", status="Open", closed=False))
        assert await _closed(graph_repo, "101") is False

    async def test_a_closed_ticket_reads_back_closed(self, graph_repo: Neo4jRepository) -> None:
        await _project(graph_repo, _ticket("102", status="Closed", closed=True))
        assert await _closed(graph_repo, "102") is True


class TestEverySpellingAlreadyStoredDecodes:
    @pytest.mark.parametrize(
        ("stored", "expected"),
        [
            ("False", False), ("True", True),   # the str(bool) writer, until 2026-09-28
            (False, False), (True, True),       # a BOOLEAN set by hand (ADR-112 live check)
            ("false", False), ("true", True),   # the graph's own boolean spelling
        ],
    )
    async def test_the_stored_value_reads_as_what_it_says(
        self, graph_repo: Neo4jRepository, stored: object, expected: bool,
    ) -> None:
        await _plant(graph_repo, "201", stored)
        assert await _closed(graph_repo, "201") is expected

    async def test_a_ticket_that_never_carried_the_flag_reads_as_unknown(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control: absence is not "open". A read that defaulted it would pass everything above."""
        await graph_repo.query(
            "CREATE (t:Ticket {fqn: $fqn, project_id: $pid, source_id: $src, "
            "external_id: '301', subject: 'before ADR-108', status: 'New'})",
            fqn=ticket_fqn(_PID, _PROVIDER, "301"), pid=_PID, src=_PROVIDER,
        )
        assert await _closed(graph_repo, "301") is None


class TestTheStatusVocabulary:
    async def test_one_status_is_one_row_whatever_spelling_it_was_stored_in(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Grouped on the raw property, one status split into a row per spelling — and the
        mapping editor then showed the same Open twice, one of them as "Tracker decides (done)"."""
        await _plant(graph_repo, "401", "False")
        await _plant(graph_repo, "402", False)
        await _project(graph_repo, _ticket("403", status="Open", closed=False))

        statuses = (await list_ticket_statuses(graph_repo, _PID, _PROVIDER))["statuses"]

        assert statuses == [
            {"status_id": "1", "status": "Open", "is_closed": False, "tickets": 3},
        ], statuses
