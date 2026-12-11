"""A review's supersession carries the reviewer's words to the reader, on a real Neo4j (KR-41).

A pair verdict «replaces» / «replaced by» must say what is superseded (`what`, required by
`knowledge_review._pair_problem`). A dispute's words have always ridden on its `DISPUTES` edge; a
supersession's were dropped at `Supersession`, so the reader of a replaced entry was told only that
it was replaced — while in 27 of 53 live verdicts the words themselves said the rest still stands.

Every verdict here travels the producer's road — `raise_pair_reviews`, leased, recorded by
`record_claim_review_outcomes`, applied by `apply_answered_reviews` — and is read back through
`claims_for_reader`, so what is asserted is what a reader gets, not what a fixture was given.

WHAT TURNS THESE RED: either supersession write (`WRITE_SUPERSEDES_CYPHER`,
`WRITE_SUPERSEDED_BY_CYPHER`) without `wording` in its `ON CREATE`; a second verdict rewriting the
words of an edge that stands; an undo that leaves the edge; a completion that gives an edge the words
of another verdict than the one that made it, touches an edge whose verdict it cannot read, writes
again on a second pass, or costs a statement per edge at ten times the stand's count.
"""

from __future__ import annotations

import json
import math
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain.branches import upsert_branch
from graph_service.domain.claim_application import (
    APPLICATION_APPLIED,
    apply_answered_reviews,
    capture_code_checks,
    undo_application,
)
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import PairSpec, raise_pair_reviews
from graph_service.domain.claims import (
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Provenance,
    ReaderClaim,
    Supersession,
    apply_claim_delta,
    claims_for_reader,
)
from graph_service.domain.supersession_wording import (
    LEFT_DELTA_GONE,
    LEFT_NO_WORDS,
    WORDING_BATCH,
    complete_supersession_wording,
)
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import WorkCountingRepository
from tests.scale_profile import HEADROOM, SUPERSESSION_EDGES_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "41414141-4141-4141-4141-414141414141"
REPO = "41414141-0000-4141-4141-414141414141"
MAIN = f"{PID}::branch/{REPO}/main"
T0 = datetime(2026, 11, 11, 6, 0, tzinfo=UTC)
WRITTEN = "2026-11-01T00:00:00+00:00"
COMMITTED = "2026-11-11T05:00:00+00:00"
WORDS = "KR-37 replaces the KR-14 detail on how checks_pending is computed. The rest of KR-14 stands"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-25", "R-KR-27")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    """graph-service's repository (counting when asked) over a clean store and the line ``main``."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
                tip_sha="c-main",
            )
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _entry(repo: WorkCountingRepository, name: str) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node("KnowledgeEntry", fqn, {
        "project_id": PID, "title": name, "type": "note", "content_hash": "h1", "content": "body",
    })
    await repo.query("MATCH (k:KnowledgeEntry {fqn: $k}) SET k.updated_at = $w", k=fqn, w=WRITTEN)
    return fqn


def _answer(relation: str, what: str, *, entry: str, other: str) -> str:
    """A pair verdict as the run stores it (`knowledge_review.verdict_json`'s shape)."""
    return json.dumps({
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": relation, "what": what, "checked_symbols": [],
        "grounds": [{"source": "other_entry", "ref": "", "quote": "checks_pending"}],
        "form": KNOWLEDGE_REVIEW_TASK_PAIR, "entry_fqn": entry, "other_entry_fqn": other,
    }, sort_keys=True)


