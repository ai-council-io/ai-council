"""The step that asks about conflicting texts, at ten times the largest measured base, against a real Neo4j
(ADR-233 BR-D5, BR-4.6b-2a; R-KR-42).

What grows, from `tests/scale_profile.py`:

- the entries of the project — ten times the largest measured base, every one on the default line — of which the step
  chooses a text only for those with a revision (`claim_revision_conflicts.CONFLICTS_ON_LINE_CYPHER`);
- the lines of the project: every branch of the largest measured project, ten times (25 990); the step asks only the
  ones the last pass served, each with its own scope (`claim_line_text.line_text_scope`).

How many entries of a real base carry a revision is not measured here: the base is planted one revision deep in every
ten texts, each on the default line. Texts of one line are
never in conflict (BR-D5); the known answer is one conflict, planted: an entry two branches edited, both merged into the
default line — so a step that found nothing at all would be red here too.

WHAT TURNS IT RED: every line of the project asked rather than the served ones; the text chosen for every entry of a
line rather than those with a revision.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.claim_reviews import SweepReport, review_state_fqn
from graph_service.domain.claim_revision_conflicts import REASON_REVISION_CONFLICT, raise_revision_conflicts
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, HUGE_CRM, KNOWLEDGE_ENTRIES_LARGEST_BASE

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "e5e5e5e5-1111-2222-3333-444444444444"
REPO = "f5f5f5f5-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
LINES = HEADROOM * HUGE_CRM.branches
REVISED_EVERY = 10
#: The lines the last pass served, the default line among them.
SERVED = 300

#: Seconds for the step over this world. Measured 2026-12-09 on a development machine under load: 8.4 s; the step
#: asking every line of the project rather than the served ones went past this bound (red here).
STEP_BOUND_S = 60

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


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


async def _world(repo: Neo4jRepository) -> None:
    """A default line and every other line live, the project's entries anchored on the default line — one in ten with
    a revision anchored there too — and the lines the last pass served on the project's review state."""
    await repo._ensure_indexes()  # noqa: SLF001 — the product's own index path
    for label in ("KnowledgeEntry", "KnowledgeRevision", "ClaimReviewRequest", "Branch"):
        await repo._ensure_label_index(label)  # noqa: SLF001
    await repo.query("CALL db.awaitIndexes(300)")
    committed = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    await repo.query(
        "MERGE (b:Branch {fqn: $main}) SET b:Entity, b.project_id = $pid, b.repo_id = $repo, b.name = 'main', "
        "b.status = 'active', b.is_base = 'true', b.is_default = 'true', b.tip_sha = 'c-main', "
        "b.tip_committed_at = $at",
        main=MAIN, pid=PID, repo=REPO, at=committed,
    )
    for start in range(0, LINES, 2_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MERGE (b:Branch {fqn: $pid + '::branch/' + $repo + '/feat/' + toString(i)}) "
            "SET b:Entity, b.project_id = $pid, b.repo_id = $repo, b.name = 'feat/' + toString(i), "
            "    b.status = 'active', b.tip_sha = 'c' + toString(i), b.tip_committed_at = $at "
            "WITH b MATCH (main:Branch {fqn: $main}) MERGE (b)-[:BRANCHED_FROM]->(main)",
            start=start, end=min(start + 2_000, LINES), pid=PID, repo=REPO, at=committed, main=MAIN,
        )
    for start in range(0, ENTRIES, 1_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MATCH (main:Branch {fqn: $main}) "
            "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "SET k:Entity, k.project_id = $pid, k.title = 'entry ' + toString(i), k.type = 'note', "
            "    k.content_hash = 'h1', k.updated_at = datetime() - duration('P2D'), k.content = 'what it says', "
            "    k.content_chars = 12 "
            "MERGE (k)-[a:ANCHORED_IN]->(main) SET a.anchor_state = 'anchored', a.incarnation = '1' "
            "WITH k, i, main WHERE i % $every = 0 "
            "SET k.revision_seq = 1 "
            "MERGE (r:KnowledgeRevision {fqn: k.fqn + '@1'}) "
            "SET r.project_id = $pid, r.entry_fqn = k.fqn, r.revision = 1, r.title = k.title, "
            "    r.content = 'what it said', r.content_hash = 'h0', r.based_on = '[]', r.created_at = $at, "
            "    r.tombstone = 'false' "
            "MERGE (r)-[:REVISION_OF]->(k) "
            "MERGE (r)-[b:ANCHORED_IN]->(main) SET b.anchor_state = 'anchored', b.incarnation = '1'",
            start=start, end=min(start + 1_000, ENTRIES), pid=PID, main=MAIN, every=REVISED_EVERY, at=committed,
        )
    await _a_conflict(repo, committed)
    served = [f"{PID}::branch/{REPO}/feat/{i}" for i in range(SERVED - 1)]
    await repo.query(
        "MERGE (s:KnowledgeReviewState {fqn: $fqn}) SET s:Entity, s.project_id = $pid, s.lines_worked_on = $served",
        fqn=review_state_fqn(PID), pid=PID, served=[MAIN, *served],
    )


