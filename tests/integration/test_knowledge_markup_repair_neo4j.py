"""The knowledge-body repair against a real Neo4j (ADR-144): entries written by the REAL writer.

The unit tests pin the plan; this pins what only the store can show — the candidates query finds
the rows `create_knowledge` wrote, the compare-and-set write lands, `content_hash` is recomputed
over what is now stored, glued anchors LINK (a `:DOCUMENTS` edge to the file they name), a glued
`type` loses to the entry's own and changes nothing but the body, joined tags are stored, a later
paragraph stays, the one entry no decision can keep is byte for byte what it was, and a second
pass finds nothing to do.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from ai_council_shared.content_hash import knowledge_content_hash
from graph_service.domain.call_markup_repair import repair_knowledge_call_markup
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.rows import _parse_tags
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from testcontainers.community.neo4j import Neo4jContainer

_PID = "markup-proj"
BODY = "## What was found\n\nThe sweep stopped at the second page."


@pytest.fixture()
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Bound to the test's own loop — see test_context_and_rebind_cypher.py for why."""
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


async def _entry(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "OPTIONAL MATCH (k)-[:DOCUMENTS]->(n) "
        "RETURN k.content AS content, k.content_hash AS content_hash, k.tags AS tags, k.type AS type, "
        "k.affected_patterns AS affected_patterns, collect(n.path) AS documents",
        fqn=fqn,
    )
    return rows[0]


async def _write(repo: Neo4jRepository, title: str, content: str, **fields: Any) -> str:
    entry = await create_knowledge(
        repo, _PID, "note", title, content,
        tags=fields.get("tags", ["kept"]), affected_patterns=fields.get("affected_patterns", []),
    )
    return str(entry["fqn"])


@pytest.mark.integration
class TestTheRepairOnARealGraph:
    @pytest.mark.asyncio
    async def test_repairs_links_and_leaves_what_it_must(self, graph_repo: Neo4jRepository) -> None:
        await graph_repo.upsert_node(
            "File", f"{_PID}::file/pkg/mod_a.py",
            {"project_id": _PID, "path": "pkg/mod_a.py", "name": "mod_a.py"},
        )
        tail = await _write(graph_repo, "Tail only", BODY + "</content>\n")
        glued = await _write(
            graph_repo, "Anchors inside the body",
            BODY + "</content>\n<affected_patterns>mod_a</affected_patterns>\n</invoke>\n",
        )
        typed = await _write(graph_repo, "Type inside", BODY + '\n</content>\n<parameter name="type">decision')
        joined = await _write(
            graph_repo, "Tags inside, an update below",
            BODY + '</content>\n<parameter name="tags">["kept", "more"]\n\n## Update\nlater',
        )
        prose = await _write(graph_repo, "Stray close", BODY + "</content>\n\n---\n\nA later section.")
        only_markup = await _write(graph_repo, "Only markup", '</content>\n<parameter name="tags">["x"]')
        typed_before = await _entry(graph_repo, typed)
        prose_before = await _entry(graph_repo, prose)
        only_before = await _entry(graph_repo, only_markup)
        assert (await _entry(graph_repo, glued))["documents"] == []

        outcome = await repair_knowledge_call_markup(graph_repo)

        assert {r.fqn for r in outcome.repaired} == {tail, glued, typed, joined}
        assert [left.fqn for left in outcome.left] == [only_markup]
        for fqn in (tail, glued, typed):
            after = await _entry(graph_repo, fqn)
            assert after["content"] == BODY
        repaired = await _entry(graph_repo, glued)
        assert repaired["documents"] == ["pkg/mod_a.py"]
        assert repaired["content_hash"] == knowledge_content_hash(
            entry_type="note", title="Anchors inside the body", content=BODY, fmt="markdown",
            tags=["kept"], affected_patterns=["mod_a"],
        )
        # The entry's own `type` won: only the body moved, and the hash is over what is stored.
        typed_after = await _entry(graph_repo, typed)
        assert typed_after["type"] == "note"
        assert (typed_after["tags"], typed_after["affected_patterns"]) == (
            typed_before["tags"], typed_before["affected_patterns"],
        )
        assert typed_after["content_hash"] == knowledge_content_hash(
            entry_type="note", title="Type inside", content=BODY, fmt="markdown",
            tags=_parse_tags(typed_after["tags"]), affected_patterns=_parse_tags(typed_after["affected_patterns"]),
        )
        joined_after = await _entry(graph_repo, joined)
        assert joined_after["content"] == BODY + "\n\n## Update\nlater"
        assert _parse_tags(joined_after["tags"]) == ["kept", "more"]
        assert await _entry(graph_repo, prose) == prose_before
        assert await _entry(graph_repo, only_markup) == only_before

        again = await repair_knowledge_call_markup(graph_repo)
        assert not again.repaired and [left.fqn for left in again.left] == [only_markup]
