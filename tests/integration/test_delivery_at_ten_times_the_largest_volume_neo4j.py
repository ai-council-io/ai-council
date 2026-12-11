"""Delivering reviewed positions at ten times the largest measured volume, on a real Neo4j (KC-2.8).

What one delivery carries, each from `tests/scale_profile.py`:

- the entries one read asks about — the most that document one entity (151; here 1 510), half of
  them replaced one for one by the other half, so every position names a related entry by title;
- the code those positions were checked on — the most entities one entry documents (387; here
  3 870 symbols in 39 files), every one compared with the reader's line, a few hundred changed;
- the lines the reader's line draws from — every branch merged into it (huge-crm: 2 599; here 25 990).

The delivery is `claim_delivery.delivered_claims`, the one call every surface makes. It must stay a
fixed number of statements whatever the volume: one per question, not one per entry, symbol or
relation. The same for `claim_delivery.ticket_history` (R-KR-47): the history of every entry on
the entity, distilled with its ticket's edge or named by its title and tag, in one statement.
A version that asks per entry walks 25 991 lines 1 510 times and runs out the bound, which the test
enforces as a deadline rather than after the fact. The timing is printed with `-s`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import visibility
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches
from graph_service.domain.claim_delivery import delivered_claims, ticket_history, written_over_uncommitted
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, Supersession, apply_claim_delta
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import (
    ENTITIES_DOCUMENTED_BY_ONE_ENTRY,
    ENTRIES_DOCUMENTING_ONE_ENTITY,
    HEADROOM,
    HUGE_CRM,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "66666666-6666-6666-6666-666666666666"
REPO = "77777777-7777-7777-7777-777777777777"
LINES = HEADROOM * HUGE_CRM.branches
ENTRIES = HEADROOM * ENTRIES_DOCUMENTING_ONE_ENTITY
SYMBOLS = HEADROOM * ENTITIES_DOCUMENTED_BY_ONE_ENTRY
PER_FILE = 100
#: The symbols the reader's line changed since review checked them: the first CHANGED identities.
CHANGED = 300

#: Seconds for the whole delivery. It is a deadline: a version that asks per entry does not finish.
DELIVERY_BOUND_S = 30

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42", "R-KR-28")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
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


def _identity(j: int) -> str:
    return f"python_function/r.module_{j // PER_FILE}.f_{j}"


def _named(i: int) -> list[int]:
    """The symbols entry ``i`` was checked on; entry 0 is the entry that documents all of them."""
    return list(range(SYMBOLS)) if i == 0 else [j for j in (i, i + ENTRIES, i + 2 * ENTRIES) if j < SYMBOLS]


def _op(i: int, entry: str, supersedes: tuple[Supersession, ...] = ()) -> ClaimOp:
    check = CodeCheck(commit="c1", fingerprints={_identity(j): f"fp-{j}" for j in _named(i)})
    return ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", supersedes=supersedes,
        content=ClaimContent(kind="code_description", check=check),
    )


async def _code(graph: Neo4jRepository) -> None:
    """The reader's line: SYMBOLS functions in files of PER_FILE, the first CHANGED of them rewritten."""
    files = [
        {"fqn": f"{PID}::file/r/module_{n}.py", "path": f"r/module_{n}.py", "name": f"module_{n}.py"}
        for n in range((SYMBOLS + PER_FILE - 1) // PER_FILE)
    ]
    functions = [
        {"fqn": f"{PID}::{_identity(j)}", "name": f"f_{j}", "file_path": f"r/module_{j // PER_FILE}.py",
         "file": f"{PID}::file/r/module_{j // PER_FILE}.py",
         "fingerprint": f"fp-{j}-changed" if j < CHANGED else f"fp-{j}"}
        for j in range(SYMBOLS)
    ]
    await graph.query(
        "UNWIND $files AS f MERGE (n:Entity:File {fqn: f.fqn}) "
        "SET n.project_id = $pid, n.path = f.path, n.name = f.name",
        files=files, pid=PID,
    )
    await graph.query(
        "UNWIND $functions AS f MERGE (n:Entity:Function {fqn: f.fqn}) "
        "SET n.project_id = $pid, n.name = f.name, n.file_path = f.file_path, n.ast_fingerprint = f.fingerprint "
        "WITH n, f MATCH (file:File {fqn: f.file}) MERGE (file)-[:DEFINES]->(n)",
        functions=functions, pid=PID,
    )


async def test_one_delivery_of_every_entry_on_an_entity_answers_in_a_fixed_number_of_statements(
    graph: Neo4jRepository,
) -> None:
    features = [f"feat/{i}" for i in range(LINES)]
    stats = await sync_branches(
        graph, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
            *(BranchSpec(name=name, status="merged", parent="main") for name in features),
        ],
        merges=[MergeSpec(source=name, target="main") for name in features],
    )
    assert not stats.refused, stats.refused
    await _code(graph)
    entries = [f"{PID}::knowledge/note/{i}" for i in range(ENTRIES)]
    # The entries are written here in one statement; the product's write path indexes their label on
    # the first node, and a world without that index measures a scan the product never runs.
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    # The fields the claim writer reads off an entry, as `knowledge.create_knowledge` writes them,
    # and the title a related position is named by.
    await graph.query(
        "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.type = 'note', "
        "    k.title = 'title of ' + fqn",
        fqns=entries, pid=PID,
    )
    half = ENTRIES // 2
    old = await apply_claim_delta(
        graph, line=ReviewLine(PID, REPO, "main"),
        ops=[_op(half + i, entry) for i, entry in enumerate(entries[half:])],
    )
    assert (len(old.applied), old.refused, old.mismatched) == (half, [], [])
    replaced = {applied.entry_fqn: applied.claim_fqn for applied in old.applied}
    new = await apply_claim_delta(
        graph, line=ReviewLine(PID, REPO, "main"),
        ops=[
            _op(i, entry, (Supersession(replaced[entries[half + i]], "c2"),))
            for i, entry in enumerate(entries[:half])
        ],
    )
    assert (len(new.applied), new.refused, new.mismatched) == (half, [], [])

    started = time.monotonic()
    claims = await asyncio.wait_for(
        delivered_claims(
            graph, project_id=PID, line=visibility.ReaderLine(branch="main", repo_id=REPO), apply_branch_scope=True,
            entry_fqns=entries,
        ),
        timeout=DELIVERY_BOUND_S,
    )
    took = time.monotonic() - started
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nlines {LINES + 1}, entries {ENTRIES}, symbols {SYMBOLS}: delivery {took:.1f} s",
    )

    assert set(claims) == set(entries), "an entry holding a position on the reader's line arrived without it"
    current, superseded = entries[:half], entries[half:]
    assert {claims[e]["standing"] for e in current} == {"current"}
    assert {claims[e]["standing"] for e in superseded} == {"superseded"}
    labels = {e: claims[e]["label"]["kind"] for e in current}
    assert [e for e in current if labels[e] == "verified_on_other_code"] == [
        entries[i] for i in range(half) if any(j < CHANGED for j in _named(i))
    ], "a position checked on code the reader's line changed was told «checked on this code»"
    assert {labels[e] for e in current} == {"verified_on_code", "verified_on_other_code"}
    assert all(
        claims[entries[half + i]]["replaced_by"][0]["title"] == f"title of {entries[i]}" for i in range(half)
    ), "a replaced position did not name what replaced it"
    assert all(
        claims[entries[i]]["replaces"][0]["title"] == f"title of {entries[half + i]}" for i in range(half)
    )


