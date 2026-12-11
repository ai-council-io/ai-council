"""The reviewer's measurement drawn at ten times the largest measured base, on a real Neo4j
(R-KR-20, KC-2.6, KC-2.10, R-KR-42).

What grows, each from `tests/scale_profile.py`:

- the live entries a base holds (keycloak 3 022; here 30 220);
- the supersessions it declares (ai_council 38; here 380), each written by the product's own
  `supersessions.declare_supersession`;
- the pairs the contradiction judge acquitted (northwind-dwh 348; here 3 480), planted in its cache's
  shape and kept by the product's own start-up retirement (`curation_retirement`, KC-2.21);
- the review requests that give a probe its line (ai_council 11 513, at most 65 on one entry; here
  115 130 and more, 650 on each entry of the set's tail — KC-2.37), every one raised by `claim_reviews._raise`
  as the sweep raises them: one live request an entry, and the tail's history as rounds of later
  states, each round obsoleting the one before. A request count bound to the entry count (one each)
  measured a queue without history, which the live base outgrew fifteenfold;
- the code each entry is about and the position detection 0 wrote of it (KC-2.6): every entry
  documents a function, every entry no declaration replaces holds a position of that code — the code
  task's candidates, read from 29 460 positions to find `CODE_HOLDS_MAX`;
- what each entry was written against (KC-2.29): its file as the line had it, in the shape
  `uncommitted.record_written_over` writes (pinned there by
  `test_every_file_the_entry_is_about_is_kept_as_the_entry_saw_it`) — the files the draw resolves on
  the line to keep only entries written with their code.

`claim_review_calibration.build_calibration` draws one set from all of it. The property held is the
set's ceiling, which no smaller base reaches: the code probes first — every declared-replaced entry
(380) and `CODE_HOLDS_MAX` that hold — then declared replacements, one pair task each (380, KC-2.19),
then acquitted pairs until `CALIBRATION_MAX_PROBES` (1 000) — reviewer time is what a probe costs,
whatever it asks, and a set past the ceiling holds a slot for days. A draw that keeps filling past the ceiling
is red here; so is one that does not finish inside `DEADLINE_S`. The timing prints with `-s`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_review_calibration import (
    CALIBRATION_MAX_PROBES,
    CODE_HOLDS_CYPHER,
    CODE_HOLDS_MAX,
    CODE_HOLDS_SCAN,
    DIFF_TWINS_MAX,
    PROBE_CODE_HOLDS_WITH_DIFF,
    build_calibration,
)
from graph_service.domain.claim_reviews import REASON_ENTRY_CHANGED, RequestSpec, _raise
from graph_service.domain.curation_retirement import retire_curation_records
from graph_service.domain.supersessions import declare_supersession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.judge_records import JudgedPair, plant_verdicts
from tests.scale_profile import (
    CONTRADICTION_VERDICTS_LARGEST,
    DECLARED_SUPERSESSIONS_LARGEST,
    HEADROOM,
    KNOWLEDGE_ENTRIES_LARGEST_BASE,
    REVIEW_REQUESTS_LARGEST,
    REVIEW_REQUESTS_PER_ENTRY_MAX,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "abababab-1111-2222-3333-444444444444"
REPO = "cdcdcdcd-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
DECLARED = HEADROOM * DECLARED_SUPERSESSIONS_LARGEST
ACQUITTED = HEADROOM * CONTRADICTION_VERDICTS_LARGEST
REQUESTS = HEADROOM * REVIEW_REQUESTS_LARGEST
#: The most requests one entry holds: its live one and the states raised and obsoleted before it.
PER_ENTRY = HEADROOM * REVIEW_REQUESTS_PER_ENTRY_MAX
#: The entries carrying that history — the first ones, which the set draws (the declarations' both
#: sides), so the line read meets the longest histories there are: enough of them that every entry's
#: live request and the tail's history reach `REQUESTS`.
TAIL = -(-(REQUESTS - ENTRIES) // (PER_ENTRY - 1))
T0 = datetime(2026, 10, 6, 6, 0, tzinfo=UTC).isoformat()
#: Functions the entries document — one per ten entries, as many entries share a module's code.
FUNCTIONS = ENTRIES // 10
#: Seconds for one draw. A deadline: a draw that does not finish inside it is red.
DEADLINE_S = 60

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-20", "R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            # The indexes the product creates at start: the line read finds an entry's requests by
            # (project, entry) there, and a world without them measures a scan the product never runs.
            await repo._ensure_indexes()  # noqa: SLF001
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _fqn(i: int) -> str:
    return f"{PID}::knowledge/note/{i:05d}"


def _hash(i: int) -> str:
    return f"h-{i:05d}"


async def test_a_draw_over_ten_times_the_largest_base_stops_at_its_ceiling(graph: Neo4jRepository) -> None:
    await _entries(graph)
    # Declarations over the first 2 x DECLARED entries: entry 2j is replaced by 2j + 1.
    for j in range(DECLARED):
        await declare_supersession(graph, PID, _fqn(2 * j), _fqn(2 * j + 1), "replaced", T0)
    # Acquittals over the next 2 x ACQUITTED entries, none of them touched by a declaration.
    first = 2 * DECLARED
    await plant_verdicts(graph, PID, [
        JudgedPair(_fqn(first + 2 * j), _hash(first + 2 * j), _fqn(first + 2 * j + 1), _hash(first + 2 * j + 1))
        for j in range(ACQUITTED)
    ], T0)
    retired = await retire_curation_records(graph)
    assert retired.acquittals_kept == ACQUITTED
    requests = await _requests(graph)
    await _code(graph)
    # What the pool read hands back: bounded by CODE_HOLDS_SCAN whatever the base holds — half of its
    # 29 460 positions carry a live verdict and all are candidates since KC-2.30, and a draw that read
    # them all still finishes inside the deadline here (5.7 s against 3.9 s, 2026-10-14).
    pool_rows: list[int] = []
    real_query = graph.query

    async def counting(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        rows = await real_query(cypher, **params)
        if cypher == CODE_HOLDS_CYPHER:
            pool_rows.append(len(rows))
        return rows

    graph.query = counting  # type: ignore[method-assign]
    started = time.monotonic()
    try:
        report = await asyncio.wait_for(build_calibration(graph, PID), timeout=DEADLINE_S)
    finally:
        graph.query = real_query  # type: ignore[method-assign]
    took = time.monotonic() - started
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nentries {ENTRIES}, declared {DECLARED}, acquitted {ACQUITTED}, requests {requests} "
        f"(at most {PER_ENTRY} on one entry): draw {took:.1f} s, {report.probes} probes",
    )

    assert requests >= REQUESTS, f"the world holds {requests} requests, not ten times the largest base's"
    assert report.built, report.reason
    assert pool_rows == [CODE_HOLDS_SCAN], f"the pool read handed back {pool_rows} rows, not its bound"
    assert report.code_outdated == DECLARED, "every declared-replaced entry bound to code is asked"
    assert report.code_holds == CODE_HOLDS_MAX, "the entries that hold stop at their bound"
    assert report.replaced == DECLARED, "every declaration is measured as one pair task"
    assert report.probes == CALIBRATION_MAX_PROBES, "the set stops at its ceiling, code probes included"
    assert report.judged == CALIBRATION_MAX_PROBES - DECLARED - DECLARED - CODE_HOLDS_MAX - DIFF_TWINS_MAX
    twins = await graph.query(
        "MATCH (p:ClaimReviewProbe {project_id: $pid, kind: $kind}) RETURN count(p) AS n",
        pid=PID, kind=PROBE_CODE_HOLDS_WITH_DIFF,
    )
    assert twins[0]["n"] == DIFF_TWINS_MAX, "the twins asked with a diff stop at their bound (R-KR-08)"
    assert report.without_line == 0
    written = await graph.query(
        "MATCH (p:ClaimReviewProbe {project_id: $pid}) RETURN count(p) AS n", pid=PID,
    )
    assert written[0]["n"] == CALIBRATION_MAX_PROBES


async def _entries(graph: Neo4jRepository) -> None:
    """The base's line and its `ENTRIES` entries. The entries are written in one statement; the product's
    write path indexes their label on the first node, and a world without that index measures a scan the
    product never runs."""
    await upsert_branch(graph, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                        tip_sha="c-main")
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "WITH i, $pid + '::knowledge/note/' + right('0000' + toString(i), 5) AS fqn "
        "MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.type = 'note', k.title = fqn, k.content = 'x', "
        "    k.content_hash = 'h-' + right('0000' + toString(i), 5)",
        n=ENTRIES, pid=PID,
    )


async def _requests(graph: Neo4jRepository) -> int:
    """Every request the sweep would have raised, by the sweep's own write (`_raise`): one live request
    an entry, then the tail's history — round after round of a later state of the same entry, each
    obsoleting the request before it, as a change to an entry's code does. Returns how many there are."""
    await _raise(graph, PID, [_state(i, 0) for i in range(ENTRIES)], T0)
    for round_ in range(1, PER_ENTRY):
        await _raise(graph, PID, [_state(i, round_) for i in range(TAIL)], T0)
    rows = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WITH r.entry_fqn AS e, count(*) AS n "
        "RETURN sum(n) AS requests, max(n) AS most",
        pid=PID,
    )
    assert rows[0]["most"] == PER_ENTRY, "the tail's history is what one entry holds at most, times ten"
    return int(rows[0]["requests"])


