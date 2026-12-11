"""On a real Neo4j: a cited path reaches its `:File` through `file_scope`, by index, and only its own.

`link_touched_files` used to look the files up itself: ``n.path = p OR n.path ENDS WITH ('/' + p)
OR p ENDS WITH ('/' + n.path)``. The last arm cannot use an index, so the statement planned as a
``NodeByLabelScan`` over every ``:File`` of the installation once per cited path — measured on the
stand 2026-10-21, 125 448 files for a project holding 4 884, and 27 of the 33.5 s one interactive
``store_knowledge`` took.

The plan is read here on the schema production bootstraps (`neo4j_container`), because a hint
without its index is only a notification. The answers are read on files of two projects and two
repositories, so a writer that matched by path alone, ignored the project, or picked one of two
files for an ambiguous path answers differently from the fixed one.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import provenance_links as knowledge_provenance_links
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
ENTRY = f"{PID}::knowledge/note/encodings"
REPO = "ai-council"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _file(repo: Neo4jRepository, project: str, stored: str) -> str:
    """Written the way the analysis writes it: `upsert_node` gives the node its markers and the
    label its ``fqn`` index on first use. A raw MERGE leaves ``File(fqn)`` unindexed — the first
    run of this file measured exactly that, as a scan the stand does not have."""
    fqn = f"{project}::file/{stored}"
    await repo.upsert_node(
        "File", fqn, {"project_id": project, "path": stored, "name": stored.rsplit("/", 1)[-1]},
    )
    return fqn


async def _world(repo: Neo4jRepository) -> dict[str, str]:
    """Two projects holding the same files, and in ours two repositories sharing one path."""
    files = {
        "gzip": await _file(repo, PID, f"{REPO}/svc/enc/gzip.py"),
        "brotli": await _file(repo, PID, f"{REPO}/svc/enc/brotli.py"),
        "front_index": await _file(repo, PID, "front/src/index.ts"),
        "back_index": await _file(repo, PID, "back/src/index.ts"),
    }
    await _file(repo, OTHER, f"{REPO}/svc/enc/gzip.py")
    await _file(repo, OTHER, f"{REPO}/svc/enc/brotli.py")
    await repo.upsert_node("KnowledgeEntry", ENTRY, {"project_id": PID})
    return files


async def _cited(repo: Neo4jRepository) -> list[str]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[:TOUCHED]->(f) RETURN f.fqn AS fqn ORDER BY fqn",
        fqn=ENTRY,
    )
    return [row["fqn"] for row in rows]


def _operators(plan: Any) -> set[str]:  # noqa: ANN401
    found = {str(plan.get("operatorType", "")).split("@", 1)[0]}
    for child in plan.get("children", []):
        found |= _operators(child)
    return found


async def _plan(repo: Neo4jRepository, cypher: str, **params: Any) -> set[str]:  # noqa: ANN401
    driver = repo._driver  # noqa: SLF001
    assert driver is not None, "the repository is not connected"
    async with driver.session(database="neo4j") as session:
        # The module's own constant, prefixed — not user input (as in `repository.py`).
        result = await session.run(cast("LiteralString", f"EXPLAIN {cypher}"), **params)
        summary = await result.consume()
    return _operators(summary.plan)


async def test_the_citation_write_seeks_its_files_by_index(graph_repo: Neo4jRepository) -> None:
    """Seen red with the reverse-suffix arm put back into the statement: ``NodeByLabelScan``."""
    files = await _world(graph_repo)

    operators = await _plan(
        graph_repo, knowledge_provenance_links.LINK_TOUCHED_CYPHER,
        fqn=ENTRY, pid=PID, files=[files["gzip"]], source="session",
    )

    assert "NodeIndexSeek" in operators, operators
    assert not operators & {"NodeByLabelScan", "AllNodesScan"}, operators


@pytest.mark.parametrize(
    ("spelling", "roots"),
    [
        pytest.param(f"{REPO}/svc/enc/gzip.py", (), id="from-the-project-root"),
        pytest.param("svc/enc/gzip.py", (REPO,), id="from-the-repository-root"),
        pytest.param("svc/enc/gzip.py", (), id="from-the-repository-root-without-the-roots"),
    ],
)
async def test_every_spelling_of_a_path_links_this_project_s_file(
    graph_repo: Neo4jRepository, spelling: str, roots: tuple[str, ...],
) -> None:
    files = await _world(graph_repo)

    linked = await knowledge_provenance_links.link_touched_files(
        graph_repo, PID, ENTRY, knowledge_entries.Citation([spelling], roots),
    )

    assert linked == 1
    assert await _cited(graph_repo) == [files["gzip"]], "the other project's gzip.py is not ours"


@pytest.mark.parametrize("cited", [
    pytest.param(f"/home/dev/checkout/{REPO}/svc/enc/gzip.py", id="a-checkout-named-after-the-repository"),
    pytest.param("/home/dev/keycloak/svc/enc/gzip.py", id="a-foreign-tree-with-the-same-names"),
])
async def test_an_absolute_path_links_nothing_by_what_its_end_looks_like(
    graph_repo: Neo4jRepository, cited: str,
) -> None:
    """The end of a path does not say whose file it is (knowledge/note/09bfaa54ab7540d589fb7c47a4bb09ee).
    `mcp_server.caller_paths` asks git first, so what still arrives absolute has no evidence."""
    await _world(graph_repo)

    linked = await knowledge_provenance_links.link_touched_files(
        graph_repo, PID, ENTRY, knowledge_entries.Citation([cited], ()),
    )

    assert linked == 0
    assert await _cited(graph_repo) == []


async def test_a_path_two_repositories_hold_links_neither(graph_repo: Neo4jRepository) -> None:
    """Control row: the unambiguous path in the same call still lands."""
    files = await _world(graph_repo)

    linked = await knowledge_provenance_links.link_touched_files(
        graph_repo, PID, ENTRY, knowledge_entries.Citation(["src/index.ts", "svc/enc/brotli.py"]),
    )

    assert linked == 1
    assert await _cited(graph_repo) == [files["brotli"]]


async def test_an_archived_entry_gains_no_edges(graph_repo: Neo4jRepository) -> None:
    await _world(graph_repo)
    await graph_repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.archived_at = datetime()", fqn=ENTRY,
    )

    citation = knowledge_entries.Citation(["svc/enc/gzip.py"])
    assert await knowledge_provenance_links.link_touched_files(graph_repo, PID, ENTRY, citation) == 0
    assert await _cited(graph_repo) == []
