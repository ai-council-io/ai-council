"""On a real Neo4j: an entry the import writes is bound in the same call, and a re-import heals one
an earlier import left unbound.

Until 2026-10-23 the import wrote nodes only, and `DOCUMENTS` / `APPLIES_TO` came from one rebind
of the WHOLE project after the last entry. An import the transport deadline cut short (3 361 entries,
569 s) therefore left 1 640 entries with no edge at all; and a repeat in which every entry was
`unchanged` skipped the rebind (`changed == 0`), so those entries stayed unbound for good.

Seen red on the import that left binding to the rebind: no edge after the import, and none after
the repeat either.

The same holds for the files an entry cites (`:TOUCHED`, `link_imported_citation`): the import
carried `provenance_files` and wrote no edge from them — live keycloak 762 edges on 264 entries, the
same entries in `keycloak-bench` 0. Seen red on the import that left the citation on the node only.
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.conventions import import_convention
from graph_service.domain.knowledge.imports import import_knowledge, link_imported_citation
from graph_service.domain.provenance import Citation
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "22222222-2222-2222-2222-222222222222"
GZIP = f"{PID}::python_class/svc.enc.Gzip"
DEFLATE = f"{PID}::python_class/svc.enc.Deflate"
REPO = "bench"
GZIP_FILE = f"{PID}::file/{REPO}/svc/enc/gzip.py"
DEFLATE_FILE = f"{PID}::file/{REPO}/svc/enc/deflate.py"
#: One path spelled from the project root, one from the repository root — as a bundle carries them.
CITED = {"provenance_files": json.dumps([f"{REPO}/svc/enc/gzip.py", "svc/enc/deflate.py"])}

_KN_ARGS = {
    "project_id": PID,
    "target_fqn": f"{PID}::knowledge/note/encodings",
    "source_fqn": "src::knowledge/note/encodings",
    "entry_type": "note",
    "title": "Encodings",
    "content": "Gzip and Deflate share the stream wrapper.",
    "fmt": "markdown",
    "tags": [],
    "affected_patterns": ["svc.enc.Gzip", "svc.enc.Deflate"],
    "author_ids": [],
}

_RULE_ARGS = {
    "project_id": PID,
    "target_fqn": f"{PID}::convention/encoders-stream",
    "source_fqn": "src::convention/encoders-stream",
    "name": "encoders-stream",
    "description": "Encoders wrap the stream, never buffer it whole.",
    "severity": "must",
    "category": "architecture",
    "binding_conditions": {
        "operator": "AND", "conditions": [{"type": "fqn_match", "pattern": "svc.enc."}],
    },
    "scope": "entity",
    "author_ids": [],
}


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        for fqn in (GZIP, DEFLATE):
            await repo.upsert_node("Class", fqn, {"project_id": PID})
        # Written the way the analysis writes files: `upsert_node` gives them the `File(fqn)` index.
        for fqn in (GZIP_FILE, DEFLATE_FILE):
            stored = fqn.split("::file/", 1)[1]
            await repo.upsert_node("File", fqn, {"project_id": PID, "path": stored, "name": stored.rsplit("/", 1)[-1]})
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _documents(repo: Neo4jRepository, fqn: str) -> set[str]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[:DOCUMENTS]->(n) RETURN n.fqn AS fqn", fqn=fqn,
    )
    return {r["fqn"] for r in rows}


async def _applies_to(repo: Neo4jRepository, fqn: str) -> set[str]:
    rows = await repo.query(
        "MATCH (:Convention {fqn: $fqn})-[:APPLIES_TO]->(n) RETURN n.fqn AS fqn", fqn=fqn,
    )
    return {r["fqn"] for r in rows}


async def test_an_imported_entry_documents_its_code_on_arrival(graph_repo: Neo4jRepository) -> None:
    result = await import_knowledge(graph_repo, **_KN_ARGS)
    assert await _documents(graph_repo, result["final_fqn"]) == {GZIP, DEFLATE}
    assert result["relinked"] is True
    assert result["link_count"] == 2
    assert result["link_error"] == ""


async def test_a_reimport_binds_an_entry_an_earlier_import_left_unbound(
    graph_repo: Neo4jRepository,
) -> None:
    first = await import_knowledge(graph_repo, **_KN_ARGS)
    # What an import cut short before its rebind left behind: the node, and no decision about it.
    await graph_repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) OPTIONAL MATCH (k)-[d:DOCUMENTS]->() DELETE d "
        "WITH DISTINCT k REMOVE k.pattern_bindings, k.bound_at",
        fqn=first["final_fqn"],
    )
    again = await import_knowledge(graph_repo, **_KN_ARGS)
    assert again["was_unchanged"] is True
    assert again["relinked"] is True
    assert await _documents(graph_repo, again["final_fqn"]) == {GZIP, DEFLATE}


async def test_an_unchanged_bound_entry_is_not_relinked(graph_repo: Neo4jRepository) -> None:
    # Control for the case above: the repeat of a complete import must stay the no-op it is.
    await import_knowledge(graph_repo, **_KN_ARGS)
    again = await import_knowledge(graph_repo, **_KN_ARGS)
    assert again["was_unchanged"] is True
    assert again["relinked"] is False
    assert again["link_count"] == 0


async def test_an_imported_tombstone_documents_nothing(graph_repo: Neo4jRepository) -> None:
    result = await import_knowledge(
        graph_repo, **_KN_ARGS, carried_state={"deleted_at": "2026-10-01T00:00:00Z"},
    )
    assert result["relinked"] is False
    assert await _documents(graph_repo, result["final_fqn"]) == set()


async def _touched(repo: Neo4jRepository, fqn: str) -> dict[str, str]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[t:TOUCHED]->(f) "
        "RETURN f.fqn AS fqn, toString(t.recorded_at) AS at",
        fqn=fqn,
    )
    return {r["fqn"]: r["at"] for r in rows}


async def _import_cited(repo: Neo4jRepository) -> dict[str, object]:
    """One import of the entry as the servicer runs it: the write, then the citation."""
    result = await import_knowledge(repo, **_KN_ARGS, carried_state=CITED)
    paths = json.loads(CITED["provenance_files"])
    result.update(await link_imported_citation(repo, PID, result, Citation(paths, (REPO,)), CITED))
    return result


async def test_an_imported_entry_reaches_the_files_it_cites(graph_repo: Neo4jRepository) -> None:
    result = await _import_cited(graph_repo)
    assert set(await _touched(graph_repo, str(result["final_fqn"]))) == {GZIP_FILE, DEFLATE_FILE}
    assert result["cited_link_count"] == 2


async def test_a_repeat_of_a_complete_import_leaves_the_citation_edges_alone(
    graph_repo: Neo4jRepository,
) -> None:
    first = await _import_cited(graph_repo)
    before = await _touched(graph_repo, str(first["final_fqn"]))
    again = await _import_cited(graph_repo)
    assert again["was_unchanged"] is True
    assert again["cited_link_count"] == 0
    assert await _touched(graph_repo, str(again["final_fqn"])) == before


async def test_a_repeat_links_an_entry_an_earlier_import_left_without_citation_edges(
    graph_repo: Neo4jRepository,
) -> None:
    # What every import before this change left: the citation on the node, no edge from it.
    await import_knowledge(graph_repo, **_KN_ARGS, carried_state=CITED)
    again = await _import_cited(graph_repo)
    assert again["was_unchanged"] is True
    assert again["cited_link_count"] == 2
    assert set(await _touched(graph_repo, str(again["final_fqn"]))) == {GZIP_FILE, DEFLATE_FILE}


async def test_an_imported_tombstone_reaches_no_file(graph_repo: Neo4jRepository) -> None:
    carried = {**CITED, "deleted_at": "2026-10-01T00:00:00Z"}
    result = await import_knowledge(graph_repo, **_KN_ARGS, carried_state=carried)
    paths = json.loads(CITED["provenance_files"])
    linked = await link_imported_citation(graph_repo, PID, result, Citation(paths, (REPO,)), carried)
    assert linked["cited_link_count"] == 0
    assert await _touched(graph_repo, str(result["final_fqn"])) == {}


async def test_an_imported_entity_rule_applies_on_arrival(graph_repo: Neo4jRepository) -> None:
    result = await import_convention(graph_repo, **_RULE_ARGS)
    assert await _applies_to(graph_repo, result["final_fqn"]) == {GZIP, DEFLATE}
    assert result["relinked"] is True
    assert result["link_count"] == 2


async def test_a_reimport_binds_a_rule_an_earlier_import_left_unbound(
    graph_repo: Neo4jRepository,
) -> None:
    first = await import_convention(graph_repo, **_RULE_ARGS)
    await graph_repo.query(
        "MATCH (c:Convention {fqn: $fqn}) OPTIONAL MATCH (c)-[a:APPLIES_TO]->() DELETE a "
        "WITH DISTINCT c REMOVE c.bound_at",
        fqn=first["final_fqn"],
    )
    again = await import_convention(graph_repo, **_RULE_ARGS)
    assert again["was_unchanged"] is True
    assert again["relinked"] is True
    assert await _applies_to(graph_repo, again["final_fqn"]) == {GZIP, DEFLATE}