async def _pair_task(
    repo: WorkCountingRepository, newer: str, other: str, relation: str, what: str = WORDS, *,
    run: str = "run-p", at: datetime = T0,
) -> str:
    """A pair task down the producer's road: raised, leased, answered, recorded."""
    await raise_pair_reviews(
        repo, project_id=PID, line={"fqn": MAIN, "incarnation": "1"},
        pairs=[PairSpec(entry_fqn=newer, entry_hash="h1", other_entry_fqn=other, other_entry_hash="h1",
                        written_at=WRITTEN)],
        now=at,
    )
    rows = await repo.query(
        "MATCH (r:ClaimReviewRequest {entry_fqn: $e, other_entry_fqn: $o}) RETURN r.fqn AS fqn",
        e=newer, o=other,
    )
    [fqn] = [str(row["fqn"]) for row in rows]
    lease = await lease_claim_reviews(
        repo, project_id=PID, run_id=run, limit=10, lease_for=timedelta(minutes=30),
        now=at + timedelta(minutes=1),
    )
    assert fqn in {item.request_fqn for item in lease.items}, "the request was leased"
    await record_claim_review_outcomes(repo, project_id=PID, run_id=run, now=at + timedelta(minutes=2), outcomes=[
        ReviewOutcome(
            request_fqn=fqn, kind=OUTCOME_ANSWERED, answer_json=_answer(relation, what, entry=newer, other=other),
            model="sonnet", answered_by=("claude-sonnet-5-5",), reviewed_hash="h1", other_reviewed_hash="h1",
            checked_sha=lease.checkout_sha, checked_committed_at=COMMITTED, passes=1,
            first_answered_by=("claude-sonnet-5-5",), prompt_identity="kr-1",
        ),
    ])
    await capture_code_checks(repo, project_id=PID, request_fqns=[fqn])
    return fqn


async def _applied_pair(repo: WorkCountingRepository, newer: str, other: str, relation: str,
                        what: str = WORDS) -> str:
    fqn = await _pair_task(repo, newer, other, relation, what)
    report = await apply_answered_reviews(repo, project_id=PID)
    assert report.states[fqn][0] == APPLICATION_APPLIED, report.states[fqn]
    return fqn


async def _read(repo: WorkCountingRepository, *entries: str) -> dict[str, ReaderClaim]:
    return await claims_for_reader(repo, project_id=PID, repo_id=REPO, branch="main", entry_fqns=list(entries))


async def _edges(repo: WorkCountingRepository) -> list[dict[str, Any]]:
    rows = await repo.query(
        "MATCH (a:KnowledgeClaim {project_id: $pid})-[s:SUPERSEDES]->(b:KnowledgeClaim) "
        "RETURN a.entry_fqn AS source, b.entry_fqn AS target, s.wording AS wording, s.delta AS delta "
        "ORDER BY source",
        pid=PID,
    )
    return [dict(r) for r in rows]


async def _strip_words(repo: WorkCountingRepository) -> None:
    """The edges as every supersession was written before KR-41: a delta, no words."""
    await repo.query("MATCH (:KnowledgeClaim {project_id: $pid})-[s:SUPERSEDES]->() REMOVE s.wording", pid=PID)


