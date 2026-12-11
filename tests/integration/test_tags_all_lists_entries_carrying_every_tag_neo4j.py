"""`tags_all` lists the entries that carry EVERY named tag, beside `tags`, which keeps any-of (ADR-234, decision 9).

`list_knowledge(tags=...)` matches any one of the tags, so "defect" and "defect-status-open" asked together
returned every defect, closed ones included: the base could not intersect two tags. Through the real servicer on a
real Neo4j — the filter is Cypher over the stored JSON string of tags, so a double would answer whatever its author
believed about that string.

The world: entries tagged {a, b}, {a}, {b}, {a, b, c}, {a-b} (a tag that CONTAINS both names, so a substring
match would take it), {d}, and a deleted {a, b}. The known answers: `tags_all=a,b` lists exactly the two live
entries carrying both; with `tags=c` beside it the two conditions are AND-ed; `total` and `deleted_matches` count
the same intersection; an intersection nobody carries says how many entries carry each tag apart.

WHAT TURNS THESE RED: `tags_all` read as any-of, or not read at all; a substring match (`a-b`); the two filters
OR-ed; a count taken over another filter than the page; an empty intersection explained by nothing.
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

PID = "33333333-3333-3333-3333-333333333333"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000003"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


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
            for title, tags in [
                ("both", ["a", "b"]), ("only a", ["a"]), ("only b", ["b"]), ("all three", ["a", "b", "c"]),
                ("joined name", ["a-b"]), ("only d", ["d"]), ("both, deleted", ["a", "b"]),
            ]:
                reply = await impl.create_knowledge(CreateKnowledgeRequest(
                    project_id=PID, type="note", title=title, content=f"body of {title}",
                    tags=json.dumps(tags), author_ids=json.dumps([AUTHOR]),
                ))
                if title.endswith("deleted"):
                    fqn = json.loads(reply.json_payload)["fqn"]
                    await repo.query(
                        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.deleted_at = '2026-12-04T00:00:00Z'", fqn=fqn,
                    )
            yield impl
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


async def _listed(servicer: GraphServiceImpl, **ask: Any) -> dict[str, Any]:  # noqa: ANN401 — request fields
    reply = await servicer.list_knowledge(ListKnowledgeRequest(project_id=PID, **ask))
    return json.loads(reply.json_payload)


def _titles(listed: dict[str, Any]) -> set[str]:
    return {entry["title"] for entry in listed["entries"]}


async def test_every_named_tag_must_be_carried(servicer: GraphServiceImpl) -> None:
    listed = await _listed(servicer, tags_all=["a", "b"])
    assert _titles(listed) == {"both", "all three"}, "a substring (`a-b`) or a single tag is not both tags"
    assert listed["total"] == 2
    assert listed["deleted_matches"] == 1, "the deleted entry carrying both is counted over the same filter"


async def test_any_of_stays_what_tags_means(servicer: GraphServiceImpl) -> None:
    """The control: the same two tags through `tags` are any-of, as before."""
    listed = await _listed(servicer, tags=["a", "b"])
    assert _titles(listed) == {"both", "only a", "only b", "all three"}


async def test_the_two_filters_are_and_ed(servicer: GraphServiceImpl) -> None:
    listed = await _listed(servicer, tags=["c", "d"], tags_all=["a", "b"])
    assert _titles(listed) == {"all three"}
    assert listed["total"] == 1


async def test_an_intersection_nobody_carries_says_how_many_carry_each_tag(servicer: GraphServiceImpl) -> None:
    listed = await _listed(servicer, tags_all=["c", "d"])
    assert listed["entries"] == []
    assert listed["tags_all_apart"] == [{"tag": "c", "entries": 1}, {"tag": "d", "entries": 1}]


async def test_a_page_with_rows_needs_no_account(servicer: GraphServiceImpl) -> None:
    listed = await _listed(servicer, tags_all=["a", "b"])
    assert "tags_all_apart" not in listed


async def test_a_tag_nobody_carries_is_named_like_any_other(servicer: GraphServiceImpl) -> None:
    listed = await _listed(servicer, tags_all=["a", "nobody-carries-this"])
    assert listed["entries"] == []
    named = [item["tag"] for item in listed["tags_unmatched"]["tags"]]
    assert named == ["nobody-carries-this"]
