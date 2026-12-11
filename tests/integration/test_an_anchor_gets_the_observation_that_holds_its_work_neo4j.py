"""An anchor gets the observation of its line that already holds the entry's work (ADR-233, BR-D1; BR-3.1b).

The point of an anchor — ``point_seq``/``point_sha`` on ``ANCHORED_IN`` — is the first observation of the
line (the server's journal, ``:LineTip``) whose tip holds the work the entry describes. Where it comes
from depends on what the writer's hook said about the tree:

- no reading (UI, REST, a job, a client without hooks) or ``unknown``: the observation current when the
  anchor was written (``written_seq``), once a reading can no longer be on its way;
- a clean tree (``read``, no files of the entry uncommitted): the first observation, in the line's current
  epoch, whose tip IS the tree's HEAD (``uncommitted_over``) — a HEAD no observation names is left for git;
- work not committed (``read`` with files, ``overdue``): nothing, until the landing pass says ``landed`` —
  then the observation current at that pass.

The discriminating inputs: a tip that MOVED between the write and the settling (the point must stay the
observation of the write, not become the tip — the 114-entries defect ``4993b573`` of the old
``commit_sha``); an entry still waiting for its work while the sweep completes its anchor; anchors that
existed before the release (they must answer as today — observation 0 — unless they wait for work).

Visibility is not read here: nothing consults the point before BR-3.3, and ``anchor_state`` keeps its
meaning (ADR-233 invariant 1).
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_REWRITTEN
from graph_service.domain.anchor_points import NO_READING_GRACE, settle_anchor_points
from graph_service.domain.anchors import (
    BranchAnchor,
    anchor_entry,
    complete_anchors_for_repo,
    migrate_unanchored_to_default,
    reanchor_onto_merge_commit,
)
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.domain.uncommitted import LANDED_CYPHER, STATE_LANDED, STATE_OVERDUE, STATE_READ, STATE_UNKNOWN
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "33333333-3333-3333-3333-333333333333"
REPO = "44444444-4444-4444-4444-444444444444"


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


async def _sweep(repo: Neo4jRepository, main: str, *, move: str = TIP_MOVE_FORWARD, **feat: str) -> None:
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=move),
            *(BranchSpec(name=name.replace("__", "/"), tip_sha=sha, tip_move=move) for name, sha in feat.items()),
        ],
    )


async def _entry(repo: Neo4jRepository, name: str, **state: str) -> str:
    """An entry, and what its writer's hook said about the tree (no keys — no reading arrived)."""
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.query(
        "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, title: $name, type: 'note', "
        "content: 'body', content_hash: 'h'}) SET k += $state",
        fqn=fqn, pid=PID, name=name, state=state,
    )
    return fqn


def _clean(over: str) -> dict[str, str]:
    return {"uncommitted_state": STATE_READ, "uncommitted_over": over, "uncommitted_files": "{}"}


def _dirty(over: str) -> dict[str, str]:
    files = {"ai-council/x.py": {"was": "fp-1", "work": "fp-2"}}
    return {"uncommitted_state": STATE_READ, "uncommitted_over": over, "uncommitted_files": json.dumps(files)}


async def _anchor(repo: Neo4jRepository, fqn: str, branch: str = "main", *, task_id: str = "") -> None:
    outcome = await anchor_entry(
        repo, project_id=PID, entry_fqn=fqn, anchors=[BranchAnchor(repo_id=REPO, branch=branch, task_id=task_id)],
    )
    assert outcome.written == 1, outcome


async def _edge(repo: Neo4jRepository, fqn: str, branch: str = "main") -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $k})-[a:ANCHORED_IN]->(:Branch {fqn: $b}) RETURN properties(a) AS a",
        k=fqn, b=branch_fqn(PID, REPO, branch),
    )
    return dict(rows[0]["a"])


def _point(edge: dict[str, Any]) -> tuple[Any, Any]:
    return edge.get("point_seq"), edge.get("point_sha")


async def _settle(repo: Neo4jRepository, *, after: timedelta = NO_READING_GRACE + timedelta(minutes=1)) -> None:
    await settle_anchor_points(repo, project_id=PID, repo_id=REPO, now=datetime.now(UTC) + after)


