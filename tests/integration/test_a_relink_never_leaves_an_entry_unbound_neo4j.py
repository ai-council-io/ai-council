"""On a real Neo4j: an entry being relinked is never bound to nothing, and a failed relink keeps its links.

ADR-193. The linker deleted an entry's `DOCUMENTS` in a statement of its own, then counted every
pattern, then linked: 1 956 entries in 54 s after every keycloak analysis (graph-service log
"Linked knowledge", 2026-09-30 21:54:57–21:55:51Z), each bound to nothing from its first statement
to its last, and bound to nothing until the next rebind when the link failed. A pattern whose count
could not be read lost its edges as if it had matched nothing.

Here the real linker runs against a real Neo4j through a repository that holds every statement
back, while a reader counts the entry's links as fast as it can; then the link statement is made
to fail inside Neo4j, after its writes, so the store has to roll them back; then one pattern's
count fails.

Seen red on the linker that deleted first: the reader saw the entry with 0 links, the failed link
left it with 0, and the pattern whose count failed lost its edge.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import provenance_links as knowledge_provenance_links
from graph_service.domain.pattern_bindings import UNKNOWN
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "11111111-1111-1111-1111-111111111111"
ENTRY = f"{PID}::knowledge/note/encodings"
GZIP = f"{PID}::python_class/svc.enc.Gzip"
DEFLATE = f"{PID}::python_class/svc.enc.Deflate"
BROTLI = f"{PID}::python_class/svc.enc.Brotli"
#: How long each statement of the relink is held back — the reader polls every 10 ms, so a window
#: of this width is seen many times if there is one.
HELD_BACK_S = 0.3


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


class _Store:
    """The real repository, with a hand on each statement: hold it back, fail it, or refuse it."""

    def __init__(self, repo: Neo4jRepository, *, hold: float = 0.0, fail_link: bool = False,
                 refuse_count_of: str = "") -> None:
        self._repo = repo
        self._hold = hold
        self._fail_link = fail_link
        self._refuse_count_of = refuse_count_of

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if self._hold:
            await asyncio.sleep(self._hold)
        if self._refuse_count_of and cypher in (
            knowledge_counting._COUNT_MATCHES_CYPHER, knowledge_counting._COUNT_MATCHES_NO_LITERAL_CYPHER,  # noqa: SLF001
        ) and any(self._refuse_count_of in rx for rx in params["regexes"]):
            raise RuntimeError("the count timed out")
        links = (knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER)
        if self._fail_link and cypher in links:
            # Fails INSIDE Neo4j after the statement's writes: the store must roll them back.
            cypher = cypher.replace(
                "RETURN per_pattern, count(DISTINCT n) AS linked",
                "WITH per_pattern, count(DISTINCT n) AS linked "
                "RETURN per_pattern, linked, 1 / (linked - linked) AS boom",
            )
            assert "boom" in cypher, "the failure was not planted — the statement changed shape"
        return await self._repo.query(cypher, **params)


async def _seed(repo: Neo4jRepository) -> None:
    await repo.upsert_node("KnowledgeEntry", ENTRY, {"project_id": PID})
    for fqn in (GZIP, DEFLATE, BROTLI):
        await repo.upsert_node("Class", fqn, {"project_id": PID})
    first = await knowledge_linking._link_to_entities(repo, PID, ENTRY, ["svc.enc.Gzip", "svc.enc.Deflate"])  # noqa: SLF001
    assert first.linked == 2 and await _linked(repo) == {GZIP: ["svc.enc.Gzip"], DEFLATE: ["svc.enc.Deflate"]}


async def _linked(repo: Neo4jRepository) -> dict[str, list[str]]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[r:DOCUMENTS]->(n) RETURN n.fqn AS fqn, r.patterns AS patterns",
        fqn=ENTRY,
    )
    return {str(r["fqn"]): list(r["patterns"] or []) for r in rows}


async def test_a_relinked_entry_is_never_bound_to_nothing(graph_repo: Neo4jRepository) -> None:
    await _seed(graph_repo)
    done = asyncio.Event()

    async def read() -> list[int]:
        seen: list[int] = []
        while not done.is_set():
            seen.append(len(await _linked(graph_repo)))
            await asyncio.sleep(0.01)
        return seen

    reader = asyncio.create_task(read())
    outcome = await knowledge_linking._link_to_entities(  # noqa: SLF001
        _Store(graph_repo, hold=HELD_BACK_S), PID, ENTRY, ["svc.enc.Gzip", "svc.enc.Brotli"],  # type: ignore[arg-type]
    )
    done.set()
    seen = await reader

    assert len(seen) >= 20, f"the reader ran {len(seen)} times during the relink — not a measurement"
    assert min(seen) > 0, (
        f"while it was relinked the entry read as bound to NOTHING {seen.count(0)} of {len(seen)} "
        "times: its links were deleted before the new ones were written"
    )
    assert outcome.linked == 2
    assert await _linked(graph_repo) == {GZIP: ["svc.enc.Gzip"], BROTLI: ["svc.enc.Brotli"]}, (
        "the new set replaced the old: Deflate is no longer named, Brotli is"
    )


async def test_a_link_that_fails_inside_the_store_leaves_the_previous_links(graph_repo: Neo4jRepository) -> None:
    await _seed(graph_repo)

    outcome = await knowledge_linking._link_to_entities(  # noqa: SLF001
        _Store(graph_repo, fail_link=True), PID, ENTRY, ["svc.enc.Brotli"],  # type: ignore[arg-type]
    )

    assert await _linked(graph_repo) == {GZIP: ["svc.enc.Gzip"], DEFLATE: ["svc.enc.Deflate"]}, (
        "the failed relink took the entry's links with it"
    )
    assert outcome.error, "the outcome says the links could not be written"
    assert outcome.linked == 2, "and counts the links the entry kept"


async def test_a_pattern_whose_count_fails_keeps_what_it_bound(graph_repo: Neo4jRepository) -> None:
    await _seed(graph_repo)

    outcome = await knowledge_linking._link_to_entities(  # noqa: SLF001
        _Store(graph_repo, refuse_count_of="Deflate"), PID, ENTRY,  # type: ignore[arg-type]
        ["svc.enc.Brotli", "svc.enc.Deflate"],
    )

    assert {b.pattern: b.verdict for b in outcome.bindings}["svc.enc.Deflate"] == UNKNOWN
    assert await _linked(graph_repo) == {DEFLATE: ["svc.enc.Deflate"], BROTLI: ["svc.enc.Brotli"]}, (
        "an unreadable count is not 'matched nothing': the edge Deflate bound stays; Gzip, "
        "which is no longer named, goes"
    )
    assert outcome.linked == 2


async def test_an_entry_that_links_nothing_new_keeps_only_what_a_held_pattern_bound(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed(graph_repo)

    outcome = await knowledge_linking._link_to_entities(  # noqa: SLF001
        _Store(graph_repo, refuse_count_of="Deflate"), PID, ENTRY, ["svc.enc.Deflate"],  # type: ignore[arg-type]
    )

    assert await _linked(graph_repo) == {DEFLATE: ["svc.enc.Deflate"]}
    assert outcome.linked == 1

    released = await knowledge_linking._link_to_entities(graph_repo, PID, ENTRY, [])  # noqa: SLF001
    assert released.linked == 0 and await _linked(graph_repo) == {}, "no patterns: every link goes"


async def test_a_file_s_scoped_relink_replaces_only_the_links_on_that_file(graph_repo: Neo4jRepository) -> None:
    await _seed(graph_repo)
    await graph_repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.affected_patterns = $patterns",
        fqn=ENTRY, patterns='["svc.enc.Gzip", "svc.enc.Brotli"]',
    )

    result = await knowledge_linking.link_knowledge_for_entities(graph_repo, PID, [DEFLATE, BROTLI])

    assert result["total_links"] == 1
    assert await _linked(graph_repo) == {GZIP: ["svc.enc.Gzip"], BROTLI: ["svc.enc.Brotli"]}, (
        "Deflate and Brotli were re-evaluated: Deflate is no longer named, Brotli is; Gzip was "
        "outside the scope and is untouched"
    )


async def test_a_citation_replaces_its_edges_in_one_statement(graph_repo: Neo4jRepository) -> None:
    """`link_touched_files` on a real store: the old citation goes, the new one lands."""
    await graph_repo.upsert_node("KnowledgeEntry", ENTRY, {"project_id": PID})
    for path in ("svc/enc/gzip.py", "svc/enc/brotli.py"):
        await graph_repo.upsert_node("File", f"{PID}::file/{path}", {"project_id": PID, "path": path})

    both = knowledge_entries.Citation(["svc/enc/gzip.py", "svc/enc/brotli.py"])
    assert await knowledge_provenance_links.link_touched_files(graph_repo, PID, ENTRY, both) == 2
    citation = knowledge_entries.Citation(["svc/enc/brotli.py"])
    assert await knowledge_provenance_links.link_touched_files(graph_repo, PID, ENTRY, citation) == 1

    rows = await graph_repo.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[:TOUCHED]->(f) RETURN collect(f.path) AS paths", fqn=ENTRY,
    )
    assert rows[0]["paths"] == ["svc/enc/brotli.py"], "a rewrite that cites fewer files keeps no extra edge"


async def test_a_rationale_replaces_its_current_edges_and_keeps_its_history(
    graph_repo: Neo4jRepository,
) -> None:
    from graph_service.domain.decision_options import DecisionRationale, OptionChoice, write_rationale

    await graph_repo.upsert_node("KnowledgeEntry", ENTRY, {"project_id": PID})
    # A superseded choice: history, which a rewrite must not touch.
    await graph_repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) MERGE (o:Option {project_id: $pid, name: 'dramatiq'}) "
        "CREATE (k)-[:CHOSE {reason: 'first try', valid_from: '2026-01-01', valid_until: '2026-02-01'}]->(o)",
        fqn=ENTRY, pid=PID,
    )
    first = DecisionRationale(
        chosen=OptionChoice("Celery", "worked", "2026-02-01"),
        rejected=(OptionChoice("RQ", "no retries", "2026-02-01"),),
    )
    second = DecisionRationale(
        chosen=OptionChoice("Temporal", "durable timers", "2026-10-01"),
        rejected=(OptionChoice("Celery", "no workflows", "2026-10-01"),),
    )

    await write_rationale(graph_repo, ENTRY, PID, first)
    await write_rationale(graph_repo, ENTRY, PID, second)

    rows = await graph_repo.query(
        "MATCH (:KnowledgeEntry {fqn: $fqn})-[r:CHOSE|REJECTED]->(o:Option) "
        "RETURN type(r) AS kind, o.name AS name, r.reason AS reason, r.valid_until IS NULL AS current "
        "ORDER BY kind, name",
        fqn=ENTRY,
    )
    assert [(r["kind"], r["name"], r["reason"], r["current"]) for r in rows] == [
        ("CHOSE", "Temporal", "durable timers", True),
        ("CHOSE", "dramatiq", "first try", False),
        ("REJECTED", "Celery", "no workflows", True),
    ], "the current rationale is the second one whole; the superseded choice is still history"
