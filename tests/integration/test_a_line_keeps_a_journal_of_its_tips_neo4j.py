"""A line keeps a journal of the tips the server observed (ADR-233, BR-D2; BR-3.1).

The order "before or after the fork" is the server's order of observations, not anybody's clock: every
time the one writer of a tip (`branches:upsert`) sees a line's tip move, it numbers the observation —
``seq`` one more than the last — and keeps it as a ``:LineTip`` beside the branch. A move the sweep
proved is not forward (the new tip does not contain the old: a force-push) opens a new ``epoch``; so does
a new incarnation, which is another line under a recycled name.

The discriminating inputs: a pass that leaves the tip where it is must write NO observation (a journal
that grows on every pass orders nothing); a branch written before the journal existed must get its first
observation on the first pass after the release even though its tip did not move — the migration that
makes every fork older than the rollout ``fork_seq = 1``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest_asyncio
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_REWRITTEN, TIP_MOVE_UNKNOWN
from graph_service.domain.branches import (
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    BranchSpec,
    branch_fqn,
    sync_branches,
    upsert_branch,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository on the shared container, clean keyspace per test."""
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


async def _sweep(repo: Neo4jRepository, *feat: BranchSpec) -> int:
    stats = await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", tip_sha="m1", is_default=True), *feat],
    )
    return stats.branches_upserted


async def _journal(repo: Neo4jRepository, name: str) -> list[tuple[int, str, int]]:
    rows = await repo.query(
        "MATCH (:Branch {fqn: $fqn})-[:OBSERVED_TIP]->(t:LineTip) "
        "RETURN t.seq AS seq, t.sha AS sha, t.epoch AS epoch ORDER BY t.seq",
        fqn=branch_fqn(PID, REPO, name),
    )
    return [(int(r["seq"]), str(r["sha"]), int(r["epoch"])) for r in rows]


async def _node(repo: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await repo.query("MATCH (b:Branch {fqn: $fqn}) RETURN b", fqn=branch_fqn(PID, REPO, name))
    return dict(rows[0]["b"]) if rows else {}


class TestEveryMoveIsNumbered:
    async def test_the_first_tip_seen_is_observation_one(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        assert await _journal(graph_repo, "feat") == [(1, "a1", 1)]
        node = await _node(graph_repo, "feat")
        assert (node.get("tip_seq"), node.get("tip_epoch")) == (1, 1)

    async def test_two_moves_are_one_and_two(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a2", tip_move=TIP_MOVE_FORWARD))

        assert await _journal(graph_repo, "feat") == [(1, "a1", 1), (2, "a2", 1)]
        assert (await _node(graph_repo, "feat")).get("tip_seq") == 2

    async def test_a_pass_that_leaves_the_tip_writes_no_observation(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        written = await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        assert written == 0
        assert await _journal(graph_repo, "feat") == [(1, "a1", 1)]

    async def test_a_write_for_another_reason_writes_no_observation(self, graph_repo: Neo4jRepository) -> None:
        """The row reaches the statement (its parent flag moved), so the guard itself is what is judged."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        written = await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1", parent_inferred=False))

        assert written >= 1
        assert await _journal(graph_repo, "feat") == [(1, "a1", 1)]

    async def test_a_row_that_does_not_know_the_tip_writes_no_observation(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An empty tip means the caller could not read it: it is not a move to nowhere."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="", parent_inferred=False))

        assert await _journal(graph_repo, "feat") == [(1, "a1", 1)]

    async def test_an_additive_write_that_knows_a_tip_is_an_observation(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A task registering the branch it just created tells the server a tip: the same writer, the
        same journal."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="task/x", tip_sha="t1")

        assert await _journal(graph_repo, "task/x") == [(1, "t1", 1)]

    async def test_every_observation_belongs_to_the_project(self, graph_repo: Neo4jRepository) -> None:
        """Deleting a project takes everything under its ``:Entity(project_id)`` (ADR-180)."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        rows = await graph_repo.query(
            "MATCH (t:LineTip:Entity {project_id: $pid}) RETURN t.fqn AS fqn, t.branch_fqn AS line", pid=PID,
        )
        assert {(r["fqn"], r["line"]) for r in rows} >= {
            (f"{branch_fqn(PID, REPO, 'feat')}@1", branch_fqn(PID, REPO, "feat")),
        }


class TestAMoveThatIsNotForwardOpensAnEpoch:
    async def test_a_rewritten_tip_opens_epoch_two(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="b1", tip_move=TIP_MOVE_REWRITTEN))

        assert await _journal(graph_repo, "feat") == [(1, "a1", 1), (2, "b1", 2)]
        assert (await _node(graph_repo, "feat")).get("tip_epoch") == 2

    async def test_an_unknown_move_keeps_the_epoch_and_says_so(self, graph_repo: Neo4jRepository) -> None:
        """A shallow clone cannot prove a negative: the epoch stays, and the observation carries what the
        sweep could tell, so a reader of the journal can treat it as a boundary of its own."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="b1", tip_move=TIP_MOVE_UNKNOWN))

        rows = await graph_repo.query(
            "MATCH (t:LineTip {fqn: $fqn}) RETURN t.epoch AS epoch, t.move AS move",
            fqn=f"{branch_fqn(PID, REPO, 'feat')}@2",
        )
        assert [(r["epoch"], r["move"]) for r in rows] == [(1, TIP_MOVE_UNKNOWN)]

    async def test_a_new_incarnation_opens_an_epoch(self, graph_repo: Neo4jRepository) -> None:
        """A name recycled after deletion is another line (ADR-061 §12), even on the same commit."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="feat", tip_sha="a1", status=BRANCH_STATUS_DELETED)],
            additive=True,
        )

        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1", status=BRANCH_STATUS_ACTIVE))

        assert await _journal(graph_repo, "feat") == [(1, "a1", 1), (2, "a1", 2)]


class TestTheJournalStartsAtTheRelease:
    async def test_a_branch_written_before_the_journal_gets_observation_one_without_moving(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Its tip holds the whole history before the release, so every fork older than the release
        finds ``fork_seq = 1`` and old knowledge stays visible to descendants (ADR-233, migration)."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))
        await graph_repo.query(
            "MATCH (b:Branch {project_id: $pid}) OPTIONAL MATCH (b)-[:OBSERVED_TIP]->(t:LineTip) "
            "DETACH DELETE t REMOVE b.tip_seq, b.tip_epoch",
            pid=PID,
        )

        written = await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="a1"))

        assert written == 2, "both branches predate the journal: neither is settled"
        assert await _journal(graph_repo, "feat") == [(1, "a1", 1)]
        assert await _journal(graph_repo, "main") == [(1, "m1", 1)]