async def _a_conflict(repo: Neo4jRepository, at: str) -> None:
    """Entry ``conflict`` written on the default line at observation 1, edited on ``feat/0`` and ``feat/1`` from that
    text, the two merged into the default line at observations 5 and 6: the default line reads ``feat/1``'s text and
    names ``feat/0``'s as its rival (`revision_select._winner_and_conflict`)."""
    await repo.query(
        "MATCH (main:Branch {fqn: $main}) "
        "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/conflict'}) "
        "SET k:Entity, k.project_id = $pid, k.title = 'the disputed entry', k.type = 'note', k.content_hash = 'h1', "
        "    k.updated_at = datetime() - duration('P2D'), k.content = 'as written', k.content_chars = 10, "
        "    k.revision_seq = 2 "
        "MERGE (k)-[a:ANCHORED_IN]->(main) SET a.anchor_state = 'anchored', a.incarnation = '1', a.point_seq = 1 "
        "WITH k, main UNWIND [0, 1] AS n "
        "MATCH (line:Branch {fqn: $pid + '::branch/' + $repo + '/feat/' + toString(n)}) "
        "MERGE (line)-[m:MERGED_INTO]->(main) SET m.merge_seq = 5 + n "
        "MERGE (r:KnowledgeRevision {fqn: k.fqn + '@' + toString(n + 1)}) "
        "SET r.project_id = $pid, r.entry_fqn = k.fqn, r.revision = n + 1, r.title = k.title, "
        "    r.content = 'edited on feat/' + toString(n), r.content_hash = 'h-feat-' + toString(n), "
        "    r.based_on = '[\"h1\"]', r.created_at = $at, r.tombstone = 'false' "
        "MERGE (r)-[:REVISION_OF]->(k) "
        "MERGE (r)-[b:ANCHORED_IN]->(line) SET b.anchor_state = 'anchored', b.incarnation = '1', b.point_seq = 1",
        main=MAIN, pid=PID, repo=REPO, at=at,
    )


async def test_the_step_stays_bounded_and_finds_the_one_conflict(graph: Neo4jRepository) -> None:
    await _world(graph)

    started = time.monotonic()
    report = SweepReport(enabled_at="")
    await raise_revision_conflicts(graph, project_id=PID, report=report, quiet_window=timedelta(0))
    took = time.monotonic() - started

    assert took < STEP_BOUND_S, f"the step took {took:.1f} s"
    assert (report.found, report.raised, report.closed) == ({REASON_REVISION_CONFLICT: 1}, 1, 0), report
    rows = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) RETURN r.entry_fqn AS e, r.line_fqn AS line, "
        "r.entry_hash AS h, r.other_entry_fqn AS o", pid=PID,
    )
    entry = f"{PID}::knowledge/note/conflict"
    assert [dict(r) for r in rows] == [{"e": entry, "line": MAIN, "h": "h-feat-1", "o": f"{entry}@1"}], rows
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\n{ENTRIES} entries, {ENTRIES // REVISED_EVERY} with a revision, {LINES + 1} lines, {SERVED} served: "
        f"step {took:.1f} s",
    )
