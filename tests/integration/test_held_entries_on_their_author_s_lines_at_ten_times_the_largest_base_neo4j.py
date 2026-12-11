"""Held entries asked and settled on their author's lines at ten times the largest measured base, against a real Neo4j
(HK-D25, HK-7.43 part 4d-2b; R-KR-42).

What grows, from `tests/scale_profile.py`:

- the entries of the project — ten times the largest measured base, every one parked on the default line — which
  the step must look past to find the held ones (`claim_author_lines.HELD_AFTER_THE_BASE_CYPHER`);
- the lines of the project: every branch of the largest measured project, ten times (25 990); the step reads the
  served ones, and the applier names an author's lines among all of them (`claim_hold.KNOWN_LINES_CYPHER`);
- the held entries the default line did not release, each naming a line its author coded on — half of them served.

No measurement of how many entries are held exists yet (the state is new); one in thirty is taken, ten times
anything the stand holds (6 held entries on 2026-12-09).

WHAT TURNS IT RED: the project's entries read once per line rather than once per pass; a served line asked about
every held entry rather than those naming it; a standing request raised again; the author's lines looked up by a scan
of every branch of the installation rather than by the project's name index.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.claim_author_lines import raise_on_author_lines
from graph_service.domain.claim_hold import resolve_hold
from graph_service.domain.claim_reviews import REASON_OLD_BASE, Reading, SweepReport, review_state_fqn
from graph_service.domain.held import EntryLayer
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, HUGE_CRM, KNOWLEDGE_ENTRIES_LARGEST_BASE

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "e4e4e4e4-1111-2222-3333-444444444444"
REPO = "f4f4f4f4-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
LINES = HEADROOM * HUGE_CRM.branches
HELD = (ENTRIES + 29) // 30
#: The lines a pass serves, and the lines held entries name: held entry ``n`` names ``feat/(n % NAMED)`` — half of
#: them among the served.
SERVED = 300
NAMED = 2 * SERVED
#: The verdicts the applier settles in the measured stretch.
SETTLED = 200

#: Seconds for the step over this world, and for the applier's outcome over ``SETTLED`` verdicts. Measured 2026-12-09 on
#: a development machine under load 4–6: the step 9.3 s, the outcomes 1.6 s; the step reading the project's entries
#: once per served line took 35.3 s — red here.
STEP_BOUND_S = 25
SETTLE_BOUND_S = 30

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
    """A default line, every other line live with code newer than every entry, the project's entries parked on the
    default line — one in thirty held as the writer rule holds one (`EntryLayer.stamp`), with a code verdict on the
    default line that did not release it — and the lines the last pass served on the project's review state."""
    await repo._ensure_indexes()  # noqa: SLF001 — the product's own index path
    for label in ("KnowledgeEntry", "KnowledgeClaim", "ClaimReviewRequest", "Branch"):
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
            "    b.status = 'active', b.tip_sha = 'c' + toString(i), b.tip_committed_at = $at",
            start=start, end=min(start + 2_000, LINES), pid=PID, repo=REPO, at=committed,
        )
    stamp = EntryLayer(held_reason="held", line_unmeasured="not measured", held_author_lines=("x",)).stamp(
        (datetime.now(UTC) - timedelta(days=2)).isoformat(),
    )
    for start in range(0, ENTRIES, 1_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MATCH (main:Branch {fqn: $main}) "
            "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "SET k:Entity, k.project_id = $pid, k.title = 'entry ' + toString(i), k.type = 'note', "
            "    k.content_hash = 'h1', k.updated_at = datetime() - duration('P2D'), k.content = 'what it says' "
            "MERGE (k)-[a:ANCHORED_IN]->(main) SET a.anchor_state = 'anchored', a.commit_sha = 'c-main' "
            "WITH k, i, main WHERE i % 30 = 0 "
            "SET k.held_reason = $reason, k.held_at = $at, k.line_unmeasured = $mark, "
            "    k.held_author_lines = '[\"feat/' + toString((i / 30) % $named) + '\"]' "
            "MERGE (c:KnowledgeClaim {fqn: $pid + '::claim/' + toString(i)}) "
            "SET c:Entity, c.project_id = $pid, c.entry_fqn = k.fqn, c.entry_hash = 'h1', "
            "    c.kind = 'code_description', c.verified_commit = 'c-main' "
            "MERGE (k)-[:HAS_CLAIM]->(c) MERGE (c)-[:CLAIMED_ON]->(main)",
            start=start, end=min(start + 1_000, ENTRIES), pid=PID, main=MAIN, named=NAMED,
            reason=stamp["held_reason"], at=stamp["held_at"], mark=stamp["line_unmeasured"],
        )
    served = [f"{PID}::branch/{REPO}/feat/{i}" for i in range(SERVED)]
    await repo.query(
        "MERGE (s:KnowledgeReviewState {fqn: $fqn}) SET s:Entity, s.project_id = $pid, s.lines_worked_on = $served",
        fqn=review_state_fqn(PID), pid=PID, served=[MAIN, *served],
    )


async def test_the_step_and_the_applier_s_outcome_stay_bounded(graph: Neo4jRepository) -> None:
    await _world(graph)
    expected = sum(1 for n in range(HELD) if n % NAMED < SERVED)

    started = time.monotonic()
    report = SweepReport(enabled_at="")
    await raise_on_author_lines(graph, project_id=PID, reading=Reading({}), report=report, quiet_window=timedelta(0))
    took = time.monotonic() - started
    assert took < STEP_BOUND_S, f"the step took {took:.1f} s"
    assert report.found == {REASON_OLD_BASE: expected}, report.found
    assert report.raised == expected

    again = SweepReport(enabled_at="")
    await raise_on_author_lines(graph, project_id=PID, reading=Reading({}), report=again, quiet_window=timedelta(0))
    assert again.found == {}, "a standing request was raised again"

    started = time.monotonic()
    for n in range(SETTLED):
        name = f"feat/{n % NAMED}"
        line = {"fqn": f"{PID}::branch/{REPO}/{name}", "repo_id": REPO, "name": name, "is_base": False}
        words = await resolve_hold(
            graph, entry_fqn=f"{PID}::knowledge/note/{n * 30}", answer={"still_holds": "no", "what": "it differs"},
            checked_sha="c1", line=line,
        )
        assert "stays held" in words, words
    settled = time.monotonic() - started
    assert settled < SETTLE_BOUND_S, f"settling {SETTLED} verdicts took {settled:.1f} s"
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\n{ENTRIES} entries, {HELD} held, {LINES + 1} lines, {SERVED} served: step {took:.1f} s raising {expected}; "
        f"{SETTLED} outcomes settled in {settled:.1f} s",
    )