async def test_the_ticket_history_of_every_entry_on_an_entity_is_one_statement(graph: Neo4jRepository) -> None:
    """Half the entries distilled from a ticket by its edge (the stand's most is one ticket an entry,
    2026-10-08), a quarter stamped without one and named by title and tag, a quarter a person wrote."""
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    await graph._ensure_label_index("Ticket")  # noqa: SLF001
    entries = [f"{PID}::knowledge/note/{i}" for i in range(ENTRIES)]
    half, quarter = ENTRIES // 2, ENTRIES // 4
    await graph.query(
        "UNWIND range(0, size($fqns) - 1) AS i WITH i, $fqns[i] AS fqn "
        "MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.type = 'note', "
        "    k.created_at = '2026-09-20T08:00:00+00:00', "
        "    k.provenance_source = CASE WHEN i < $half + $quarter THEN 'distill' ELSE 'session' END, "
        "    k.title = CASE WHEN i >= $half AND i < $half + $quarter "
        "              THEN 'Ticket #' + toString(i) + ': imported' ELSE 'title of ' + fqn END, "
        "    k.tags = CASE WHEN i >= $half AND i < $half + $quarter "
        "             THEN '[\"ticket_id=' + toString(i) + '\"]' ELSE '[]' END "
        "WITH k, i WHERE i < $half "
        "MERGE (t:Ticket {fqn: $pid + '::ticket/s/' + toString(i)}) "
        "SET t:Entity, t.project_id = $pid, t.external_id = toString(i), "
        "    t.updated_on = datetime('2026-09-14T00:00:00Z') "
        "MERGE (k)-[:DISTILLED_FROM]->(t)",
        fqns=entries, pid=PID, half=half, quarter=quarter,
    )
    statements: list[str] = []
    asked = graph.query

    async def counted(cypher: str, **params: object) -> list[dict[str, object]]:
        statements.append(cypher)
        return await asked(cypher, **params)

    graph.query = counted  # type: ignore[method-assign]
    started = time.monotonic()
    history = await asyncio.wait_for(ticket_history(graph, entries), timeout=DELIVERY_BOUND_S)
    took = time.monotonic() - started
    graph.query = asked  # type: ignore[method-assign]
    print(f"\nentries {ENTRIES}: ticket history {took:.2f} s in {len(statements)} statement(s)")  # noqa: T201

    assert len(statements) == 1, "one statement for the delivery, not one per entry"
    assert {history[e]["tickets"][0]["number"] for e in entries[:half]} == {str(i) for i in range(half)}
    assert all(history[e]["tickets"][0]["date"] == "2026-09-14" for e in entries[:half])
    assert [history[e]["tickets"][0]["number"] for e in entries[half:half + quarter]] == [
        str(i) for i in range(half, half + quarter)
    ], "a note stamped without an edge is named by its title and tag"
    assert not set(history) & set(entries[half + quarter:]), "an entry a person wrote is not history"


