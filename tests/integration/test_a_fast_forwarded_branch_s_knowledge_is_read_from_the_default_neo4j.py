"""Acceptance: a branch fast-forwarded into the default is read from the default (ADR-061 amendment 2026-10-28).

The case of `knowledge/note/c9ac2fd33c67429b9fd01bd0670b787d`: the sweep records the merge with the
new kind ``fast-forward``, and the rest is the model as it was — the edge appearing IS the flow (§3),
so nothing is copied or re-anchored. Two more things must hold for the kind to be safe: a neighbour
that was NOT merged stays hidden, and the anchor is left where it was, because a fast-forward keeps
the source's commits (it is not one of ``_REWRITING_MERGES``).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import MERGE_KIND_FAST_FORWARD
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
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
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


async def _sweep(repo: Neo4jRepository, merges: list[MergeSpec]) -> None:
    await sync_branches(
        repo, project_id=PID, repo_id=REPO, merges=merges,
        branches=[
            BranchSpec(name="stable", tip_sha="tip-stable", is_default=True, is_base=True),
            BranchSpec(name="fix/ff", tip_sha="tip-ff", parent="stable"),
            BranchSpec(name="fix/other", tip_sha="tip-other", parent="stable"),
        ],
    )
    reachability_cache.clear()


async def _reads(repo: Neo4jRepository, branch: str) -> set[str]:
    listed = await list_knowledge(
        repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=REPO),
    )
    return {e["title"] for e in listed["entries"]}


@pytest_asyncio.fixture
async def written(graph_repo: Neo4jRepository) -> Neo4jRepository:
    await _sweep(graph_repo, [])
    for branch, title in (("fix/ff", "fast-forwarded work"), ("fix/other", "work nobody merged")):
        await create_knowledge(
            graph_repo, PID, "note", title, "body",
            anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=f"tip-{branch}")],
        )
    reachability_cache.clear()
    return graph_repo


@pytest.mark.integration
@pytest.mark.asyncio
class TestAFastForwardIntoTheDefault:
    async def test_before_it_the_default_does_not_see_the_branch(self, written: Neo4jRepository) -> None:
        assert "fast-forwarded work" not in await _reads(written, "stable")

    async def test_after_it_the_default_reads_the_branch_s_knowledge(self, written: Neo4jRepository) -> None:
        await _sweep(written, [MergeSpec(source="fix/ff", target="stable", kind=MERGE_KIND_FAST_FORWARD)])

        assert "fast-forwarded work" in await _reads(written, "stable")

    async def test_a_neighbour_nobody_merged_stays_hidden(self, written: Neo4jRepository) -> None:
        await _sweep(written, [MergeSpec(source="fix/ff", target="stable", kind=MERGE_KIND_FAST_FORWARD)])

        assert "work nobody merged" not in await _reads(written, "stable")
        assert "work nobody merged" not in await _reads(written, "fix/ff")

    async def test_the_anchor_is_not_rewritten(self, written: Neo4jRepository) -> None:
        """A fast-forward keeps the source's commits: no anchor is moved onto a merge commit."""
        await _sweep(written, [MergeSpec(source="fix/ff", target="stable", kind=MERGE_KIND_FAST_FORWARD)])

        rows = await written.query(
            "MATCH (k:KnowledgeEntry {title: 'fast-forwarded work'})-[a:ANCHORED_IN]->(b:Branch) "
            "RETURN b.name AS branch, a.commit_sha AS sha",
        )
        assert [(r["branch"], r["sha"]) for r in rows] == [("fix/ff", "tip-fix/ff")]
