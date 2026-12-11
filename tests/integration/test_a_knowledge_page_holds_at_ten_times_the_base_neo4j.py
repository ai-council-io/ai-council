"""The Knowledge page's listing at ten times the largest measured base, on a real Neo4j (ADR-203).

What grows, from `tests/scale_profile.py`: the entries of one project's base —
`HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE` (keycloak, 3 350 on 2026-10-12, so 33 500 here) — each
documenting a few code nodes, which is what the per-entry enrichment of a listing walks.

The page asks for 100 entries at a time. What must hold whatever the base's size:

* the per-entry enrichment (links, branches, contradictions) runs for the PAGE, not for every entry
  the filter matched — read off Neo4j's own PROFILE, not off a clock;
* two pages in a row neither repeat nor skip an entry, although whole runs of entries share one
  `updated_at` (the fqn breaks the tie);
* the total, the base size and the type badges are the whole filter's, with a planted control of
  known counts;
* a search reaches entries by tag substring as well as by title.

WHAT TURNS IT RED: ordering and limiting after the OPTIONAL MATCHes (the enrichment then sees every
matching entry — 33 500 × 3 links), an order without the fqn as its last key, facets read off the
page, the tag half of the search left to a browser that no longer holds the base.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.blind_reading import BLIND_READING_PARAM
from graph_service.domain.knowledge.listing import _build_list_knowledge_cypher, list_knowledge
from graph_service.domain.visibility import ReadScope
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRIES_LARGEST_BASE

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "eeeeeeee-2222-3333-4444-555555555555"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
PAGE = 100
#: Code nodes each entry documents — what the enrichment's OPTIONAL MATCH walks per entry.
LINKS_PER_ENTRY = 3
CODE_NODES = 1_000
#: Entries sharing one `updated_at`: runs long enough that a page boundary falls inside one.
SAME_INSTANT_RUN = 250
#: The control population, known before the run.
DIAGRAMS = 700
TAGGED_ONLY = 37      # carry the tag `compression-codec`, not the word in their title
TITLED = 13           # carry `compression` in the title
#: Seconds for one page through the domain function. Taken well inside on a development machine;
#: a page that enriches the whole base before cutting it does not end in it at this volume.
PAGE_BOUND_S = 10.0

#: One event loop for the module: the base is seeded once (tens of seconds) and every test reads
#: it; a driver opened in one loop and used from another fails on its first await.
pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="module")]


def _entry(i: int, base: datetime) -> dict[str, Any]:
    kind = "diagram" if i < DIAGRAMS else ("decision" if i % 5 == 0 else "note")
    title = f"entry {i:06d}"
    tags = '["general"]'
    if DIAGRAMS <= i < DIAGRAMS + TAGGED_ONLY:
        tags = '["compression-codec","general"]'
    if DIAGRAMS + TAGGED_ONLY <= i < DIAGRAMS + TAGGED_ONLY + TITLED:
        title = f"compression notes {i:06d}"
    return {
        "fqn": f"{PID}::knowledge/{kind}/e{i:06d}",
        "type": kind,
        "title": title,
        "tags": tags,
        "created_at": (base - timedelta(minutes=i)).isoformat(),
        # Whole runs share one instant, so only the fqn can order them.
        "updated_at": base - timedelta(minutes=i // SAME_INSTANT_RUN),
        "links": [(i * 7 + k) % CODE_NODES for k in range(LINKS_PER_ENTRY)],
    }


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        await repo.query(
            "UNWIND range(0, $n - 1) AS i "
            "CREATE (:Entity:Class {fqn: $pid + '::class/c' + toString(i), project_id: $pid})",
            n=CODE_NODES, pid=PID,
        )
        base = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
        rows = [_entry(i, base) for i in range(ENTRIES)]
        for start in range(0, ENTRIES, 2_000):
            await repo.query(
                "UNWIND $rows AS row "
                "CREATE (k:KnowledgeEntry:Entity {fqn: row.fqn, project_id: $pid, type: row.type, "
                "  title: row.title, tags: row.tags, format: 'markdown', content: '', "
                "  created_at: row.created_at, updated_at: row.updated_at}) "
                "WITH k, row UNWIND row.links AS link "
                "MATCH (c:Class {fqn: $pid + '::class/c' + toString(link)}) "
                "CREATE (k)-[:DOCUMENTS]->(c)",
                rows=rows[start:start + 2_000], pid=PID,
            )
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _operators(plan: dict[str, Any]) -> list[dict[str, Any]]:
    found = [plan]
    for child in plan.get("children") or []:
        found.extend(_operators(child))
    return found


async def test_the_enrichment_sees_the_page_not_the_base(
    graph: Neo4jRepository, neo4j_container: Neo4jContainer,
) -> None:
    page_cypher, _ = _build_list_knowledge_cypher(
        entry_type=None, include_deleted=False, name_match="", tags=[], since="",
        limit=PAGE, offset=PAGE * 3,
    )
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    try:
        async with driver.session(database="neo4j") as session:
            # The parameters the repository binds on every read (`_with_blind_reading`).
            # The choice of each row's text names the scope's parameters (BR-4.4): a reader with no line.
            params = {**ReadScope().params(), "pid": PID, "uid": "", BLIND_READING_PARAM: False}
            # The text is the builder's own (no caller input): LiteralString is not lost here.
            result = await session.run(cast("LiteralString", f"PROFILE {page_cypher}"), params)
            summary = await result.consume()
    finally:
        await driver.close()
    assert summary.profile, "Neo4j returned no profile"
    expands = [
        op for op in _operators(summary.profile)
        if "Expand" in str(op.get("operatorType", ""))
    ]
    assert expands, "the page query walks no relationship at all — the probe has nothing to read"
    widest = max(int(op.get("rows", 0)) for op in expands)
    bound = PAGE * LINKS_PER_ENTRY
    assert widest <= bound, (
        f"an expansion produced {widest} rows for a page of {PAGE} (bound {bound}): the per-entry "
        f"enrichment ran before the page was cut, over the {ENTRIES} entries the filter matched"
    )


async def test_two_pages_neither_repeat_nor_skip_an_entry(graph: Neo4jRepository) -> None:
    started = time.monotonic()
    first = await list_knowledge(graph, PID, None, limit=PAGE, offset=0)
    elapsed = time.monotonic() - started
    second = await list_knowledge(graph, PID, None, limit=PAGE, offset=PAGE)
    both = [e["fqn"] for e in first["entries"]] + [e["fqn"] for e in second["entries"]]
    assert len(first["entries"]) == PAGE and len(second["entries"]) == PAGE
    assert len(set(both)) == 2 * PAGE, "an entry appeared on both pages"
    # The newest run of SAME_INSTANT_RUN entries spans both pages: only the fqn orders it.
    assert both == sorted(both), "inside one instant the order must be the fqn's"
    assert first["has_more"] is True
    assert elapsed < PAGE_BOUND_S, f"one page took {elapsed:.1f} s at {ENTRIES} entries"


async def test_the_counts_are_the_whole_filter_s(graph: Neo4jRepository) -> None:
    listed = await list_knowledge(graph, PID, "diagram", limit=PAGE)
    assert listed["total"] == DIAGRAMS
    assert listed["base_total"] == ENTRIES
    decisions = sum(1 for i in range(DIAGRAMS, ENTRIES) if i % 5 == 0)
    assert listed["by_type"] == {
        "diagram": DIAGRAMS,
        "decision": decisions,
        "note": ENTRIES - DIAGRAMS - decisions,
    }, "every type keeps its badge while one is chosen, each with the whole filter's count"


async def test_a_search_reaches_tags_and_titles(graph: Neo4jRepository) -> None:
    titles_only = await list_knowledge(graph, PID, None, name_match="compression", limit=PAGE)
    assert titles_only["total"] == TITLED, "the control: a title search finds the titled entries"

    both = await list_knowledge(
        graph, PID, None, name_match="compression", match_tags=True, limit=PAGE,
        sort_by="title", sort_desc=False,
    )
    assert both["total"] == TITLED + TAGGED_ONLY
    assert both["base_total"] == ENTRIES
    titles = [e["title"] for e in both["entries"]]
    assert titles == sorted(titles, key=str.lower)
    # A type the search leaves empty keeps its badge, at zero.
    assert both["by_type"]["diagram"] == 0
