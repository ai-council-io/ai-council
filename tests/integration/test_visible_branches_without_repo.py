"""A bare branch name is readable across repositories (E2E 2026-08-02, D1).

`VISIBLE_BRANCHES` pinned `repo_id` in its anchor match, so a reader who named a
branch but not a repository matched NOTHING and `read_scope` fell back to the
base layer. The reader was served the default branch's knowledge and could not
tell: it looks exactly like the documented "unknown branch" degradation, except
the branch is perfectly well known.

Found live: alice, reading from `e2e/alice` without a repo, could not see her own
entry.

It is also the opposite of the write path. `resolve_anchors` binds a bare branch
name to EVERY repository that has one by that name — because a task branch is
created with the same name in each repository it touches (B1.5.a). The read must
answer the same question the write asked.

Against real Neo4j because it is a Cypher change: a unit fake records parameters
but cannot tell a query that matches nothing from one that matches everything.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import (
    BranchSpec,
    branch_fqn,
    sync_branches,
    visible_branches_by_distance,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer


async def visible_branch_fqns(store: object, **where: str) -> list[str]:
    """The visible set, as the traversal's rows name it."""
    return [row["fqn"] for row in await visible_branches_by_distance(store, **where)]  # type: ignore[arg-type]

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_B = "33333333-3333-3333-3333-333333333333"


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
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _seed(repo: Neo4jRepository, repo_id: str) -> None:
    await sync_branches(
        repo, project_id=PID, repo_id=repo_id,
        branches=[
            BranchSpec(name="main", tip_sha=f"tip-main-{repo_id}", is_default=True),
            BranchSpec(
                name="feat/x", tip_sha=f"tip-x-{repo_id}", parent="main",
                parent_inferred=True,
            ),
        ],
        merges=[],
    )


@pytest.mark.integration
@pytest.mark.asyncio
class TestABareBranchName:
    async def test_it_still_sees_its_own_line(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The defect as observed: without a repo the reader saw nothing of its
        own branch and was quietly served the base."""
        await _seed(graph_repo, REPO_A)

        seen = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id="", name="feat/x",
        )

        assert branch_fqn(PID, REPO_A, "feat/x") in seen
        assert branch_fqn(PID, REPO_A, "main") in seen

    async def test_it_answers_for_every_repository_that_has_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Same question the write asks: a task branch is created with the same
        name in each repository it touches (ADR-046, B1.5.a)."""
        await _seed(graph_repo, REPO_A)
        await _seed(graph_repo, REPO_B)

        seen = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id="", name="feat/x",
        )

        assert branch_fqn(PID, REPO_A, "feat/x") in seen
        assert branch_fqn(PID, REPO_B, "feat/x") in seen

    async def test_a_named_repository_still_narrows(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Naming one must keep meaning one — otherwise the fix trades a silent
        narrowing for a silent widening."""
        await _seed(graph_repo, REPO_A)
        await _seed(graph_repo, REPO_B)

        seen = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
        )

        assert branch_fqn(PID, REPO_A, "feat/x") in seen
        assert branch_fqn(PID, REPO_B, "feat/x") not in seen

    async def test_another_project_is_never_reached(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _seed(graph_repo, REPO_A)

        seen = await visible_branch_fqns(
            graph_repo,
            project_id="99999999-9999-9999-9999-999999999999",
            repo_id="",
            name="feat/x",
        )

        assert seen == []

    async def test_a_genuinely_unknown_branch_still_sees_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The real degradation must survive the fix: a branch nobody pushed
        cannot be placed, and its reader gets the base rather than everything."""
        await _seed(graph_repo, REPO_A)

        seen = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id="", name="feat/never-pushed",
        )

        assert seen == []
