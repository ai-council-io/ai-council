"""The out-of-script census counts which of those entries carry a tag the reader can type (defect 77534ec1).

`list_knowledge` told every reader whose `name_match` alphabet missed part of the base that "tags are English on
both sides of that line: list_knowledge(tags=...)" — a constant, true or false depending on the project's
vocabulary. graph-service now counts it: of the entries whose title has no letter of the query's alphabet, how many
carry a tag with a letter of it. Through the real servicer on a real Neo4j, because the count is a regex over the
STORED JSON string of tags, and a double would answer whatever its author believed about that string.

The world (`WORLD`, in order) — five titles with no Latin letter (C1–C5), one Latin (L1), one Greek (G1):

    C1  a Latin tag                                    counts for a Latin query
    C2  a Cyrillic tag only                            does not
    C3  a Cyrillic tag only, in the OLD escaped form   does not — the escape's `u` and hex digits are not letters
    C4  an escaped Cyrillic tag and a Latin tag        counts
    C5  no tags                                        does not
    L1  a Cyrillic tag                                 counts for a Cyrillic query
    G1  a Latin tag                                    out of reach of Latin AND Cyrillic queries

WHAT TURNS THESE RED: a tag pattern that reads the escape's `u` as a Latin letter (C3 counted); the count taken
in another alphabet than the query's; a census that knows two scripts — silent for a query holding both, blind to
the Greek title; `tagged` dropped from the answer.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest, ListKnowledgeRequest
from graph_service.domain import reachability_cache
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "77534ec1-0000-0000-0000-000000000001"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000077"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: Title, tags, and whether the tags are stored in the escaped spelling of rows written before `tags_json`.
WORLD: list[tuple[str, list[str], bool]] = [
    ("раз", ["measured"], False),
    ("два", ["метод"], False),
    ("три", ["метод"], True),
    ("четыре", ["метод", "af-347"], True),
    ("пять", [], False),
    ("english", ["метод"], False),
    ("Αθήνα", ["measured"], False),
]


class _Audit:
    async def emit(self, **row: Any) -> None:  # noqa: ANN401 — the emitter's keyword surface
        """Nothing to keep: this file judges the listing, not the write's row."""


@pytest_asyncio.fixture
async def servicer(neo4j_container: Neo4jContainer) -> AsyncGenerator[GraphServiceImpl, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            impl = GraphServiceImpl(repository=repo, audit=_Audit())  # type: ignore[arg-type]
            for title, tags, escaped in WORLD:
                reply = await impl.create_knowledge(CreateKnowledgeRequest(
                    project_id=PID, type="note", title=title, content=f"body of {title}",
                    tags=json.dumps(tags), author_ids=json.dumps([AUTHOR]),
                ))
                if escaped:
                    # The spelling `json.dumps` wrote before `tags_json`; `normalise_stored_tags` is not run here.
                    fqn = json.loads(reply.json_payload)["fqn"]
                    await repo.query(
                        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.tags = $tags", fqn=fqn, tags=json.dumps(tags),
                    )
            stored = await repo.query(
                "MATCH (k:KnowledgeEntry {project_id: $pid}) WHERE k.tags CONTAINS '\\\\u' RETURN count(k) AS n",
                pid=PID,
            )
            assert stored[0]["n"] == 2, "the world must hold the escaped spelling, or it cannot test it"
            yield impl
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


async def _census(servicer: GraphServiceImpl, name_match: str) -> dict[str, Any]:
    reply = await servicer.list_knowledge(ListKnowledgeRequest(project_id=PID, name_match=name_match))
    return json.loads(reply.json_payload).get("titles_out_of_script") or {}


async def test_a_latin_reader_is_told_which_cyrillic_titled_entries_carry_a_latin_tag(
    servicer: GraphServiceImpl,
) -> None:
    census = await _census(servicer, "green")

    assert census == {"count": 6, "query_scripts": ["latin"], "tagged": 5, "tagged_in_query_scripts": 3}, (
        "every one but C5 carries a tag; C1, C4 and G1 a Latin one — C3's escaped Cyrillic is not, nor is C2's"
    )


async def test_a_cyrillic_reader_is_told_the_mirror(servicer: GraphServiceImpl) -> None:
    census = await _census(servicer, "зелёный")

    assert census == {"count": 2, "query_scripts": ["cyrillic"], "tagged": 2, "tagged_in_query_scripts": 1}, (
        "L1 and G1 have no Cyrillic letter; only L1 carries a Cyrillic tag"
    )


async def test_a_query_in_two_alphabets_is_told_about_the_third(servicer: GraphServiceImpl) -> None:
    census = await _census(servicer, "green зелёный")

    assert census == {"count": 1, "query_scripts": ["cyrillic", "latin"], "tagged": 1, "tagged_in_query_scripts": 1}, (
        "only the Greek title is out of reach of both, and its tag is Latin"
    )