async def test_the_uncommitted_work_of_every_entry_on_an_entity_is_one_statement(graph: Neo4jRepository) -> None:
    """R-KR-55: a third of the entries wait for their work, a third were written over an unread tree, a
    third from a clean one — what is said beside them is one statement for the delivery."""
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    entries = [f"{PID}::knowledge/note/{i}" for i in range(ENTRIES)]
    third = ENTRIES // 3
    await graph.query(
        "UNWIND range(0, size($fqns) - 1) AS i WITH i, $fqns[i] AS fqn "
        "MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.type = 'note', "
        "    k.uncommitted_at = '2026-10-08T12:00:00+00:00', "
        "    k.uncommitted_state = CASE WHEN i >= $third AND i < 2 * $third THEN 'unknown' ELSE 'read' END, "
        "    k.uncommitted_over = 'abc1234', "
        "    k.uncommitted_files = CASE WHEN i < $third "
        "      THEN '{\"ai-council/f' + toString(i) + '.py\": {\"was\": \"fp\", \"work\": null}}' "
        "                          ELSE '{}' END",
        fqns=entries, pid=PID, third=third,
    )
    statements: list[str] = []
    asked = graph.query

    async def counted(cypher: str, **params: object) -> list[dict[str, object]]:
        statements.append(cypher)
        return await asked(cypher, **params)

    graph.query = counted  # type: ignore[method-assign]
    started = time.monotonic()
    marks = await asyncio.wait_for(written_over_uncommitted(graph, entries), timeout=DELIVERY_BOUND_S)
    took = time.monotonic() - started
    graph.query = asked  # type: ignore[method-assign]
    print(f"\nentries {ENTRIES}: uncommitted work {took:.2f} s in {len(statements)} statement(s)")  # noqa: T201

    assert len(statements) == 1, "one statement for the delivery, not one per entry"
    assert [marks[e]["files"] for e in entries[:third]] == [[f"ai-council/f{i}.py"] for i in range(third)]
    assert all(marks[e] == {"state": "unknown", "written_at": "2026-10-08"} for e in entries[third:2 * third])
    assert not set(marks) & set(entries[2 * third:]), "a clean tree is not news"
