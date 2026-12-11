"""The old base queued at ten times the largest measured base, against a real Neo4j (ADR-195, amendment
KC-3.1, R-KR-07, R-KR-42).

What grows, from `tests/scale_profile.py`:

- the entries of a base, none with a verdict: ten times the largest measured base, half anchored on the
  base line and half on the branches merged into it — the old base is walked from the line by both;
- the lines a base line reads: every branch merged into it (huge-crm: 2 599; here 25 990);
- the delivery counts handed over: one for every entry, each different — more than the 5 000 rows
  telemetry ever answers (`MAX_ACCESS_ROWS`), so the order is judged on every entry;
- the requests the scope must look past: every pass after the first finds the old-base requests the
  earlier passes raised, standing, and must not raise them again.

WHAT TURNS IT RED: the old base raised in one pass (the per-pass bound, and the budget the sweep has); a
pass that raises any but the most delivered of what is left; the scope read from every entry, or every
request, per entry; a standing request raised again; the remainder not named; the standing requests'
counts not rewritten. KC-2.35 adds: the form of every verdict the old code left read through its
journal entry by entry without an index, or a second time each pass; a whole-checked entry asked again.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.telemetry.identifiers import safe_identifier
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches
from graph_service.domain.claim_reviews import (
    OLD_BASE_ENTRIES_PER_PASS,
    REASON_CHANGE_CHECKED_ONLY,
    REASON_OLD_BASE,
    Reading,
    sweep_claim_reviews,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, HUGE_CRM, KNOWLEDGE_ENTRIES_LARGEST_BASE

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "eeeeeeee-1111-2222-3333-444444444444"
REPO = "ffffffff-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
LINES = HEADROOM * HUGE_CRM.branches
PASSES = 3

#: Seconds for one sweep pass of this world — detection 0 taking its bounded share of the base, and
#: the old base. Taken well inside on a development machine (2026-10-09); a scope that reads every
#: request for every entry does not end in it.
PASS_BOUND_S = 180

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-07", "R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _entry(i: int) -> str:
    return f"{PID}::knowledge/note/{i}"


async def _world(repo: Neo4jRepository) -> None:
    """A base line at a commit newer than every entry, every branch merged into it, and a base of
    entries none of which any review has checked."""
    for label in ("KnowledgeEntry", "KnowledgeClaim", "ClaimReviewRequest"):
        await repo._ensure_label_index(label)  # noqa: SLF001 — the product's own index path
    await repo.query("CALL db.awaitIndexes(300)")
    features = [f"feat/{i}" for i in range(LINES)]
    stats = await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
            *(BranchSpec(name=name, status="merged", parent="main") for name in features),
        ],
        merges=[MergeSpec(source=name, target="main") for name in features],
    )
    assert not stats.refused, stats.refused
    committed = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    await repo.query(
        "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c1', b.tip_committed_at = $at", b=MAIN, at=committed,
    )
    for start in range(0, ENTRIES, 1_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "SET k:Entity, k.project_id = $pid, k.title = 'entry ' + toString(i), k.type = 'note', "
            "    k.content_hash = 'h1', k.updated_at = datetime() - duration('P2D'), "
            "    k.content = 'the review asks what this entry says' "
            "WITH k, i "
            "MATCH (home:Branch {fqn: CASE WHEN i % 2 = 0 THEN $main "
            "                          ELSE $pid + '::branch/' + $repo + '/feat/' + toString(i % $lines) END}) "
            "MERGE (k)-[a:ANCHORED_IN]->(home) SET a.anchor_state = 'anchored', a.commit_sha = 'c1'",
            start=start, end=min(start + 1_000, ENTRIES), pid=PID, main=MAIN, repo=REPO, lines=LINES,
        )


async def _raised(repo: Neo4jRepository) -> dict[str, int]:
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest) WHERE r.project_id = $pid AND $reason IN r.reasons "
        "RETURN r.entry_fqn AS entry, r.delivered AS delivered",
        pid=PID, reason=REASON_OLD_BASE,
    )
    return {str(row["entry"]): int(row["delivered"]) for row in rows}


async def test_the_old_base_is_queued_over_bounded_passes_the_most_delivered_first(
    graph: Neo4jRepository,
) -> None:
    await _world(graph)
    # Entry i was handed to agents i times: the most delivered is the last.
    delivered = {safe_identifier(_entry(i)): i for i in range(ENTRIES)}
    timings: list[float] = []
    for n in range(1, PASSES + 1):
        started = time.monotonic()
        report = await sweep_claim_reviews(
            graph, project_id=PID, quiet_window=timedelta(0), reading=Reading(delivered),
        )
        timings.append(time.monotonic() - started)
        assert timings[-1] < PASS_BOUND_S, f"pass {n} took {timings[-1]:.1f} s"

        raised = await _raised(graph)
        expected = {_entry(i) for i in range(ENTRIES - n * OLD_BASE_ENTRIES_PER_PASS, ENTRIES)}
        assert report.found == {REASON_OLD_BASE: OLD_BASE_ENTRIES_PER_PASS}, report.found
        assert set(raised) == expected, f"pass {n} did not take the most delivered of what was left"
        assert report.old_base_left == ENTRIES - n * OLD_BASE_ENTRIES_PER_PASS
        assert report.already == 0, "a standing request was raised again"
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nold base {ENTRIES} entries, {LINES + 1} lines: {PASSES} passes of "
        f"{OLD_BASE_ENTRIES_PER_PASS}, slowest {max(timings):.1f} s",
    )

    # Reading moved: every standing request takes its entry's count again, in one pass.
    moved = {key: count + 1 for key, count in delivered.items()}
    await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0), reading=Reading(moved))
    standing = await _raised(graph)
    assert all(standing[entry] == int(entry.rsplit("/", 1)[-1]) + 1 for entry in standing)


async def _verdicts_of_the_old_code(repo: Neo4jRepository) -> None:
    """Every even entry holds a code verdict on ``main`` that does not say its form, as the old code
    wrote them; the journal ties each to the request it answered — an old-base request for one in
    four, a change for the other (KC-2.35)."""
    for start in range(0, ENTRIES, 2_000):
        await repo.query(
            "UNWIND [i IN range($start, $end - 1) WHERE i % 2 = 0] AS i "
            "MATCH (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "MATCH (main:Branch {fqn: $main}) "
            "MERGE (c:KnowledgeClaim {fqn: $pid + '::claim/' + toString(i)}) "
            "SET c:Entity, c.project_id = $pid, c.entry_fqn = k.fqn, c.entry_hash = 'h1', "
            "    c.kind = 'code_description', c.verified_commit = 'c1', c.state_hash = 's' + toString(i) "
            "MERGE (k)-[:HAS_CLAIM]->(c) MERGE (c)-[:CLAIMED_ON]->(main) "
            "MERGE (r:ClaimReviewRequest {fqn: $pid + '::claim-review/' + toString(i)}) "
            "SET r:Entity, r.project_id = $pid, r.entry_fqn = k.fqn, r.line_fqn = $main, r.entry_hash = 'h1', "
            "    r.status = 'answered', r.task = 'code', "
            "    r.reasons = CASE WHEN i % 4 = 0 THEN [$old_base] ELSE ['code_changed'] END "
            "MERGE (d:ClaimDelta {fqn: $pid + '::claim-delta/' + toString(i)}) "
            "SET d:Entity, d.project_id = $pid, d.claim_fqn = c.fqn, d.request_fqn = r.fqn, "
            "    d.undoes = '', d.undone_at = '', d.verdict = '{\"still_holds\": \"yes\"}'",
            start=start, end=min(start + 2_000, ENTRIES), pid=PID, main=MAIN, old_base=REASON_OLD_BASE,
        )
    # The indexes the product builds at start — the journal is read through `idx_claim_delta_claim`.
    await repo._ensure_indexes()  # noqa: SLF001 — the product's own index path
    await repo._ensure_label_index("ClaimDelta")  # noqa: SLF001
    await repo.query("CALL db.awaitIndexes(300)")


async def test_the_forms_of_earlier_verdicts_are_read_and_the_change_checked_asked_whole_in_one_bounded_pass(
    graph: Neo4jRepository,
) -> None:
    """KC-2.35 at ten times the base: one pass reads the form of every verdict the old code left —
    16 750 positions, each through its journal — and the backlog it then raises is the most delivered
    of the never-checked AND the change-checked, the whole-checked left alone."""
    await _world(graph)
    await _verdicts_of_the_old_code(graph)
    delivered = {safe_identifier(_entry(i)): i for i in range(ENTRIES)}

    started = time.monotonic()
    report = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0), reading=Reading(delivered))
    took = time.monotonic() - started

    assert took < PASS_BOUND_S, f"the pass took {took:.1f} s"
    forms = await graph.query(
        # Positions holding a verdict; the pass also writes baselines (no verdict, no form) for its share.
        "MATCH (c:KnowledgeClaim {project_id: $pid}) WHERE coalesce(c.kind, '') <> '' "
        "RETURN c.checked_whole AS form, count(*) AS n", pid=PID,
    )
    assert {str(row["form"]): int(row["n"]) for row in forms} == {"true": ENTRIES // 4, "false": ENTRIES // 4}
    # The backlog, most delivered first: every odd entry (no verdict) and every i % 4 == 2 (a change
    # check only); i % 4 == 0 was checked whole and is not asked.
    backlog = sorted((i for i in range(ENTRIES) if i % 4 != 0), reverse=True)
    taken = backlog[:OLD_BASE_ENTRIES_PER_PASS]
    expected_found = {
        reason: n for reason, n in (
            (REASON_OLD_BASE, sum(1 for i in taken if i % 2)),
            (REASON_CHANGE_CHECKED_ONLY, sum(1 for i in taken if i % 2 == 0)),
        ) if n
    }
    assert report.found == expected_found, report.found
    assert report.old_base_left == len(backlog) - OLD_BASE_ENTRIES_PER_PASS
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nforms of {ENTRIES // 2} earlier verdicts read and {OLD_BASE_ENTRIES_PER_PASS} of a backlog of "
        f"{len(backlog)} raised in {took:.1f} s",
    )
