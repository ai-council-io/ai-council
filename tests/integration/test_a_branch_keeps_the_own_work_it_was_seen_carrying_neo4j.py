"""A branch keeps the own work it was seen carrying ahead of the default (ADR-061 amendment 2026-10-28).

``:Branch.own_work_sha`` is the only thing that later tells a fast-forward into the default from a
branch the default grew out of (D12): after the merge, the shallow clone cannot say which it was. So
the stored witness must survive every write that does not carry a new one — and a sweep writes a
branch without one on every pass where the branch is not ahead, including the pass right after the
merge, which is the pass that needs it.

The discriminating inputs follow ``test_branch_sweep_is_atomic.py``: a row whose only difference is
a missing witness is settled and never reaches the statement, so the guard is exercised on a row that
IS written for another reason (the tip moved).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import (
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    BranchSpec,
    MergeSpec,
    branch_fqn,
    list_project_branches,
    sync_branches,
)
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.uncommitted import TreeState, record_written_ahead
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
    """Real repository on the shared container, clean keyspace per test (async: see the atomic-sweep
    test for why a sync fixture's teardown dies in another event loop)."""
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


async def _node(repo: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await repo.query("MATCH (b:Branch {fqn: $fqn}) RETURN b", fqn=branch_fqn(PID, REPO, name))
    return dict(rows[0]["b"]) if rows else {}


async def _sweep(repo: Neo4jRepository, *feat: BranchSpec) -> int:
    stats = await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", tip_sha="m1", is_default=True), *feat],
    )
    return stats.branches_upserted


def _seen(tip: str, at: str) -> BranchSpec:
    return BranchSpec(name="feat", tip_sha=tip, own_work_sha=tip, own_work_seen_at=at)


class TestTheWitnessIsKept:
    async def test_a_sighting_is_written(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))

        node = await _node(graph_repo, "feat")
        assert (node.get("own_work_sha"), node.get("own_work_seen_at")) == ("w1", "2026-10-28T10:00:00Z")

    async def test_it_survives_a_write_that_carries_none(self, graph_repo: Neo4jRepository) -> None:
        """The pass after a fast-forward: the tip moved onto the default's, nothing is ahead."""
        await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))

        written = await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="m2"))

        assert written >= 1, "the row must reach the statement, or its guard is never evaluated"
        node = await _node(graph_repo, "feat")
        assert node["tip_sha"] == "m2"
        assert (node.get("own_work_sha"), node.get("own_work_seen_at")) == ("w1", "2026-10-28T10:00:00Z")

    async def test_a_newer_sighting_replaces_it(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))
        await _sweep(graph_repo, _seen("w2", "2026-10-28T11:00:00Z"))

        node = await _node(graph_repo, "feat")
        assert (node.get("own_work_sha"), node.get("own_work_seen_at")) == ("w2", "2026-10-28T11:00:00Z")

    async def test_the_same_sighting_is_settled_and_keeps_its_first_time(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A branch that stays ahead on the same tip is not rewritten every hour."""
        await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))

        written = await _sweep(graph_repo, _seen("w1", "2026-10-28T11:00:00Z"))

        assert written == 0
        assert (await _node(graph_repo, "feat")).get("own_work_seen_at") == "2026-10-28T10:00:00Z"

    async def test_a_first_sighting_on_a_tip_that_did_not_move_is_written(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A branch already ahead when the witness arrived: nothing about it moves but the sighting,
        and a settled-check blind to the witness would never write it."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="w1"))

        written = await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))

        assert written == 1
        assert (await _node(graph_repo, "feat")).get("own_work_sha") == "w1"

    async def test_a_new_incarnation_does_not_inherit_it(self, graph_repo: Neo4jRepository) -> None:
        """A name recycled after deletion is somebody else's line (ADR-061 §12)."""
        await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="feat", tip_sha="w1", status=BRANCH_STATUS_DELETED)],
            additive=True,
        )

        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="n1", status=BRANCH_STATUS_ACTIVE))

        assert (await _node(graph_repo, "feat")).get("own_work_sha") is None


class TestTheListingCarriesIt:
    async def test_the_branch_witness_is_listed(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, _seen("w1", "2026-10-28T10:00:00Z"))

        rows = {row["name"]: row for row in await list_project_branches(graph_repo, PID)}

        assert rows["feat"]["own_work"] == ["w1"]
        assert rows["main"]["own_work"] == []


