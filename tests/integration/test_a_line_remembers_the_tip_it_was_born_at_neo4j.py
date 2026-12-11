"""KR-19: a line remembers the tip it was born at — `:Branch.tip_first_recorded`, written by the one
statement that writes a tip (`branches.UPSERT_BRANCHES`), against a real Neo4j.

`branches.worked_on` reads it: a line still at its first recorded tip is not worked on (a release line
is a snapshot of ``stable`` with one machine commit, and that commit is its birth). The rules live inside
the statement, so only a real store can tell them from their opposites:

* a new line records the tip it is created with, and a later tip never moves it — a force-push
  included: a moved tip is work, and must read as work;
* a line coming back from ``deleted`` is a new incarnation (ADR-061 §12) and records its first tip anew;
* a caller that does not know the tip records nothing — and on a revival drops the old line's;
* a line written before the rollout gets the field at the first write after it, and the branch sweep
  writes it for the field alone: the sweep writes only the difference (ADR-105).

WHAT TURNS THIS RED: the writer not setting the field, or setting it on every write; a revival keeping
the previous incarnation's first tip; an empty tip recorded; the sweep's comparison not counting the
missing field as a difference.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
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

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-04")]

PID = "19191919-1919-1919-1919-191919191919"
REPO = "29292929-2929-2929-2929-292929292929"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """A real repository on the shared container, a clean keyspace per test."""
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


async def _branch(repo: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await repo.query("MATCH (b:Branch {fqn: $fqn}) RETURN b", fqn=branch_fqn(PID, REPO, name))
    return dict(rows[0]["b"]) if rows else {}


async def _sweep(repo: Neo4jRepository, *specs: BranchSpec) -> int:
    stats = await sync_branches(repo, project_id=PID, repo_id=REPO, branches=list(specs))
    assert not stats.refused, stats.refused
    return stats.branches_upserted


class TestTheFirstTipIsRecordedOnce:
    async def test_a_new_line_records_the_tip_it_is_created_with(self, graph_repo: Neo4jRepository) -> None:
        await _sweep(graph_repo, BranchSpec(name="release-1", tip_sha="r1"))

        assert (await _branch(graph_repo, "release-1"))["tip_first_recorded"] == "r1"

    async def test_a_later_tip_moves_the_tip_and_not_the_first_one(self, graph_repo: Neo4jRepository) -> None:
        """A commit — or a force-push: the branch never passed through ``deleted``, so it is the same line,
        and its tip moving off the first one is exactly what reads as work."""
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="cut"))
        await _sweep(graph_repo, BranchSpec(name="feat", tip_sha="s1"))
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="feat", tip_sha="rewritten")

        node = await _branch(graph_repo, "feat")
        assert (node["tip_sha"], node["tip_first_recorded"]) == ("rewritten", "cut")

    async def test_a_line_back_from_deleted_records_its_first_tip_anew(self, graph_repo: Neo4jRepository) -> None:
        """The name was recycled (ADR-061 §12): the previous line's birth says nothing about this one."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix", tip_sha="old")
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix", tip_sha="old2")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="hotfix", status=BRANCH_STATUS_DELETED,
        )
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix", tip_sha="new")

        node = await _branch(graph_repo, "hotfix")
        assert (node["incarnation"], node["tip_first_recorded"]) == ("2", "new")

    async def test_a_revival_by_a_caller_who_knows_no_tip_drops_the_old_line_s_first_tip(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A workspace task registering the branch it created knows no tip. Keeping the old incarnation's
        first tip would judge the new line against a birth that was not its own; recording nothing leaves
        it to its age until the sweep records the tip it reads."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix", tip_sha="old")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="hotfix", status=BRANCH_STATUS_DELETED,
        )
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix", observed=False)

        assert "tip_first_recorded" not in await _branch(graph_repo, "hotfix")

        await _sweep(graph_repo, BranchSpec(name="hotfix", tip_sha="new"))
        assert (await _branch(graph_repo, "hotfix"))["tip_first_recorded"] == "new"

    async def test_a_caller_who_knows_no_tip_records_none(self, graph_repo: Neo4jRepository) -> None:
        """An empty tip is «could not read it», and a first tip is a claim about a commit."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="task/1", observed=False)

        assert "tip_first_recorded" not in await _branch(graph_repo, "task/1")


class TestALineFromBeforeTheRollout:
    async def _legacy(self, repo: Neo4jRepository, tip: str) -> None:
        """A line as every live line stood before KR-19: written by the sweep, no first tip."""
        await _sweep(repo, BranchSpec(name="release-0", tip_sha=tip, tip_committed_at="2026-10-25T17:19:00Z"))
        await repo.query("MATCH (b:Branch {fqn: $fqn}) REMOVE b.tip_first_recorded",
                         fqn=branch_fqn(PID, REPO, "release-0"))

    async def test_the_sweep_writes_it_for_the_field_alone_and_records_the_tip_it_reads(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._legacy(graph_repo, "r0")

        written = await _sweep(
            graph_repo, BranchSpec(name="release-0", tip_sha="r0", tip_committed_at="2026-10-25T17:19:00Z"),
        )
        again = await _sweep(
            graph_repo, BranchSpec(name="release-0", tip_sha="r0", tip_committed_at="2026-10-25T17:19:00Z"),
        )

        assert (written, (await _branch(graph_repo, "release-0"))["tip_first_recorded"], again) == (1, "r0", 0), (
            "nothing but the field differed, so only the field's absence can have written it — and once "
            "recorded, the line is settled again"
        )

    async def test_a_write_that_knows_no_tip_leaves_it_without_one(self, graph_repo: Neo4jRepository) -> None:
        """The control for the test above: the field comes from a tip read, not from any write."""
        await self._legacy(graph_repo, "r0")

        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="release-0", observed=False)

        node = await _branch(graph_repo, "release-0")
        assert (node["status"], "tip_first_recorded" in node) == (BRANCH_STATUS_ACTIVE, False)
