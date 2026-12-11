"""A calibration fixture is asked as an entry and delivered to nobody, on a real Neo4j (KC-2.36,
R-KR-51, R-KR-10).

The set draws its fixtures from the base's declarations; the queue leases a fixture's probe as any code
task in the old base's form — its title, its text's size and hash, the code it is about — and the
address reads back the fixture, with the facts it rests on for the run and without them for a reader
reading blind. Nothing that lists, searches or delivers knowledge sees one.

WHAT TURNS THESE RED: test code drawn; a fixture written without its probe or a probe without its
fixture; a fixture probe closed by the lease as «its entry is gone»; leased without its code or its
title; the address answering NOT_FOUND, or answering the facts to a blind reader; a fixture in a
listing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import ProjectEntityRequest
from ai_council_shared.blind_reading import reading_blind
from ai_council_shared.knowledge_review import REASON_OLD_BASE
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_review_calibration import build_calibration
from graph_service.domain.claim_review_fixtures import draw_fixtures
from graph_service.domain.claim_review_queue import (
    FIXTURE_LABEL,
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
    lease_claim_reviews,
)
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.supersessions import declare_supersession
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-51", "R-KR-10")]

PID = "88888888-1111-2222-3333-444444444444"
REPO = "88888888-5555-6666-7777-888888888888"
MAIN = f"{PID}::branch/{REPO}/main"
PATH = "repo/services/users.py"
LEASE = timedelta(minutes=30)
SIGNATURES = {
    "create_user": "def create_user(self, name: str, email: str) -> User",
    "delete_user": "def delete_user(self, user_id: int) -> None",
    "list_users": "def list_users(self, limit: int) -> list[User]",
    "rename_user": "def rename_user(self, user_id: int, name: str) -> None",
}


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    from unittest.mock import patch  # noqa: PLC0415 — the settings patch every graph test makes

    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            # The draw reads the base through the project index the product creates at start.
            await repo._ensure_indexes()  # noqa: SLF001
            await upsert_branch(repo, project_id=PID, repo_id=REPO, name="main", is_default=True,
                                is_base=True, tip_sha="c-main")
            await _declarations(repo)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _declarations(repo: Neo4jRepository) -> None:
    """A class of four methods in product code, and a test function nothing may be drawn from — every
    property in the spelling the analysis stores: text, the count of methods included (2026-10-16 on the
    stand, `valueType(c.methods_count)` and `valueType(f.start_line)`: STRING on every node)."""
    await repo.upsert_node("Class", f"{PID}::python_class/users.UserService", {
        "project_id": PID, "name": "UserService", "file_path": PATH, "ast_fingerprint": "a1",
        "methods_count": "4", "language": "python",
    })
    for n, (name, signature) in enumerate(SIGNATURES.items()):
        fqn = f"{PID}::python_function/users.UserService.{name}"
        await repo.upsert_node("Function", fqn, {
            "project_id": PID, "name": name, "file_path": PATH, "signature": signature, "language": "python",
            # Lines as the analysis writes them — text — and where text sorts otherwise than numbers:
            # "10" before "9" would name the wrong two methods of the class.
            "ast_fingerprint": f"b{n}", "start_line": str(9 + n), "end_line": str(9 + n),
        })
        await repo.query(
            "MATCH (c:Class {fqn: $c}), (m:Function {fqn: $m}) MERGE (c)-[:HAS_METHOD]->(m)",
            c=f"{PID}::python_class/users.UserService", m=fqn,
        )
    await repo.upsert_node("Function", f"{PID}::python_function/test_users.test_create", {
        "project_id": PID, "name": "test_create", "file_path": "repo/tests/test_users.py",
        "signature": "def test_create(client) -> None", "language": "python", "is_test": "true",
        "ast_fingerprint": "c1",
    })


async def _a_set(repo: Neo4jRepository) -> None:
    """A set the product draws: one declared replacement (a set needs one), and the fixtures."""
    for name in ("old", "new"):
        fqn = f"{PID}::knowledge/note/{name}"
        await repo.upsert_node("KnowledgeEntry", fqn, {
            "project_id": PID, "title": name, "type": "note", "content": "x", "content_hash": f"h-{name}",
        })
        await anchor_entry(repo, project_id=PID, entry_fqn=fqn,
                           anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="c-main")])
    await declare_supersession(repo, PID, f"{PID}::knowledge/note/old", f"{PID}::knowledge/note/new",
                               "replaced", datetime(2026, 10, 1, tzinfo=UTC).isoformat())
    await build_calibration(repo, PID, now=datetime.now(UTC))


async def test_the_draw_takes_the_product_s_declarations_and_never_its_tests(graph: Neo4jRepository) -> None:
    drawn = await draw_fixtures(graph, PID, "c1")

    assert drawn.line_fqn == MAIN
    kinds = {f.kind for f in drawn.fixtures}
    assert kinds == {PROBE_FIXTURE_HOLDS, PROBE_FIXTURE_OUTDATED, PROBE_FIXTURE_GROWN}
    assert all("test_create" not in f.content for f in drawn.fixtures), "test code is no subject of the base"
    grown = next(f for f in drawn.fixtures if f.kind == PROBE_FIXTURE_GROWN)
    assert "`create_user` and `delete_user`" in grown.content


async def test_a_fixture_is_written_beside_its_probe_and_leased_as_an_entry(graph: Neo4jRepository) -> None:
    await _a_set(graph)
    [row] = await graph.query(
        f"MATCH (p:ClaimReviewProbe) WHERE p.kind STARTS WITH 'fixture_' WITH collect(p.entry_fqn) AS asked "
        f"MATCH (x:{FIXTURE_LABEL}) RETURN asked, collect(x.fqn) AS written",
    )
    assert row["asked"] and sorted(row["asked"]) == sorted(row["written"]), "a probe stands without its fixture"

    lease = await lease_claim_reviews(graph, project_id=PID, run_id="cal", limit=50, lease_for=LEASE,
                                      now=datetime.now(UTC), probes=True)

    fixtures = [i for i in lease.items if i.entry_fqn in row["written"]]
    assert fixtures, f"no fixture probe was leased: {[(i.task, i.entry_fqn) for i in lease.items]}"
    assert lease.closed == 0, "a fixture probe was closed as an entry that is gone"
    for item in fixtures:
        assert item.task == "code" and item.reasons == (REASON_OLD_BASE,), "asked in the old base's form"
        assert item.entry_title.startswith("`") and item.entry_type == "note"
        assert item.content_chars > 0 and item.current_hash == item.entry_hash
        assert item.from_commit == "" and item.diff_before == ""
        assert item.symbols and all(s.file_path == PATH for s in item.symbols), "asked without its code"


async def test_its_address_reads_it_back_with_its_facts_only_for_a_reader_that_is_not_blind(
    graph: Neo4jRepository,
) -> None:
    await _a_set(graph)
    [row] = await graph.query(f"MATCH (x:{FIXTURE_LABEL}) RETURN x.fqn AS fqn, x.title AS title LIMIT 1")
    servicer = GraphServiceImpl(repository=graph)

    seen = json.loads((await servicer.get_knowledge(ProjectEntityRequest(project_id=PID, fqn=row["fqn"]))).json_payload)
    with reading_blind():
        blind = json.loads(
            (await servicer.get_knowledge(ProjectEntityRequest(project_id=PID, fqn=row["fqn"]))).json_payload,
        )

    assert (seen["title"], blind["title"]) == (row["title"], row["title"])
    assert seen["calibration_facts"], "the run is not given the facts to check the fixture by"
    assert "calibration_facts" not in blind, "the known answer reached the reviewer"
    assert blind["content"] == seen["content"] and blind["type"] == "note"
    with pytest.raises(GRPCError) as absent:
        await servicer.get_knowledge(ProjectEntityRequest(project_id=PID, fqn=f"{PID}::knowledge/note/nothing"))
    assert absent.value.status == Status.NOT_FOUND


async def test_no_listing_sees_a_fixture(graph: Neo4jRepository) -> None:
    await _a_set(graph)
    [row] = await graph.query(f"MATCH (x:{FIXTURE_LABEL}) RETURN collect(x.fqn) AS fixtures")

    listed = await list_knowledge(graph, PID)

    fqns = {e["fqn"] for e in listed["entries"]}
    assert fqns, "control: the listing lists the base's entries"
    assert not fqns & set(row["fixtures"]), "a fixture was listed as knowledge"
