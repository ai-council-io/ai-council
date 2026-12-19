"""Pair admission (graph_service.domain.claim_pair_admission) uses the review line's texts,
including for old answered requests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from graph_service.domain import visibility
from graph_service.domain.claim_review_queue import (
    OUTCOME_ANSWERED,
    ReviewOutcome,
    lease_claim_reviews,
    record_claim_review_outcomes,
)
from graph_service.domain.claim_reviews import PairSpec, raise_pair_reviews
from graph_service.domain.knowledge.entries import update_knowledge

from tests.integration import test_a_pair_compares_the_texts_its_line_reads_neo4j as pair_world
from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import AUTHOR, PID, REPO, _write
from tests.integration.test_the_review_sweep_takes_the_text_of_each_line_neo4j import _edit_on, _seen_hash
from tests.scale_profile import HEADROOM, REVIEW_REQUESTS_PER_ENTRY_MAX

if TYPE_CHECKING:
    from pathlib import Path

    from graph_service.domain.claim_review_queue import Lease
    from graph_service.repository import Neo4jRepository

    from tests.integration.test_a_reader_gets_the_revision_of_its_nearest_line_neo4j import _World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

graph = pair_world.graph
LEASE = timedelta(minutes=10)


async def _lease(repo: Neo4jRepository, run: str, now: datetime, *, limit: int = 2) -> Lease:
    return await lease_claim_reviews(repo, project_id=PID, run_id=run, limit=limit, lease_for=LEASE, now=now)


async def _raise(repo: Neo4jRepository, pair: PairSpec) -> None:
    raised, _, _ = await raise_pair_reviews(
        repo, project_id=PID, line=await pair_world._line(repo, "x"), pairs=[pair], quiet_window=timedelta(0),
    )
    assert raised == 1


async def _answer(repo: Neo4jRepository, lease: Lease, now: datetime) -> None:
    item, = lease.items
    report = await record_claim_review_outcomes(
        repo, project_id=PID, run_id=lease.run_id, now=now,
        outcomes=[ReviewOutcome(
            request_fqn=item.request_fqn, kind=OUTCOME_ANSWERED, answer_json='{"relation":"alongside"}',
            reviewed_hash=item.current_hash, other_reviewed_hash=item.other_entry_hash,
        )],
    )
    assert report.answered == 1


async def _history(repo: Neo4jRepository, a: str, b: str) -> None:
    await repo.query(
        """
        MATCH (line:Branch {project_id: $pid, name: 'x'})
        UNWIND range(1, $size) AS i
        CREATE (:ClaimReviewRequest {fqn: 'pair-history-' + toString(i), project_id: $pid, line_fqn: line.fqn,
          task: 'pair', status: 'answered', entry_fqn: $a, other_entry_fqn: $b,
          reviewed_hash: 'old-' + toString(i), other_reviewed_hash: 'old-neighbour'})
        """,
        pid=PID, size=HEADROOM * REVIEW_REQUESTS_PER_ENTRY_MAX, a=a, b=b,
    )


async def _edit(repo: Neo4jRepository, world: _World, entry: str, text: str) -> None:
    receipt = await update_knowledge(
        repo, PID, entry, content=text, author_ids=[AUTHOR],
        expected_content_hash=await _seen_hash(repo, entry, "x"),
        writer=visibility.WriterLine(branch="x", repo_id=REPO),
    )
    assert isinstance(receipt, dict)
    await world.settle()


@pytest.mark.parametrize("edited_side", ["main", "neighbour"])
async def test_an_answer_on_the_same_two_texts_is_enough(
    graph: Neo4jRepository, tmp_path: Path, edited_side: str,
) -> None:
    world, a = await pair_world._compared_once(tmp_path, graph)
    b = await _write(graph, "the neighbour", "original neighbour", "x")
    await world.settle()
    a_old, b_old = await _seen_hash(graph, a, "x"), await _seen_hash(graph, b, "x")
    await _raise(graph, PairSpec(a, a_old, b, b_old))
    changed = a if edited_side == "main" else b
    await _edit(graph, world, changed, "edited before the first review")
    now = datetime.now(UTC) + timedelta(hours=1)
    first = await _lease(graph, "first", now)
    a_new, b_new = await _seen_hash(graph, a, "x"), await _seen_hash(graph, b, "x")
    assert [(item.current_hash, item.other_entry_hash) for item in first.items] == [(a_new, b_new)]
    await _answer(graph, first, now)
    await _history(graph, a, b)

    duplicate = PairSpec(a, a_new, b, b_new) if edited_side == "main" else PairSpec(b, b_new, a, a_new)
    await _raise(graph, duplicate)
    second = await _lease(graph, "second", now)
    assert second.items == []
    assert second.closed == 1

    await _edit(graph, world, changed, "a genuinely new text")
    await _raise(graph, PairSpec(a, await _seen_hash(graph, a, "x"), b, await _seen_hash(graph, b, "x")))
    assert len((await _lease(graph, "changed", now)).items) == 1


@pytest.mark.parametrize("limit", [1, 2], ids=["separate-takes", "one-batch"])
async def test_two_runs_cannot_take_the_same_texts_under_different_requests(
    graph: Neo4jRepository, tmp_path: Path, limit: int,
) -> None:
    world, a = await pair_world._compared_once(tmp_path, graph)
    b = await _write(graph, "the neighbour", "original neighbour", "x")
    await world.settle()
    b_hash = await _seen_hash(graph, b, "x")
    await _raise(graph, PairSpec(a, await _seen_hash(graph, a, "x"), b, b_hash))
    await _edit_on(graph, world, a, "x", "edited before the first review")
    await _raise(graph, PairSpec(b, b_hash, a, await _seen_hash(graph, a, "x")))
    # An old lease returned to the queue after the newer request had been raised.
    await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id:$pid, entry_fqn:$a, task:'pair'}) SET r.status = 'pending'",
        pid=PID, a=a,
    )
    now = datetime.now(UTC) + timedelta(hours=1)
    leases = await asyncio.gather(_lease(graph, "first", now, limit=limit), _lease(graph, "second", now, limit=limit))
    assert sorted(len(lease.items) for lease in leases) == [0, 1]

    # A reservation whose run died still leaves the material eligible for review.
    resumed = await _lease(graph, "after-expiry", now + LEASE)
    assert len(resumed.items) == 1
    await _answer(graph, resumed, now + LEASE)