class TestTheWordsAreWritten:
    async def test_a_replaces_verdict_puts_its_words_on_both_entries(self, graph: WorkCountingRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        await _applied_pair(graph, new, old, "replaces")

        read = await _read(graph, old, new)
        assert read[old].standing == "superseded"
        assert [(r.claim.entry_fqn, r.wording) for r in read[old].superseded_by] == [(new, WORDS)]
        assert [(r.claim.entry_fqn, r.wording) for r in read[new].replaces] == [(old, WORDS)]

    async def test_a_replaced_by_verdict_puts_its_words_on_both_entries(self, graph: WorkCountingRepository) -> None:
        asked, newer = await _entry(graph, "asked"), await _entry(graph, "newer")
        await _applied_pair(graph, asked, newer, "replaced_by")

        read = await _read(graph, asked, newer)
        assert [(r.claim.entry_fqn, r.wording) for r in read[asked].superseded_by] == [(newer, WORDS)]
        assert [(r.claim.entry_fqn, r.wording) for r in read[newer].replaces] == [(asked, WORDS)]

    async def test_a_supersession_written_into_a_position_carries_its_words(
        self, graph: WorkCountingRepository,
    ) -> None:
        """The other write (`WRITE_SUPERSEDED_BY_CYPHER`): an operation on the replaced entry naming
        what replaces it. No pair verdict makes it today; its edge must not lose words either."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        added = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=new, entry_hash_read="h1",
            content=ClaimContent(kind="", check=CodeCheck(commit="")),
            provenance=Provenance(review_run="r", model="m"),
        )])
        [new_claim] = [a.claim_fqn for a in added.applied]
        await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="add", entry_fqn=old, entry_hash_read="h1",
            content=ClaimContent(kind="", check=CodeCheck(commit="")),
            provenance=Provenance(review_run="r", model="m"),
            superseded_by=(Supersession(new_claim, "c3", WORDS),),
        )])

        read = await _read(graph, old, new)
        assert [(r.claim.entry_fqn, r.wording) for r in read[old].superseded_by] == [(new, WORDS)]

    async def test_a_second_verdict_on_a_standing_edge_keeps_the_first_words(
        self, graph: WorkCountingRepository,
    ) -> None:
        """An edge keeps what the verdict that made it said, as it keeps that verdict's delta."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        await _applied_pair(graph, new, old, "replaces")
        read = await _read(graph, old, new)
        position = read[new].claim
        assert position is not None
        [replaced] = read[new].replaces

        await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[ClaimOp(
            op="change", entry_fqn=new, entry_hash_read="h1", claim_hash_read=position.state_hash,
            content=ClaimContent(kind="", check=CodeCheck(commit="")),
            provenance=Provenance(review_run="r2", model="m"),
            supersedes=(Supersession(replaced.claim.fqn, "c4", "other words"),),
        )])

        assert [e["wording"] for e in await _edges(graph)] == [WORDS]

    async def test_undo_takes_the_edge_and_its_words(self, graph: WorkCountingRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        await _applied_pair(graph, new, old, "replaces")
        [edge] = await _edges(graph)
        assert edge["wording"] == WORDS, "the edge an undo is to take carries the words"

        undo = await undo_application(graph, project_id=PID, delta_fqn=edge["delta"], actor="user-1")

        assert not undo.refused, undo.refused
        assert await _edges(graph) == []
        assert (await _read(graph, old))[old].superseded_by == ()


class TestStandingEdgesAreCompleted:
    async def test_an_edge_written_without_words_gets_the_words_of_the_verdict_that_made_it(
        self, graph: WorkCountingRepository,
    ) -> None:
        """Two edges, two verdicts, two different sayings: each edge gets its own, not its neighbour's."""
        a_old, a_new = await _entry(graph, "a-old"), await _entry(graph, "a-new")
        b_old, b_new = await _entry(graph, "b-old"), await _entry(graph, "b-new")
        await _applied_pair(graph, a_new, a_old, "replaces", "a: the figures only")
        await _applied_pair(graph, b_old, b_new, "replaced_by", "b: the rule's second half")
        await _strip_words(graph)

        outcome = await complete_supersession_wording(graph)

        assert (outcome.filled, dict(outcome.left)) == (2, {})
        assert [(e["source"], e["target"], e["wording"]) for e in await _edges(graph)] == [
            (a_new, a_old, "a: the figures only"),
            (b_new, b_old, "b: the rule's second half"),
        ]
        read = await _read(graph, b_old)
        assert [r.wording for r in read[b_old].superseded_by] == ["b: the rule's second half"]

    async def test_an_edge_whose_verdict_is_gone_or_says_nothing_is_left_and_counted(
        self, graph: WorkCountingRepository,
    ) -> None:
        kept_old, kept_new = await _entry(graph, "kept-old"), await _entry(graph, "kept-new")
        gone_old, gone_new = await _entry(graph, "gone-old"), await _entry(graph, "gone-new")
        mute_old, mute_new = await _entry(graph, "mute-old"), await _entry(graph, "mute-new")
        await _applied_pair(graph, kept_new, kept_old, "replaces", "kept")
        await _applied_pair(graph, gone_new, gone_old, "replaces", "gone")
        await _applied_pair(graph, mute_new, mute_old, "replaces", "mute")
        await _strip_words(graph)
        edges = {e["source"]: e for e in await _edges(graph)}
        await graph.query(
            "MATCH (d:ClaimDelta {fqn: $f}) SET d.fqn = d.fqn + '-moved'", f=edges[gone_new]["delta"],
        )
        await graph.query(
            "MATCH (d:ClaimDelta {fqn: $f}) SET d.verdict = $v", f=edges[mute_new]["delta"],
            v=json.dumps({"form": KNOWLEDGE_REVIEW_TASK_PAIR, "relation": "replaces", "what": "  "}),
        )

        outcome = await complete_supersession_wording(graph)

        assert (outcome.filled, dict(outcome.left)) == (1, {LEFT_DELTA_GONE: 1, LEFT_NO_WORDS: 1})
        assert {e["source"]: e["wording"] for e in await _edges(graph)} == {
            kept_new: "kept", gone_new: None, mute_new: None,
        }

    async def test_a_second_pass_writes_nothing(self, graph: WorkCountingRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        await _applied_pair(graph, new, old, "replaces")
        await _strip_words(graph)

        first = await complete_supersession_wording(graph)
        second = await complete_supersession_wording(graph)

        assert (first.filled, second.filled, dict(second.left)) == (1, 0, {})

    async def test_ten_times_the_stand_s_edges_are_completed_in_a_bounded_number_of_statements(
        self, graph: WorkCountingRepository,
    ) -> None:
        """What grows is the number of edges written before KR-41 (`SUPERSESSION_EDGES_LARGEST`, ×10).
        The world is cloned from the shape of an edge the product itself wrote, so the completion
        reads what an old edge really holds; a pass that costs a statement per edge is red here."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        await _applied_pair(graph, new, old, "replaces")
        await _strip_words(graph)
        shape = (await graph.query(
            "MATCH (:KnowledgeClaim {project_id: $pid})-[s:SUPERSEDES]->() MATCH (d:ClaimDelta {fqn: s.delta}) "
            "RETURN properties(s) AS edge, properties(d) AS delta", pid=PID,
        ))[0]
        verdict = json.loads(shape["delta"]["verdict"])
        clones = SUPERSESSION_EDGES_LARGEST * HEADROOM
        async with graph.write_transaction("KnowledgeClaim", "ClaimDelta") as tx:
            await tx.query(
                "UNWIND $rows AS row "
                "CREATE (a:KnowledgeClaim:Entity {fqn: row.a, project_id: $pid, entry_fqn: row.a}) "
                "CREATE (b:KnowledgeClaim:Entity {fqn: row.b, project_id: $pid, entry_fqn: row.b}) "
                "CREATE (d:ClaimDelta:Entity {fqn: row.d, project_id: $pid, claim_fqn: row.a, verdict: row.verdict}) "
                "CREATE (a)-[:SUPERSEDES {since_commit: $since, delta: row.d}]->(b)",
                pid=PID, since=shape["edge"]["since_commit"], rows=[{
                    "a": f"{PID}::claim/clone-a-{i}", "b": f"{PID}::claim/clone-b-{i}",
                    "d": f"{PID}::claim-delta/clone-{i}",
                    "verdict": json.dumps({**verdict, "what": f"clone {i} supersedes part {i}"}),
                } for i in range(clones)],
            )
        cloned = await graph.query(
            "MATCH (:KnowledgeClaim {fqn: $a})-[s:SUPERSEDES]->() RETURN keys(s) AS keys", a=f"{PID}::claim/clone-a-0",
        )
        assert sorted(cloned[0]["keys"]) == sorted(shape["edge"]), "a clone carries what an old edge carries"

        async with graph.counting(PID) as work:
            outcome = await complete_supersession_wording(graph)

        assert (outcome.filled, dict(outcome.left)) == (clones + 1, {})
        # The bound is this test's, not the module's: read from `WORDING_BATCH` it would follow a
        # batch of one down to a statement per edge. One read, then a hundred edges a statement at least.
        assert work.statements <= 1 + math.ceil((clones + 1) / 100), str(work)
        assert work.statements == 1 + math.ceil((clones + 1) / WORDING_BATCH), str(work)
        rows = await graph.query(
            "MATCH (:KnowledgeClaim {fqn: $a})-[s:SUPERSEDES]->() RETURN s.wording AS w",
            a=f"{PID}::claim/clone-a-{clones - 1}",
        )
        assert rows[0]["w"] == f"clone {clones - 1} supersedes part {clones - 1}"
