"""The knowledge-review queue at ten times the largest measured volume, on a real Neo4j
(ADR-195, KC-2.4).

What grows, from `tests/scale_profile.py`:

- the requests one project's queue holds — at most one per entry: 30 220 (keycloak's 3 022 × 10);
- the lines the base line reads — every branch merged into it: 25 990 (huge-crm's 2 599 × 10);
- the entities one entry documents — 3 870 (387 × 10): the material names at most
  `SYMBOLS_PER_ENTRY` of them and counts the rest;
- the entries documenting one entity — 1 510 (151 × 10): since KC-2.19 the reviewer is told of no
  other entry, so this costs the lease nothing; it stays in the world so that a read of neighbours
  coming back is measured here.

A lease answers inside the bound, and what it hands the orchestrator stays far inside one Temporal
message: the response travels from the orchestrator's activity into the review run's workflow. The
version that named every documented symbol is red here — the widest entry alone is hundreds of
kilobytes of symbols, and a run carries eight entries. The dispatch's question — which projects hold
due requests — is asked of the same queue every few minutes and answers inside its own bound.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import LeaseClaimReviewsResponse
from ai_council_shared.telemetry.identifiers import safe_identifier
from graph_service.claim_review_rpcs import _leased_review
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches, upsert_branch
from graph_service.domain.claim_line_text import ReviewLine, task_entries
from graph_service.domain.claim_review_fair_storage import LOCK_PROJECT
from graph_service.domain.claim_review_leasing import _FAIR_HEADS
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    REQUESTED_REVIEWS_MAX,
    SYMBOLS_PER_ENTRY,
    ReviewOutcome,
    due_claim_review_projects,
    knowledge_review_health,
    knowledge_review_queue,
    lease_claim_reviews,
    record_claim_review_outcomes,
    request_claim_reviews,
)
from graph_service.domain.claim_reviews import (
    REASON_CODE_CHANGED,
    Reading,
    RequestSpec,
    _enabled_at,
    _raise,
    _reorder_delivered,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import WorkCountingRepository, statement_name
from tests.scale_profile import (
    ENTITIES_DOCUMENTED_BY_ONE_ENTRY,
    ENTRIES_DOCUMENTING_ONE_ENTITY,
    HEADROOM,
    HUGE_CRM,
    KNOWLEDGE_ENTRIES_LARGEST_BASE,
    REVIEW_PROBES_LARGEST,
    REVIEW_REQUESTS_LARGEST,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "cccccccc-1111-2222-3333-444444444444"
REPO = "dddddddd-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
LINES = HEADROOM * HUGE_CRM.branches
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
WIDE = HEADROOM * ENTITIES_DOCUMENTED_BY_ONE_ENTRY
HOT = HEADROOM * ENTRIES_DOCUMENTING_ONE_ENTITY
FUNCTIONS_PER_FILE = 10
BATCH = 8
T0 = datetime(2026, 10, 1, 6, 0, tzinfo=UTC)

#: Seconds. A lease of this world took a few seconds on a development machine (2026-10-01).
LEASE_BOUND_S = 60
RECORD_BOUND_S = 10
#: The dispatch asks this every few minutes; it reads the due requests through the status index.
DUE_BOUND_S = 10
#: The System Health page asks this when an administrator opens it (KC-2.9).
HEALTH_BOUND_S = 10
#: A person names at most `REQUESTED_REVIEWS_MAX` entries at once (R-KR-53); each is found through the
#: (project_id, entry_fqn) index, not by reading the project's queue once per name.
REQUEST_BOUND_S = 10
#: The requests one project's queue holds at their largest measured, times ten (KR-9): each waiting,
#: a third of them about an entry the hook showed agents whole lately (154 of 472 on stable,
#: 2026-10-21) — the population a sweep rewrites the weight of, and the queue orders.
WAITING = HEADROOM * REVIEW_REQUESTS_LARGEST
#: Seconds. Every pass reads every standing request's weight and rewrites the ones that moved: 76 754
#: of them here took 7.6–7.7 s in statements of `RAISE_STATEMENT_ROWS` (2026-10-21), and 55–66 s one
#: request a statement — a bound of 60 told the two apart only on some runs.
REWEIGH_BOUND_S = 30
#: Bytes of the lease on the wire — a quarter of what one Temporal blob may carry would already be
#: too close; the material is names and places, and an eighth of a megabyte is room to spare.
WIRE_BOUND_BYTES = 256 * 1024

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = WorkCountingRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _labels_indexed(repo: Neo4jRepository, *labels: str) -> None:
    """The fqn index of every label a world writes in raw Cypher — what the product's write path lays on
    a label's first node (`Neo4jRepository._ensure_label_index`). The container fixture lays only the
    indexes of start-up, so a world that writes around the write path measures a store production never
    has. Measured 2026-10-22 on `_world` without it: asking for 1 000 entries took 15.2 s (13 ms a row,
    each `OPTIONAL MATCH (k:KnowledgeEntry {fqn: …})` scanning all 30 220 entries) where the same
    statement plans an index seek on the stand."""
    for label in labels:
        await repo._ensure_label_index(label)  # noqa: SLF001 — what the write path creates


async def _world_with_three_ready_classes(repo: Neo4jRepository) -> None:
    for branch in ("main", "pairs", "first-full"):
        await upsert_branch(repo, project_id=PID, repo_id=REPO, name=branch, tip_sha=f"commit-{branch}")
    await _labels_indexed(repo, "KnowledgeEntry", "KnowledgeReviewState", "ClaimReviewRequest")
    other = f"{PID}::knowledge/note/right-side"
    await repo.upsert_node("KnowledgeEntry", other, {
        "project_id": PID, "content": "another claim", "content_hash": "h2", "type": "note",
    })
    for start in range(0, WAITING, 5_000):
        async with repo.write_transaction("KnowledgeEntry", "ClaimReviewRequest") as tx:
            await tx.query(
                """
                UNWIND range($start, $end - 1) AS i
                WITH i, CASE i % 10 WHEN 0 THEN 'first-full' WHEN 1 THEN 'main' WHEN 2 THEN 'main'
                         ELSE 'pairs' END AS branch
                CREATE (k:KnowledgeEntry:Entity:BaseEntity {
                    fqn: $pid + '::knowledge/note/' + branch + '-' + toString(i), project_id: $pid,
                    content: 'claim', type: 'note', content_hash: 'h1'})
                CREATE (:ClaimReviewRequest:Entity:BaseEntity {
                    fqn: $pid + '::claim-review-request/' + toString(i), project_id: $pid,
                    entry_fqn: k.fqn, entry_hash: 'h1', incarnation: '1',
                    line_fqn: $pid + '::branch/' + $repo + '/' + branch,
                    task: CASE branch WHEN 'pairs' THEN 'pair' ELSE 'code' END,
                    other_entry_fqn: CASE branch WHEN 'pairs' THEN $other ELSE '' END,
                    reasons: CASE branch WHEN 'pairs' THEN ['similar_entry'] WHEN 'main' THEN ['code_changed']
                             ELSE ['old_base'] END,
                    status: 'pending', not_before: $at,
                    raised_at: CASE branch WHEN 'main' THEN $earliest ELSE $at END})
                """,
                pid=PID, repo=REPO, other=other, start=start, end=min(start + 5_000, WAITING),
                at=T0.isoformat(), earliest=(T0 - timedelta(minutes=1)).isoformat(),
            )


async def _world_with_calibration(repo: Neo4jRepository) -> None:
    await _labels_indexed(repo, "ClaimReviewProbe")
    total = HEADROOM * REVIEW_PROBES_LARGEST
    for start in range(0, total, 5_000):
        async with repo.write_transaction("ClaimReviewProbe") as tx:
            await tx.query(
                """
                UNWIND range($start, $end - 1) AS i
                CREATE (:ClaimReviewProbe:Entity:BaseEntity {
                    fqn: $pid + '::claim-review-probe/' + toString(i), project_id: $pid,
                    entry_fqn: $pid + '::knowledge/note/right-side', entry_hash: 'h2', incarnation: '1',
                    line_fqn: $line, task: 'code', kind: 'code_holds', status: 'pending',
                    reasons: ['calibration'], not_before: $at, raised_at: $at})
                """,
                pid=PID, line=MAIN, start=start, end=min(start + 5_000, total), at=T0.isoformat(),
            )


async def test_project_locked_allocation_at_ten_times_the_ready_queue(graph: WorkCountingRepository) -> None:
    await _world_with_three_ready_classes(graph)
    await _world_with_calibration(graph)
    issued: Counter[str] = Counter()
    async with graph.counting(PID) as profile:
        for i in range(4):
            started = time.monotonic()
            lease = await lease_claim_reviews(
                graph, project_id=PID, run_id=f"run-{i}", limit=4, daily_budget=12,
                lease_for=timedelta(minutes=30), now=T0 + timedelta(hours=1),
            )
            issued[lease.branch] += len(lease.items)
            assert time.monotonic() - started < LEASE_BOUND_S, "one profiled allocation exceeded the lease bound"
        calibration = await lease_claim_reviews(
            graph, project_id=PID, run_id="calibration", limit=4, daily_budget=12, probes=True,
            lease_for=timedelta(minutes=30), now=T0 + timedelta(hours=1),
        )

    assert issued == {"main": 7, "pairs": 2, "first-full": 1}
    assert len(calibration.items) == 2 and calibration.budget_left == 0
    assert profile.by_statement[statement_name(_FAIR_HEADS)] == 12
    assert profile.by_statement[statement_name(LOCK_PROJECT)] >= 5
    assert profile.hits_by_statement["claim-review-queue:requested-heads"] < 100
    assert not profile.store_wide
    print(f"PROFILE {WAITING} ready requests: {profile.hits_by_statement}")  # noqa: T201


async def _world(repo: Neo4jRepository) -> None:
    await _labels_indexed(repo, "File", "Function", "KnowledgeEntry")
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
    await repo.query(
        "UNWIND range(0, $files - 1) AS i "
        "MERGE (f:File {fqn: $pid + '::file/repo/m' + toString(i) + '.py'}) "
        "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.path = 'repo/m' + toString(i) + '.py'",
        files=WIDE // FUNCTIONS_PER_FILE, pid=PID,
    )
    await repo.query(
        "UNWIND range(0, $n - 1) AS i "
        "MERGE (n:Function {fqn: $pid + '::python_function/m' + toString(i / $per) + '.f' + toString(i)}) "
        "SET n:Entity, n:BaseEntity, n.project_id = $pid, n.name = 'f' + toString(i), "
        "    n.file_path = 'repo/m' + toString(i / $per) + '.py', n.ast_fingerprint = 'fp-' + toString(i), "
        "    n.start_line = 1, n.end_line = 9",
        n=WIDE, per=FUNCTIONS_PER_FILE, pid=PID,
    )
    for start in range(0, ENTRIES, 5_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "SET k:Entity, k.project_id = $pid, k.title = 'entry ' + toString(i), k.type = 'note', "
            "    k.content_hash = 'h1', k.content = 'body of entry ' + toString(i) "
            "WITH k, i "
            "MATCH (f:Function {fqn: $pid + '::python_function/m' + toString((i % $n) / $per) "
            "                        + '.f' + toString(i % $n)}) "
            "MERGE (k)-[:DOCUMENTS]->(f)",
            start=start, end=min(start + 5_000, ENTRIES), n=WIDE, per=FUNCTIONS_PER_FILE, pid=PID,
        )
    # The widest entry documents every function; the hottest function is documented by HOT entries.
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $wide}) MATCH (f:Function) WHERE f.project_id = $pid "
        "MERGE (k)-[:DOCUMENTS]->(f)",
        wide=f"{PID}::knowledge/note/0", pid=PID,
    )
    await repo.query(
        "UNWIND range(1, $hot) AS i "
        "MATCH (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}), "
        "      (f:Function {fqn: $pid + '::python_function/m0.f0'}) "
        "MERGE (k)-[:DOCUMENTS]->(f)",
        hot=HOT, pid=PID,
    )
    specs = [
        RequestSpec(
            entry_fqn=f"{PID}::knowledge/note/{i}", line_fqn=MAIN, incarnation="1",
            entry_hash="h1", code_signature="", reasons=(REASON_CODE_CHANGED,),
            not_before=T0.isoformat(),
        )
        for i in range(ENTRIES)
    ]
    # The widest entry's request is about the oldest change, so it seeds the run (oldest change first).
    await _raise(repo, PID, specs[:1], (T0 - timedelta(minutes=1)).isoformat())
    # The rest in slices, a transaction each, as passes raise them: one transaction of thirty thousand
    # rows reads its own uncommitted state on every row (2026-10-22: the world took 13 minutes to build).
    for start in range(1, ENTRIES, 5_000):
        await _raise(repo, PID, specs[start:start + 5_000], T0.isoformat())


async def test_a_lease_of_the_largest_queue_is_quick_and_small(graph: Neo4jRepository) -> None:
    await _world(graph)
    at = T0 + timedelta(minutes=58)

    started = time.monotonic()
    lease = await lease_claim_reviews(
        graph, project_id=PID, run_id="run-1", limit=BATCH, lease_for=timedelta(minutes=30), now=at,
    )
    leased_s = time.monotonic() - started
    wire = len(bytes(LeaseClaimReviewsResponse(items=[_leased_review(item) for item in lease.items])))

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nrequests {ENTRIES}, lines {LINES + 1}: lease {leased_s:.1f} s, {len(lease.items)} items, "
        f"{wire} bytes on the wire",
    )
    assert len(lease.items) == BATCH
    [widest] = [item for item in lease.items if item.entry_fqn.endswith("/note/0")]
    assert (len(widest.symbols), widest.symbols_total) == (SYMBOLS_PER_ENTRY, WIDE)
    assert leased_s < LEASE_BOUND_S, f"the lease took {leased_s:.1f} s"
    assert wire < WIRE_BOUND_BYTES, f"the lease weighs {wire} bytes on the wire"

    # The lease's entries as its line reads them (BR-4.4d): the text chosen on that line, over the largest world.
    started = time.monotonic()
    read = await task_entries(graph, ReviewLine(PID, lease.repo_id, lease.branch), [i.entry_fqn for i in lease.items])
    read_s = time.monotonic() - started
    assert set(read) == {item.entry_fqn for item in lease.items}
    assert read_s < LEASE_BOUND_S, f"reading the lease's entries on its line took {read_s:.1f} s"

    started = time.monotonic()
    report = await record_claim_review_outcomes(graph, project_id=PID, run_id="run-1", outcomes=[
        ReviewOutcome(request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED, answer_json="{}")
        for item in lease.items
    ], now=at)
    recorded_s = time.monotonic() - started

    assert report.answered == BATCH
    assert recorded_s < RECORD_BOUND_S, f"recording took {recorded_s:.1f} s"

    started = time.monotonic()
    due = await due_claim_review_projects(graph, limit=10, now=at)
    due_s = time.monotonic() - started

    print(f"projects with due requests: {due_s:.2f} s")  # noqa: T201 — the measurement, read with -s
    assert [(d.project_id, d.due) for d in due] == [(PID, ENTRIES - BATCH)]
    assert due_s < DUE_BOUND_S, f"naming the projects with due requests took {due_s:.1f} s"

    started = time.monotonic()
    [health] = await knowledge_review_health(graph, now=at)
    health_s = time.monotonic() - started

    print(f"the queue's health: {health_s:.2f} s")  # noqa: T201 — the measurement, read with -s
    assert (health.project_id, health.waiting, health.verdicts) == (PID, ENTRIES - BATCH, BATCH)
    assert health_s < HEALTH_BOUND_S, f"reading the queue's health took {health_s:.1f} s"


@pytest.mark.requirement("R-KR-53")
async def test_a_person_asking_for_the_most_entries_at_once_is_quick_and_goes_first(
    graph: Neo4jRepository,
) -> None:
    """The largest request a person may make, over the largest queue: marked fast, counted by the
    settings page and the dispatch, and a lease under a spent budget takes only what was asked."""
    await _world(graph)
    at = T0 + timedelta(minutes=58)
    asked = [f"{PID}::knowledge/note/{i}" for i in range(ENTRIES - REQUESTED_REVIEWS_MAX, ENTRIES)]

    started = time.monotonic()
    answer = await request_claim_reviews(graph, project_id=PID, entry_fqns=asked, requested_by="u", now=at)
    requested_s = time.monotonic() - started

    print(f"\n{len(asked)} entries asked for over {ENTRIES} requests: {requested_s:.2f} s")  # noqa: T201
    assert (len(answer.requested), answer.not_waiting) == (REQUESTED_REVIEWS_MAX, [])
    assert requested_s < REQUEST_BOUND_S, f"asking for {len(asked)} entries took {requested_s:.1f} s"

    queue = await knowledge_review_queue(graph, project_id=PID, now=at)
    [due] = await due_claim_review_projects(graph, limit=10, now=at)
    assert (queue.requested, due.requested) == (REQUESTED_REVIEWS_MAX, REQUESTED_REVIEWS_MAX)

    started = time.monotonic()
    lease = await lease_claim_reviews(
        graph, project_id=PID, run_id="run-asked", limit=BATCH, lease_for=timedelta(minutes=30), now=at,
        daily_budget=1,
    )
    leased_s = time.monotonic() - started

    print(f"a lease of what was asked, past a budget of 1: {leased_s:.1f} s")  # noqa: T201
    assert len(lease.items) == BATCH, "a budget of one does not cut what a person asked for"
    assert {item.entry_fqn for item in lease.items} <= set(asked), "only what was asked is taken"
    assert leased_s < LEASE_BOUND_S, f"the lease took {leased_s:.1f} s"


async def _waiting_world(repo: Neo4jRepository) -> dict[str, int]:
    """`WAITING` requests on the base line, one per entry, every one due — weighed as the sweep weighs
    them (`_raise`), a third by an entry the hook showed agents lately, 1 to 7 times. Returns the weights."""
    stats = await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False)], merges=[],
    )
    assert not stats.refused, stats.refused
    # CREATE, not MERGE: the store is empty (the fixture clears it), so there is nothing to find. The
    # entries' fqn index is the write path's (`_labels_indexed`); the rest are the start-up's, laid by
    # the container fixture (`_bootstrap_graph_schema`).
    await _labels_indexed(repo, "KnowledgeEntry")
    for start in range(0, WAITING, 5_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (k:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "SET k.project_id = $pid, k.title = 'entry ' + toString(i), k.type = 'note', "
            "    k.content_hash = 'h1', k.content = 'body of entry ' + toString(i)",
            start=start, end=min(start + 5_000, WAITING), pid=PID,
        )
    # The project's review state, as every sweep opens it before anything else (`_enabled_at`): the
    # days the weights cover are kept there.
    await _enabled_at(repo, PID, T0.isoformat())
    weights = {safe_identifier(f"{PID}::knowledge/note/{i}"): 1 + i % 7 for i in range(0, WAITING, 3)}
    # Raised in slices, a transaction each, as passes raise them: one transaction of a hundred thousand
    # rows reads its own uncommitted state on every row and measures that, not the queue.
    for start in range(0, WAITING, 5_000):
        await _raise(repo, PID, [
            RequestSpec(
                entry_fqn=f"{PID}::knowledge/note/{i}", line_fqn=MAIN, incarnation="1", entry_hash="h1",
                code_signature=f"sig-{i}", reasons=(REASON_CODE_CHANGED,), not_before=T0.isoformat(),
                delivered=weights.get(safe_identifier(f"{PID}::knowledge/note/{i}"), 0),
            )
            for i in range(start, min(start + 5_000, WAITING))
        ], T0.isoformat())
    return weights


@pytest.mark.requirement("R-KR-07")
async def test_what_agents_read_goes_first_over_the_largest_queue_and_follows_the_reading(
    graph: Neo4jRepository,
) -> None:
    """KR-9 at ten times the largest queue: a lease takes the most-shown requests first; a pass that
    reads new weights rewrites two thirds of the queue inside its bound; the settings page counts
    what is read inside the bound its health read has."""
    weights = await _waiting_world(graph)
    at = T0 + timedelta(minutes=58)
    weight_of = {
        f"{PID}::knowledge/note/{i}": weights.get(safe_identifier(f"{PID}::knowledge/note/{i}"), 0)
        for i in range(WAITING)
    }

    started = time.monotonic()
    lease = await lease_claim_reviews(
        graph, project_id=PID, run_id="run-read", limit=BATCH, lease_for=timedelta(minutes=30), now=at,
    )
    leased_s = time.monotonic() - started

    print(f"\nrequests {WAITING}, {len(weights)} weighed: lease {leased_s:.1f} s")  # noqa: T201
    assert len(lease.items) == BATCH
    assert {weight_of[item.entry_fqn] for item in lease.items} == {7}, (
        "every request of the run is among the most shown — the seed and its batch alike"
    )
    assert leased_s < LEASE_BOUND_S, f"the lease took {leased_s:.1f} s"

    moved = {safe_identifier(f"{PID}::knowledge/note/{i}"): 2 for i in range(1, WAITING, 3)}
    started = time.monotonic()
    rewritten = await _reorder_delivered(graph, PID, Reading(moved, 14))
    reweigh_s = time.monotonic() - started

    print(f"rewrote {rewritten} weights over {WAITING} standing requests: {reweigh_s:.1f} s")  # noqa: T201
    assert rewritten == len(moved) + len(weights), "the old third goes to 0, a new third comes up"
    assert reweigh_s < REWEIGH_BOUND_S, f"rewriting the weights took {reweigh_s:.1f} s"

    started = time.monotonic()
    queue = await knowledge_review_queue(graph, project_id=PID, now=at)
    queue_s = time.monotonic() - started

    print(f"the queue as the settings page reads it: {queue_s:.2f} s")  # noqa: T201
    assert (queue.waiting, queue.read_waiting, queue.read_window_days) == (WAITING, len(moved), 14)
    assert queue_s < HEALTH_BOUND_S, f"reading the queue took {queue_s:.1f} s"
