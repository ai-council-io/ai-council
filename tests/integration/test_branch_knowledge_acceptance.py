"""Acceptance for ADR-061: two agents, two branches, then a merge (B5.4).

This is the criterion the whole phase was built for, stated once, end to end:

1. Two agents work on two branches cut from the same default branch.
2. Each writes knowledge. Neither sees the other's — because neither branch is
   reachable from the other.
3. Both see what was written on the branch they were cut from.
4. One branch is merged. Now the other agent sees its knowledge.

Step 4 has **no step of its own** in the code, and that is the point of the
design (§3): after a merge the source's commits are ancestors of the target, so
its knowledge is reachable from there. The edge appearing IS the flow. If this
test ever needs a "now copy the knowledge across" call inserted to pass, the
model has been broken and a second mechanism has been added behind its back.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import (
    BranchSpec,
    MergeSpec,
    sync_branches,
)
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


def _branches() -> list[BranchSpec]:
    return [
        BranchSpec(
            name="stable", tip_sha="tip-stable", is_default=True, is_base=True,
        ),
        BranchSpec(name="feat/alice", tip_sha="tip-alice", parent="stable"),
        BranchSpec(name="feat/bob", tip_sha="tip-bob", parent="stable"),
    ]


async def _sweep(
    repo: Neo4jRepository, merges: list[MergeSpec] | None = None,
) -> None:
    """What the branch sweep does after reading the repository."""
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=_branches(), merges=merges or [],
    )
    reachability_cache.clear()


async def _write(repo: Neo4jRepository, branch: str, title: str) -> None:
    await create_knowledge(
        repo, PID, "note", title, "body",
        anchors=[
            BranchAnchor(
                repo_id=REPO, branch=branch, commit_sha=f"tip-{branch}",
            ),
        ],
    )
    reachability_cache.clear()


async def _reads(repo: Neo4jRepository, branch: str) -> set[str]:
    """What an agent standing on *branch* sees."""
    listed = await list_knowledge(
        repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=REPO),
    )
    return {e["title"] for e in listed["entries"]}


@pytest_asyncio.fixture
async def two_agents(graph_repo: Neo4jRepository) -> Neo4jRepository:
    """Alice and Bob, each on their own branch cut from stable."""
    await _sweep(graph_repo)
    await _write(graph_repo, "stable", "how deployment works")
    await _write(graph_repo, "feat/alice", "alice's caching decision")
    await _write(graph_repo, "feat/bob", "bob's retry decision")
    return graph_repo


@pytest.mark.integration
@pytest.mark.asyncio
class TestBeforeTheMerge:
    async def test_alice_does_not_see_bob_s_work(
        self, two_agents: Neo4jRepository,
    ) -> None:
        assert "bob's retry decision" not in await _reads(
            two_agents, "feat/alice",
        )

    async def test_bob_does_not_see_alice_s_work(
        self, two_agents: Neo4jRepository,
    ) -> None:
        assert "alice's caching decision" not in await _reads(
            two_agents, "feat/bob",
        )

    async def test_each_sees_their_own(
        self, two_agents: Neo4jRepository,
    ) -> None:
        """A guard against passing by hiding everything: an empty answer would
        satisfy the two tests above and mean the opposite of what they claim."""
        assert "alice's caching decision" in await _reads(
            two_agents, "feat/alice",
        )
        assert "bob's retry decision" in await _reads(two_agents, "feat/bob")

    async def test_both_see_what_the_line_they_were_cut_from_knows(
        self, two_agents: Neo4jRepository,
    ) -> None:
        """Visibility runs from descendant to ancestor: the branch inherits what
        stable knew when it was cut, and everything stable learns after."""
        for branch in ("feat/alice", "feat/bob"):
            assert "how deployment works" in await _reads(two_agents, branch)

    async def test_stable_sees_neither_feature(
        self, two_agents: Neo4jRepository,
    ) -> None:
        """The direction that matters most: unfinished feature work must not
        reach the branch everyone else reads."""
        assert await _reads(two_agents, "stable") == {"how deployment works"}


@pytest.mark.integration
@pytest.mark.asyncio
class TestAfterTheMerge:
    async def test_bob_now_sees_alice_s_work(
        self, two_agents: Neo4jRepository,
    ) -> None:
        """The acceptance, and note what did NOT happen: no knowledge was
        copied, re-anchored or re-indexed. Recording the merge is the whole
        change (§3)."""
        assert "alice's caching decision" not in await _reads(
            two_agents, "feat/bob",
        )

        await _sweep(two_agents, merges=[
            MergeSpec(
                source="feat/alice", target="stable",
                merge_commit_sha="merge-1",
            ),
        ])

        assert "alice's caching decision" in await _reads(
            two_agents, "feat/bob",
        )

    async def test_stable_sees_it_too(
        self, two_agents: Neo4jRepository,
    ) -> None:
        await _sweep(two_agents, merges=[
            MergeSpec(
                source="feat/alice", target="stable",
                merge_commit_sha="merge-1",
            ),
        ])

        assert "alice's caching decision" in await _reads(two_agents, "stable")

    async def test_alice_still_does_not_see_bob(
        self, two_agents: Neo4jRepository,
    ) -> None:
        """Merging one branch must not open the others. A model that leaks here
        would look correct in every test that only merges one thing."""
        await _sweep(two_agents, merges=[
            MergeSpec(
                source="feat/alice", target="stable",
                merge_commit_sha="merge-1",
            ),
        ])

        assert "bob's retry decision" not in await _reads(
            two_agents, "feat/alice",
        )


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheSafetyNet:
    async def test_a_project_without_a_branch_graph_is_never_filtered(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The condition for deploying any of this: a project that has not been
        swept has no branches and no anchors, and narrowing there would empty
        its knowledge base rather than scope it."""
        await create_knowledge(graph_repo, PID, "note", "legacy", "body")
        reachability_cache.clear()

        assert await _reads(graph_repo, "feat/whatever") == {"legacy"}

    async def test_the_lever_off_shows_everything(
        self, two_agents: Neo4jRepository,
    ) -> None:
        """``branch_scoped_reads`` is the single switch. With it off the product
        behaves exactly as it did before the phase — the invariant every block
        was held to."""
        listed = await list_knowledge(
            two_agents, PID, line=visibility.ReaderLine(branch="feat/bob", repo_id=REPO),
        )

        assert {e["title"] for e in listed["entries"]} == {
            "how deployment works",
            "alice's caching decision",
            "bob's retry decision",
        }