class TestTheWriteRecordsItsObservation:
    async def test_an_anchor_carries_the_observation_current_when_it_was_written(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "m2")
        entry = await _entry(graph, "k")

        await _anchor(graph, entry)

        edge = await _edge(graph, entry)
        assert edge.get("written_seq") == 2
        assert edge.get("written_at")
        assert _point(edge) == (None, None), "a new anchor has no point until its work is known to be on the line"

    async def test_a_branch_with_no_observation_writes_zero(self, graph: Neo4jRepository) -> None:
        """A branch Council has not observed (invented for the writer, no tip) has no observation yet."""
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k")

        outcome = await anchor_entry(
            graph, project_id=PID, entry_fqn=entry,
            anchors=[BranchAnchor(repo_id=REPO, branch="feat/unseen")], create_missing=True,
        )

        assert outcome.written == 1
        assert (await _edge(graph, entry, "feat/unseen")).get("written_seq") == 0


class TestNoReading:
    async def test_the_point_is_the_observation_of_the_write_not_the_tip_of_the_settling(
        self, graph: Neo4jRepository,
    ) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k")
        await _anchor(graph, entry)
        await _sweep(graph, "m2")

        await _settle(graph)

        assert _point(await _edge(graph, entry)) == (1, "m1")

    async def test_a_reading_may_still_be_on_its_way_inside_the_grace(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k")
        await _anchor(graph, entry)

        await _settle(graph, after=timedelta(0))

        assert _point(await _edge(graph, entry)) == (None, None)

    async def test_an_unknown_tree_is_read_as_no_reading(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", uncommitted_state=STATE_UNKNOWN)
        await _anchor(graph, entry)

        await _settle(graph)

        assert _point(await _edge(graph, entry)) == (1, "m1")

    async def test_written_before_any_observation_takes_the_first(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k")
        await anchor_entry(
            graph, project_id=PID, entry_fqn=entry,
            anchors=[BranchAnchor(repo_id=REPO, branch="feat/x")], create_missing=True,
        )
        await _sweep(graph, "m1", feat__x="x1")
        await _sweep(graph, "m1", feat__x="x2")

        await _settle(graph)

        assert _point(await _edge(graph, entry, "feat/x")) == (1, "x1")


class TestCleanTree:
    async def test_the_point_is_the_first_observation_whose_tip_is_the_head(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "m2")
        entry = await _entry(graph, "k", **_clean("m1"))
        await _anchor(graph, entry)
        await _sweep(graph, "m3")

        await _settle(graph, after=timedelta(0))

        assert _point(await _edge(graph, entry)) == (1, "m1"), "a clean tree needs no grace: its reading is here"

    async def test_a_head_no_observation_names_is_left_for_git(self, graph: Neo4jRepository) -> None:
        """An unpushed HEAD, or one pushed under a later tip: only git can say which tip holds it."""
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", **_clean("local-only"))
        await _anchor(graph, entry)
        await _sweep(graph, "m2")

        await _settle(graph)

        assert _point(await _edge(graph, entry)) == (None, None)

    async def test_a_head_seen_only_before_a_force_push_holds_nothing(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "r1", move=TIP_MOVE_REWRITTEN)
        entry = await _entry(graph, "k", **_clean("m1"))
        await _anchor(graph, entry)

        await _settle(graph)

        assert _point(await _edge(graph, entry)) == (None, None)


class TestUncommittedWork:
    async def test_work_not_on_the_line_gets_no_point_while_its_anchor_completes(
        self, graph: Neo4jRepository,
    ) -> None:
        """The defect 4993b573: the sweep completes a pending anchor with the tip it sees, which may not
        hold the work. The completion keeps doing that (it is the visibility of today); the POINT does not."""
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", **_dirty("m1"))
        await _anchor(graph, entry)
        await _sweep(graph, "m2")
        await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)

        await _settle(graph)

        edge = await _edge(graph, entry)
        assert edge.get("anchor_state") == "anchored"
        assert _point(edge) == (None, None)

    async def test_an_overdue_entry_still_waits(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", **{**_dirty("m1"), "uncommitted_state": STATE_OVERDUE})
        await _anchor(graph, entry)

        await _settle(graph)

        assert _point(await _edge(graph, entry)) == (None, None)

    async def test_landing_takes_the_observation_current_at_the_landing_pass(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", **_dirty("m1"))
        await _anchor(graph, entry)
        await _sweep(graph, "m2")

        await graph.query(
            LANDED_CYPHER, rows=[{"fqn": entry, "files": "{}", "state": STATE_LANDED}],
            at=datetime.now(UTC).isoformat(),
        )
        await _sweep(graph, "m3")

        assert _point(await _edge(graph, entry)) == (2, "m2")

    async def test_a_pass_that_does_not_land_sets_nothing(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", **_dirty("m1"))
        await _anchor(graph, entry)

        await graph.query(
            LANDED_CYPHER, rows=[{"fqn": entry, "files": _dirty("m1")["uncommitted_files"], "state": STATE_READ}],
            at=datetime.now(UTC).isoformat(),
        )

        assert _point(await _edge(graph, entry)) == (None, None)

    async def test_an_anchor_written_after_the_landing_settles_at_the_tip(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k", uncommitted_state=STATE_LANDED, uncommitted_files="{}")
        await _anchor(graph, entry)
        await _sweep(graph, "m2")

        await _settle(graph, after=timedelta(0))

        assert _point(await _edge(graph, entry)) == (2, "m2")


class TestAPointOnceSetStays:
    async def test_a_later_settling_does_not_move_it(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k")
        await _anchor(graph, entry)
        await _settle(graph)
        await _sweep(graph, "m2")

        await _settle(graph)

        assert _point(await _edge(graph, entry)) == (1, "m1")

    async def test_a_completed_anchor_takes_its_point_as_its_commit(self, graph: Neo4jRepository) -> None:
        """The commit handle stops naming a tip that need not hold the work, once the point is known."""
        await _sweep(graph, "m1")
        entry = await _entry(graph, "k")
        await _anchor(graph, entry)
        await _sweep(graph, "m2")
        await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
        assert (await _edge(graph, entry)).get("commit_sha") == "m2"

        await _settle(graph)

        assert (await _edge(graph, entry)).get("commit_sha") == "m1"


class TestAnchorsFromBeforeTheRelease:
    async def _legacy(self, repo: Neo4jRepository, name: str, **state: str) -> str:
        """An anchor as every writer wrote it before the point existed: no written_seq, no point."""
        entry = await _entry(repo, name, **state)
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (b:Branch {fqn: $b}) "
            "CREATE (k)-[:ANCHORED_IN {commit_sha: 'm1', anchor_state: 'anchored', task_id: '', "
            "incarnation: '1'}]->(b)",
            k=entry, b=branch_fqn(PID, REPO, "main"),
        )
        return entry

    async def test_an_old_anchor_is_observation_zero(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        old = await self._legacy(graph, "old")
        clean = await self._legacy(graph, "old-clean", **_clean("unseen"))

        await _settle(graph, after=timedelta(0))

        assert _point(await _edge(graph, old)) == (0, "")
        assert _point(await _edge(graph, clean)) == (0, "")

    async def test_an_old_anchor_waiting_for_its_work_waits_for_the_landing(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        waiting = await self._legacy(graph, "old-dirty", **_dirty("m1"))
        overdue = await self._legacy(graph, "old-overdue", **{**_dirty("m1"), "uncommitted_state": STATE_OVERDUE})

        await _settle(graph)

        assert _point(await _edge(graph, waiting)) == (None, None)
        assert _point(await _edge(graph, overdue)) == (None, None)

    async def test_an_entry_the_migration_binds_describes_what_is_merged(self, graph: Neo4jRepository) -> None:
        """ADR-061 §14: an entry with no anchor at all predates branches; it is observation 0 as well."""
        await _sweep(graph, "m1")
        entry = await _entry(graph, "unanchored")

        await migrate_unanchored_to_default(graph, PID)

        assert _point(await _edge(graph, entry)) == (0, "")


class TestAMergeMovesThePointWithTheAnchor:
    async def test_the_target_anchor_is_at_the_observation_holding_the_merge(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", feat__x="x1")
        entry = await _entry(graph, "k")
        await _anchor(graph, entry, "feat/x")
        await complete_anchors_for_repo(graph, project_id=PID, repo_id=REPO)
        await _settle(graph)
        await _sweep(graph, "m2", feat__x="x1")

        await reanchor_onto_merge_commit(
            graph, project_id=PID, repo_id=REPO, source="feat/x", target="main", merge_commit_sha="m2",
        )

        edge = await _edge(graph, entry, "main")
        assert _point(edge) == (2, "m2")
        assert edge.get("written_seq") == 2
