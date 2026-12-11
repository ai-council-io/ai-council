"""The knowledge review journal at ten times the largest measured volume, on a real Neo4j (KC-2.7,
KR-32, R-KR-42).

`claim_journal.list_claim_deltas` answers the journal a page at a time, and since KR-32 the journal
is one feed of two kinds: every delta the applier wrote and every verdict held because its second
opinion did not confirm it. What grows, each from `tests/scale_profile.py`:

- the deltas — at most one per position, every live entry of a project holding one (the largest
  base, 3 350; here 33 500), each written by the applier's own writer `claims.apply_claim_delta`;
- the held verdicts — at most every request a project ever had answered (the largest, 11 513 on
  ai_council; here 115 130), each a `ClaimReviewRequest` answered with `application` "held", one in
  seven still spelled "proposed" as rows written before KR-32 are.

The property held is that a page of the merged feed is the right page and is cut before it is read
out: the two kinds come out in one order — newest first, by the time each was applied or answered —
with one total, the last page as deep as the first, and a line's journal only that line's; and the
page statement seeks the held half by the index of its shape and builds no row before the cut. Ways
to break it, each seen red here (2026-11-06, on copies of graph-service):

- the held half left out of the page — red on the first page's kinds;
- a stored "proposed" no longer read as held — red on the total;
- the feed ordered by address instead of time — red on the first page;
- every row projected before the cut, or either half read without its project's index — red on the PLAN
  (`EXPLAIN` of the page statement), not on time: both answered every page here in 0.3-1.6 s, as
  the shipped form does, so a deadline cannot tell them apart and none is claimed.

What it does not hold: the order of rows with ONE time inside a page — the applier stamps each delta
with its own moment, so this world has no ties; that is held by
`tests/unit/test_graph_service/test_a_held_verdict_waits_for_nobody.py`. The timings print with `-s`.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import branch_fqn, upsert_branch
from graph_service.domain.claim_journal import JOURNAL_OP_HELD, JOURNAL_PAGE_CYPHER, Page, list_claim_deltas
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import APPLICATION_HELD, REQUEST_ANSWERED
from graph_service.domain.claims import ClaimContent, ClaimOp, CodeCheck, apply_claim_delta
from graph_service.repository import Neo4jRepository, with_reading_posture
from neo4j import AsyncDriver, AsyncGraphDatabase

from tests.neo4j_work import plan_operators
from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRIES_LARGEST_BASE, REVIEW_REQUESTS_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "eeeeeeee-1111-2222-3333-444444444444"
REPO = "ffffffff-1111-2222-3333-444444444444"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
HELD = HEADROOM * REVIEW_REQUESTS_LARGEST
#: The applier writes a pass of at most this many positions (`claim_application.APPLY_LIMIT`).
DELTA = 2_000
#: Held requests written per statement.
CHUNK = 10_000
PAGE = 50
#: Seconds for one page of the journal. A deadline: a feed that builds every row before it cuts the
#: page, or reads the held half without its index, does not finish inside it at this volume.
DEADLINE_S = 20
#: Every held verdict is answered after every delta is applied (deltas carry the clock of their
#: write, the held ones a fixed later day), so the order of the feed is known before it is read.
HELD_DAY = "2099-01-01T00:00:00"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    """A bare driver for `EXPLAIN`: the repository answers rows, not plans."""
    bare = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    try:
        yield bare
    finally:
        await bare.close()


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            # The indexes the product creates at start: the held half seeks requests by (project,
            # status), and a world without that index measures a scan the product never runs.
            await repo._ensure_indexes()  # noqa: SLF001
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _add(entry: str, i: int) -> ClaimOp:
    return ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1",
        content=ClaimContent(kind="code_description", check=CodeCheck(commit=f"c-{i}")),
    )


def _desc(at: str) -> tuple[int, ...]:
    """A sort key putting a later ISO time first."""
    return tuple(-ord(ch) for ch in at)


def _held_fqn(i: int) -> str:
    return f"{PID}::claim-review/held-{i:06d}"


async def _paged(coro: object, what: str) -> Page:
    started = time.monotonic()
    answer = await asyncio.wait_for(coro, timeout=DEADLINE_S)  # type: ignore[arg-type]
    print(f"  {what}: {time.monotonic() - started:.2f} s")  # noqa: T201 — the measurement this test exists to take, read with -s
    return answer  # type: ignore[no-any-return]


def _cut(plan: dict[str, Any]) -> dict[str, Any] | None:
    """The operator that cuts the page — the first Top, Skip or Limit from the root."""
    if str(plan.get("operatorType", "")).split("@")[0] in {"Top", "PartialTop", "Skip", "Limit"}:
        return plan
    return next((cut for child in plan.get("children", ()) if (cut := _cut(child)) is not None), None)


async def _page_plan(driver: AsyncDriver, line: str) -> dict[str, Any]:
    """The plan of the page statement on this world's statistics, as the product sends it."""
    params = {"pid": PID, "line": line, "entry": "", "answered": REQUEST_ANSWERED,
              "held": [APPLICATION_HELD, "proposed"], "offset": 0, "limit": PAGE}
    async with driver.session(database="neo4j") as session:
        result = await session.run(
            cast("LiteralString", f"EXPLAIN {JOURNAL_PAGE_CYPHER}"), with_reading_posture(params),
        )
        planned = (await result.consume()).plan
    assert planned, "EXPLAIN returned no plan"
    return dict(planned)


