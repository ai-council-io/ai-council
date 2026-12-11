"""Knowledge written on a branch Council cannot see must survive the sweep.

The branch dimension is about RELEVANCE: knowledge lives beside the code it
describes. That has to hold for code Council has not got, because the cases where
it has not are the ordinary ones — a task's branch lives in the VM stand until
somebody pushes, a developer may not be ready to push, and a branch testing a
hypothesis may never be pushed at all, nor should it have to be.

Two failures used to follow, and this file is the end-to-end proof that neither
does now. They span the write path, the sweep and the visibility traversal, so a
unit test of any one of them cannot see them.

1. **The entry was published to everyone.** Naming a branch Council did not know
   bound it to the project's DEFAULT branches — the exact opposite of the
   author's intent.
2. **The branch was then deleted, and the knowledge stranded.** The sweep marks
   as vanished whatever it does not find in the clone. Coming back from
   ``deleted`` counts as a NEW incarnation (D7), the visibility predicate
   requires the anchor's incarnation to match, so the entry went invisible for
   good at the moment the work was finally pushed.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, sync_branches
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
    """An AUTHORITATIVE sweep reporting exactly *names* as (branch, tip)."""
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


async def _write_on_unseen_branch(
    repo: Neo4jRepository, branch: str, title: str,
) -> int:
    """What ``store_knowledge`` does when the author names a branch.

    No commit: the work is not committed, or is committed only where Council
    cannot see it.
    """
    written = await create_knowledge(
        repo, PID, "note", title, "body",
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="")],
    )
    reachability_cache.clear()
    return written.get("anchor_count", 0) if isinstance(written, dict) else 0


async def _titles(repo: Neo4jRepository, branch: str) -> set[str]:
    listed = await list_knowledge(
        repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=REPO),
    )
    return {e["title"] for e in listed["entries"]}


@pytest.mark.integration
@pytest.mark.asyncio
class TestABranchCouncilHasNeverSeen:
    async def test_the_entry_stays_on_that_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """And is NOT handed to everyone reading the default branch, which is
        what binding to the defaults used to do."""
        await _sweep(graph_repo, [("main", "m1")])

        await _write_on_unseen_branch(graph_repo, "hypothesis/x", "maybe")

        assert "maybe" in await _titles(graph_repo, "hypothesis/x")
        assert "maybe" not in await _titles(graph_repo, "main")

    async def test_its_reader_still_sees_the_default_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A branch created with no parent would strand its reader: they would
        lose everything the project already knows. The default is the honest
        guess, and it is what keeps the reader whole."""
        await _sweep(graph_repo, [("main", "m1")])
        await create_knowledge(
            graph_repo, PID, "note", "what main knows", "body",
            anchors=[BranchAnchor(repo_id=REPO, branch="main", commit_sha="m1")],
        )
        reachability_cache.clear()

        await _write_on_unseen_branch(graph_repo, "hypothesis/x", "maybe")

        assert await _titles(graph_repo, "hypothesis/x") == {
            "maybe", "what main knows",
        }

    async def test_a_sweep_that_cannot_see_it_does_not_delete_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The defect this exists for. The sweep reads Council's clone; the
        branch is on somebody's laptop. Its absence there is a fact about the
        clone."""
        await _sweep(graph_repo, [("main", "m1")])
        await _write_on_unseen_branch(graph_repo, "hypothesis/x", "maybe")

        # Two more sweeps, neither of which can see the branch.
        await _sweep(graph_repo, [("main", "m2")])
        await _sweep(graph_repo, [("main", "m3")])

        assert "maybe" in await _titles(graph_repo, "hypothesis/x")

    async def test_the_knowledge_survives_the_branch_finally_being_pushed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The end of the story, and where the old behaviour lost everything:
        the branch had been marked deleted, so arriving in the clone made it a
        new incarnation and every anchor stopped matching."""
        await _sweep(graph_repo, [("main", "m1")])
        await _write_on_unseen_branch(graph_repo, "hypothesis/x", "maybe")
        await _sweep(graph_repo, [("main", "m2")])

        # Pushed at last; now the sweep reports it like any other branch.
        await _sweep(graph_repo, [("main", "m2"), ("hypothesis/x", "h1")])

        assert "maybe" in await _titles(graph_repo, "hypothesis/x")

    async def test_once_pushed_it_prunes_like_any_other_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The exemption must not be permanent. A branch the sweep has seen and
        then stops seeing was really deleted, and its abandoned knowledge is
        archived exactly as ADR-061 §12 says."""
        await _sweep(graph_repo, [("main", "m1")])
        await _write_on_unseen_branch(graph_repo, "hypothesis/x", "maybe")
        await _sweep(graph_repo, [("main", "m1"), ("hypothesis/x", "h1")])

        # Deleted without ever being merged.
        await _sweep(graph_repo, [("main", "m1")])

        assert "maybe" not in await _titles(graph_repo, "hypothesis/x")
