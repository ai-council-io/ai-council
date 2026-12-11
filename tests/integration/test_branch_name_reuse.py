"""Reusing a deleted branch's NAME must not resurrect its knowledge (D7).

A `:Branch` node is identified by `(project, repo, name)`. Deleting a branch only
flips a status field, and re-creating a branch with the same name flips it back
on the SAME node — carrying every `ANCHORED_IN` edge the previous incarnation
left behind.

Found live on `git_test`: an entry written on a `feat/reused` that was deleted
without ever being merged — and therefore archived by ADR-061 §12 — came back to
life on a completely unrelated branch that merely reused the string. Branch names
are recycled constantly (`hotfix`, `feat/fix`, a ticket id after a revert), so
this is not exotic.

The two branches share nothing but a name. Serving abandoned knowledge to
somebody else's work is a leak, not a recovery.

The fix records an INCARNATION on the branch and stamps it on each anchor: a
resurrection bumps the branch's, so the old anchors no longer match. A rebase or
force-push does NOT bump it — the branch never passed through `deleted`, and it
is the same line of work rewritten.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches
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


async def _sweep(repo: Neo4jRepository, names: list[tuple[str, str]]) -> None:
    """Report exactly *names* as (branch, tip) for this repository."""
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(
                name=n, tip_sha=t, is_default=(n == "main"), is_base=(n == "main"),
                parent="" if n == "main" else "main",
            )
            for n, t in names
        ],
        merges=[],
    )
    reachability_cache.clear()


async def _write(repo: Neo4jRepository, branch: str, title: str, sha: str) -> None:
    await create_knowledge(
        repo, PID, "note", title, "body",
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=sha)],
    )
    reachability_cache.clear()


async def _titles(repo: Neo4jRepository, branch: str) -> set[str]:
    listed = await list_knowledge(
        repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=REPO),
    )
    return {e["title"] for e in listed["entries"]}


@pytest.mark.integration
@pytest.mark.asyncio
class TestAReusedBranchName:
    async def _abandon_then_reuse(self, repo: Neo4jRepository) -> None:
        await _sweep(repo, [("main", "m1"), ("feat/x", "old-tip")])
        await _write(repo, "feat/x", "the abandoned work", "old-tip")
        # Deleted without a merge — §12 archives it.
        await _sweep(repo, [("main", "m1")])
        # Someone else creates a branch that happens to share the name.
        await _sweep(repo, [("main", "m1"), ("feat/x", "unrelated-tip")])

    async def test_the_abandoned_entry_does_not_come_back(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._abandon_then_reuse(graph_repo)

        assert "the abandoned work" not in await _titles(graph_repo, "feat/x")

    async def test_the_new_incarnation_still_reads_its_own_line(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Guard against fixing the leak by breaking the branch: the new branch
        must still see what its base knows, and what it writes itself."""
        await self._abandon_then_reuse(graph_repo)
        await _write(graph_repo, "main", "how deployment works", "m1")
        await _write(graph_repo, "feat/x", "the new work", "unrelated-tip")

        titles = await _titles(graph_repo, "feat/x")
        assert "how deployment works" in titles
        assert "the new work" in titles

    async def test_the_archived_entry_is_not_visible_anywhere(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._abandon_then_reuse(graph_repo)

        assert "the abandoned work" not in await _titles(graph_repo, "main")


@pytest.mark.integration
@pytest.mark.asyncio
class TestWhatMustStillSurvive:
    async def test_a_force_push_does_not_orphan_the_entry(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A rebase rewrites every SHA but never passes through `deleted`. It is
        the same line of work, and its knowledge must stay."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "before")])
        await _write(graph_repo, "feat/x", "written before the rebase", "before")
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "after-rewrite")])

        assert "written before the rebase" in await _titles(graph_repo, "feat/x")

    async def test_a_merged_then_deleted_branch_keeps_its_knowledge(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """`merged` beats `deleted`, and a later branch of the same name must not
        inherit the entry either — it reaches readers through the MERGE, not
        through the name."""
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True),
                BranchSpec(name="feat/x", tip_sha="t1", parent="main"),
            ],
            merges=[],
        )
        reachability_cache.clear()
        await _write(graph_repo, "feat/x", "merged work", "t1")
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="m2", is_default=True, is_base=True),
            ],
            merges=[MergeSpec(source="feat/x", target="main",
                              merge_commit_sha="m2", kind="merge")],
        )
        reachability_cache.clear()

        assert "merged work" in await _titles(graph_repo, "main")