async def _write_held(graph: Neo4jRepository, entries: list[str], line: str) -> None:
    """HELD answered requests, as the record path leaves them once the applier judged them held."""
    answer = json.dumps({"form": "code", "still_holds": "yes"})
    for start in range(0, HELD, CHUNK):
        await graph.query(
            "UNWIND range($start, $end - 1) AS i "
            "WITH i, $pid + '::claim-review/held-' + right('00000' + toString(i), 6) AS fqn "
            "CREATE (r:ClaimReviewRequest:Entity {fqn: fqn}) "
            "SET r.project_id = $pid, r.status = $answered, r.line_fqn = $line, "
            "    r.entry_fqn = $entries[i % size($entries)], r.answer = $answer, r.tier = 'short', "
            "    r.held_because = ['the second opinion disagreed'], "
            "    r.application = CASE WHEN i % 7 = 0 THEN 'proposed' ELSE $held END, "
            "    r.answered_at = $day + '.' + right('00000' + toString(i), 6) + '+00:00'",
            start=start, end=min(start + CHUNK, HELD), pid=PID, answered=REQUEST_ANSWERED, line=line,
            entries=entries, answer=answer, held=APPLICATION_HELD, day=HELD_DAY,
        )


async def test_a_page_of_the_journal_costs_a_page_with_both_kinds_in_one_order(
    graph: Neo4jRepository, driver: AsyncDriver,
) -> None:
    await upsert_branch(graph, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                        tip_sha="c-main")
    line = branch_fqn(PID, REPO, "main")
    entries = [f"{PID}::knowledge/note/{i:05d}" for i in range(ENTRIES)]
    # The entries are written here in one statement; the product's write path indexes their label on
    # the first node, and a world without that index measures a scan the product never runs.
    await graph._ensure_label_index("KnowledgeEntry")  # noqa: SLF001 — what the write path creates
    await graph._ensure_label_index("ClaimReviewRequest")  # noqa: SLF001 — what the write path creates
    await graph.query(
        "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.type = 'note', k.title = fqn",
        fqns=entries, pid=PID,
    )
    started = time.monotonic()
    for start in range(0, ENTRIES, DELTA):
        outcome = await apply_claim_delta(
            graph, line=ReviewLine(PID, REPO, "main"),
            ops=[_add(entry, start + i) for i, entry in enumerate(entries[start:start + DELTA])],
        )
        assert not outcome.refused and not outcome.mismatched, (outcome.refused[:3], outcome.mismatched[:3])
    await _write_held(graph, entries, line)
    print(f"\ndeltas {ENTRIES}, held {HELD}: written in {time.monotonic() - started:.1f} s")  # noqa: T201

    total = ENTRIES + HELD
    first = await _paged(list_claim_deltas(graph, project_id=PID, limit=PAGE), "first page of the journal")
    last = await _paged(
        list_claim_deltas(graph, project_id=PID, offset=total - PAGE, limit=PAGE), "last page of the journal",
    )
    seam = await _paged(
        list_claim_deltas(graph, project_id=PID, offset=HELD - PAGE // 2, limit=PAGE), "the page where the kinds meet",
    )
    on_line = await _paged(
        list_claim_deltas(graph, project_id=PID, line_fqn=line, offset=HELD - PAGE // 2, limit=PAGE),
        "the same page of the line's journal",
    )
    elsewhere = await _paged(
        list_claim_deltas(graph, project_id=PID, line_fqn=f"{line}-elsewhere", limit=PAGE), "another line's journal",
    )

    assert first.total == total and last.total == total, (first.total, last.total, total)
    # Newest first: the held verdicts were answered after every delta, the last one first.
    assert [r["fqn"] for r in first.rows] == [_held_fqn(HELD - 1 - i) for i in range(PAGE)]
    assert {r["op"] for r in first.rows} == {JOURNAL_OP_HELD}
    assert all(r["held_because"] == ["the second opinion disagreed"] for r in first.rows), first.rows[0]
    # A row stored as "proposed" before KR-32 is a held row like the rest.
    assert _held_fqn(HELD - 1 - (HELD - 1) % 7) in [r["fqn"] for r in first.rows]
    # The deepest page is the oldest deltas — the order runs across both kinds to the end.
    assert len(last.rows) == PAGE and {r["op"] for r in last.rows} == {"add"}, {r["op"] for r in last.rows}
    # Inside a page the order is the cut's: newest first, a tie by address ascending (the applier
    # writes a pass of deltas at one moment).
    assert [(r["applied_at"], r["fqn"]) for r in last.rows] == sorted(
        ((r["applied_at"], r["fqn"]) for r in last.rows), key=lambda pair: (_desc(pair[0]), pair[1]),
    )
    # Where the kinds meet: the oldest held verdicts, then the newest deltas, in one page.
    kinds = [r["op"] for r in seam.rows]
    assert kinds == [JOURNAL_OP_HELD] * (PAGE // 2) + ["add"] * (PAGE - PAGE // 2), kinds
    assert [r["fqn"] for r in seam.rows[: PAGE // 2]] == [_held_fqn(PAGE // 2 - 1 - i) for i in range(PAGE // 2)]
    assert [r["fqn"] for r in on_line.rows] == [r["fqn"] for r in seam.rows]
    assert on_line.total == total and elsewhere.total == 0 and not elsewhere.rows

    # The form the page statement runs in on this world's statistics.
    plan = await _page_plan(driver, line)
    operators = plan_operators(plan)
    assert any(op.startswith("NodeIndexSeek") and "ClaimReviewRequest" in op and "status" in op for op in operators), (
        "the held half is not sought by the request index of its shape:\n" + "\n".join(operators)
    )
    # The delta half by the project's own index: a label scan reads every project's deltas, and on the
    # stand (2026-11-06, 3 931 deltas of which 3 347 ai_council's) the planner chose one unpinned.
    assert any(op.startswith("NodeIndexSeek") and "ClaimDelta(project_id, applied_at)" in op for op in operators), (
        "the delta half is not sought by the project's delta index:\n" + "\n".join(operators)
    )
    cut = _cut(plan)
    assert cut is not None, "no operator cuts the page:\n" + "\n".join(operators)
    built = [op for op in plan_operators(cut) if "properties(" in op or "held_because" in op]
    assert not built, "rows are built before the page is cut — for every row of the project:\n" + "\n".join(built)