def _state(i: int, round_: int) -> RequestSpec:
    """Entry ``i``'s request for the ``round_``-th state of its code — a new state, so a new request."""
    return RequestSpec(entry_fqn=_fqn(i), line_fqn=MAIN, incarnation="1", entry_hash=_hash(i),
                       code_signature=f"code-{round_}", reasons=(REASON_ENTRY_CHANGED,), not_before=T0)


async def _code(graph: Neo4jRepository) -> None:
    """Each entry documents a function; each entry no declaration replaces holds the position the sweep
    writes (detection 0) of that function as it still is; the line's code is newer than every
    declaration."""
    await graph._ensure_label_index("Function")  # noqa: SLF001 — what the write path creates
    await graph._ensure_label_index("KnowledgeClaim")  # noqa: SLF001
    await graph.query("CALL db.awaitIndexes(300)")
    await graph.query("MATCH (b:Branch {fqn: $b}) SET b.tip_committed_at = '2026-10-07T00:00:00+00:00'", b=MAIN)
    await graph.query(
        "UNWIND range(0, $n - 1) AS j "
        "MERGE (f:Function {fqn: $pid + '::python_function/m.f' + toString(j)}) "
        "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.name = 'f' + toString(j), "
        "    f.file_path = 'repo/m' + toString(j / 50) + '.py', f.ast_fingerprint = 'fp-' + toString(j)",
        n=FUNCTIONS, pid=PID,
    )
    await graph.query(
        "UNWIND range(0, ($n - 1) / 50) AS m "
        "MERGE (f:Entity:File {fqn: $pid + '::file/repo/m' + toString(m) + '.py'}) "
        "SET f.project_id = $pid, f.path = 'repo/m' + toString(m) + '.py', f.name = 'm' + toString(m) + '.py', "
        "    f.file_fingerprint = 'fp-file-' + toString(m)",
        n=FUNCTIONS, pid=PID,
    )
    for start in range(0, ENTRIES, 5_000):
        await graph.query(
            "UNWIND range($start, $end - 1) AS i "
            "MATCH (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + right('0000' + toString(i), 5)}) "
            "MATCH (f:Function {fqn: $pid + '::python_function/m.f' + toString(i % $n)}) "
            "MERGE (k)-[:DOCUMENTS]->(f) "
            "SET k.uncommitted_state = 'read', k.uncommitted_over = 'c-main', "
            "    k.written_against = '{\"repo/m' + toString((i % $n) / 50) "
            "    + '.py\": \"fp-file-' + toString((i % $n) / 50) + '\"}' "
            "WITH k, i WHERE i >= $first "
            "MATCH (b:Branch {fqn: $main}) "
            "MERGE (c:KnowledgeClaim {fqn: k.fqn + '@main'}) "
            # Half of them carry a live verdict (KC-2.30): an entry is known to hold by what it was written
            # against, whatever the live review said — the pool is read across both.
            "SET c:Entity, c.project_id = $pid, c.kind = CASE WHEN i % 2 = 0 THEN '' ELSE 'code_description' END, "
            "    c.entry_hash = k.content_hash, "
            "    c.verified_commit = 'c-main', c.archived_at = '', "
            "    c.verified_fingerprints = '{\"python_function/m.f' + toString(i % $n) + '\": \"fp-' "
            "                              + toString(i % $n) + '\"}' "
            "MERGE (k)-[:HAS_CLAIM]->(c) MERGE (c)-[on:CLAIMED_ON]->(b) SET on.incarnation = '1'",
            start=start, end=min(start + 5_000, ENTRIES), pid=PID, n=FUNCTIONS, first=2 * DECLARED, main=MAIN,
        )