class TestKnowledgeWrittenAheadIsAWitnessToo:
    """A branch no sweep saw ahead — pushed together with its fast-forward — still has the HEADs its
    knowledge was written on, measured in the writer's whole history (`record_written_ahead`)."""

    async def _entry_on_feat(self, repo: Neo4jRepository) -> str:
        await _sweep(repo, BranchSpec(name="feat", tip_sha="h1"))
        created = await create_knowledge(
            repo, PID, "note", "written on feat", "body",
            anchors=[BranchAnchor(repo_id=REPO, branch="feat", commit_sha="h1")],
        )
        return str(created["fqn"])

    async def _listed(self, repo: Neo4jRepository) -> list[str]:
        return {row["name"]: row for row in await list_project_branches(repo, PID)}["feat"]["own_work"]

    async def test_a_head_ahead_of_the_project_s_default_is_kept_and_listed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await self._entry_on_feat(graph_repo)

        written = await record_written_ahead(
            graph_repo, PID, [fqn], TreeState(state="read", head="h1", ahead_of="main", ahead="yes"),
        )

        assert written == 1
        assert await self._listed(graph_repo) == ["h1"]

    @pytest.mark.parametrize(
        ("ahead_of", "ahead"),
        [("develop", "yes"), ("main", "no"), ("main", "unknown"), ("", "yes")],
        ids=["measured against a branch that is not this project's default", "held by the default",
             "not measured", "no default named"],
    )
    async def test_any_other_reading_proves_nothing(
        self, graph_repo: Neo4jRepository, ahead_of: str, ahead: str,
    ) -> None:
        fqn = await self._entry_on_feat(graph_repo)

        written = await record_written_ahead(
            graph_repo, PID, [fqn], TreeState(state="read", head="h1", ahead_of=ahead_of, ahead=ahead),
        )

        assert written == 0
        assert await self._listed(graph_repo) == []


class TestAMergeThatCannotBeProven:
    """`:Branch.merge_unproven` — the sweep's verdict, kept across passes that did not judge it."""

    async def _unproven(self, repo: Neo4jRepository) -> bool:
        return {row["name"]: row for row in await list_project_branches(repo, PID)}["feat"]["merge_unproven"]

    async def test_a_verdict_is_written_kept_and_cleared(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="m1", merge_proof="unproven"))
        assert await self._unproven(graph_repo) is True

        # Written for another reason (the tip moved) by a pass that did not judge: the verdict stands.
        written = await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="m2"))
        assert written >= 1
        assert await self._unproven(graph_repo) is True

        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="m2", merge_proof="settled"))
        assert await self._unproven(graph_repo) is False

    async def test_a_branch_merged_into_the_default_is_never_called_unproven(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="m1", is_default=True),
                      BranchSpec(name="feat", tip_sha="m1", merge_proof="unproven")],
            merges=[MergeSpec(source="feat", target="main", kind="merge")],
        )

        assert await self._unproven(graph_repo) is False


class TestTheReaderIsToldWhy:
    """A reader on the default whose filter matches only a branch with an unproven merge is told so —
    the producer's half of the MCP notice (`_hiding_branches`)."""

    async def _hidden(self, repo: Neo4jRepository, proof: str) -> dict[str, Any]:
        await _sweep(repo, BranchSpec(name="feat", tip_sha="m1", parent="main", merge_proof=proof))
        await create_knowledge(
            repo, PID, "note", "zanzibar caching", "body",
            anchors=[BranchAnchor(repo_id=REPO, branch="feat", commit_sha="m1")],
        )
        reachability_cache.clear()
        listed = await list_knowledge(
            repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch="main", repo_id=REPO),
            name_match="zanzibar",
        )
        return listed["out_of_scope"]

    async def test_an_unproven_merge_is_named(self, graph_repo: Neo4jRepository) -> None:
        scoped = await self._hidden(graph_repo, "unproven")

        assert scoped["branches"] == ["feat"]
        assert scoped["unproven"] == ["feat"]

    async def test_a_branch_with_nothing_unproven_is_not(self, graph_repo: Neo4jRepository) -> None:
        scoped = await self._hidden(graph_repo, "settled")

        assert scoped["branches"] == ["feat"]
        assert scoped["unproven"] == []
