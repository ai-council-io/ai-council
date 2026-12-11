"""``branch="*"`` means every branch — not "no rules".

The wide view was implemented as "do not filter at all", which silently dropped
two guards that have nothing to do with branch reachability:

1. **Incarnation.** A deleted branch whose name is later reused is a different
   line of work sharing a string (D7). The anchor carries the incarnation it was
   written against, and the narrow read requires it to match. Unfiltered, an
   entry archived with the OLD incarnation reappears — labelled with the branch
   name, which now belongs to somebody else's work. The label the wide view was
   given so a reader could judge becomes the thing that misleads them.

2. **Pending anchors.** ``pending`` means the work is committed nowhere Council
   can see, so it belongs to its own task stand and nowhere else (ADR-061 §4).
   Unfiltered, one stand's uncommitted notes are served to everybody.

Both were found by end-to-end run on ``git_test``, 2026-08-05, with every unit
and integration test green: nothing exercised the wide view against an archived
or pending anchor.

The second half of this file covers the sibling defect the same run exposed: an
anchor that is ``pending`` because there is no commit ANYWHERE — a branch Council
has not seen — is not stand-scoped work, and must not be hidden from a reader who
happens to be inside a stand.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import ANCHOR_PENDING, BranchAnchor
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


async def _write(
    repo: Neo4jRepository, branch: str, title: str, sha: str, task: str = "",
) -> None:
    await create_knowledge(
        repo, PID, "note", title, "body",
        anchors=[BranchAnchor(
            repo_id=REPO, branch=branch, commit_sha=sha, task_id=task,
        )],
    )
    reachability_cache.clear()


async def _titles(
    repo: Neo4jRepository, branch: str, task: str = "",
) -> set[str]:
    listed = await list_knowledge(
        repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=REPO, task_id=task),
    )
    return {e["title"] for e in listed["entries"]}


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheWideViewStillArchives:
    async def _abandon_then_reuse(self, repo: Neo4jRepository) -> None:
        await _sweep(repo, [("main", "m1"), ("feat/x", "old-tip")])
        await _write(repo, "feat/x", "the abandoned work", "old-tip")
        # Deleted without ever being merged — §12 archives it.
        await _sweep(repo, [("main", "m1")])
        # Somebody else takes the name for unrelated work.
        await _sweep(repo, [("main", "m1"), ("feat/x", "unrelated-tip")])

    async def test_an_archived_entry_stays_out_of_the_wide_view(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """It is invisible to a reader ON the branch, so serving it to a reader
        asking for EVERY branch is not "more" — it is a contradiction."""
        await self._abandon_then_reuse(graph_repo)

        assert "the abandoned work" not in await _titles(graph_repo, "feat/x")
        assert "the abandoned work" not in await _titles(graph_repo, BRANCH_ALL)

    async def test_the_wide_view_still_shows_live_work(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The guard must not cost the wide view its purpose."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/live", "f1")])
        await _write(graph_repo, "feat/live", "work in progress", "f1")

        assert "work in progress" not in await _titles(graph_repo, "main")
        assert "work in progress" in await _titles(graph_repo, BRANCH_ALL)


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheWideViewDoesNotOpenSomebodyElsesStand:
    async def test_another_stands_pending_work_stays_in_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """``pending`` means committed nowhere Council can see, so it belongs to
        its own stand (ADR-061 §4). "Every branch" is not "every stand"."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/stand", "f1")])
        await _write(
            graph_repo, "feat/stand", "someone else's uncommitted note", "",
            task="task-owned-by-somebody-else",
        )

        assert "someone else's uncommitted note" not in await _titles(
            graph_repo, BRANCH_ALL,
        )

    async def test_its_own_stand_still_reads_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An agent that cannot read back what it just wrote is being lied to
        about its own work."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/stand", "f1")])
        await _write(
            graph_repo, "feat/stand", "my uncommitted note", "", task="my-task",
        )

        assert "my uncommitted note" in await _titles(
            graph_repo, "feat/stand", task="my-task",
        )


@pytest.mark.integration
@pytest.mark.asyncio
class TestAnUnownedPendingAnchorIsNotStandScoped:
    """The sibling defect: ``pending`` carries two meanings that must not share
    a rule.

    An anchor is ``pending`` whenever it has no commit. Inside a task stand that
    means "uncommitted work, private to this stand". On a branch Council has
    never seen it means something else entirely: there IS no commit anywhere,
    the branch lives on somebody's machine, and the entry belongs to that branch
    for everyone who reads it — there is no stand to be private to.

    Keying the guard on the anchor's task alone conflated the two: an entry
    written on an unpushed branch became invisible to any reader inside a stand,
    including the agent that wrote it. Ordinary since unseen branches started
    anchoring (2026-08-05); before that such a write landed on the defaults as
    ``anchored`` and the case could not arise.
    """

    async def test_it_is_visible_from_inside_a_stand_too(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo, [("main", "m1"), ("feat/unpushed", "")])
        await _write(graph_repo, "feat/unpushed", "written before any push", "")

        assert "written before any push" in await _titles(
            graph_repo, "feat/unpushed",
        )
        assert "written before any push" in await _titles(
            graph_repo, "feat/unpushed", task="some-unrelated-task",
        )

    async def test_it_does_not_leak_to_another_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Unowned does not mean unscoped: it still lives on ITS branch."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/unpushed", "")])
        await _write(graph_repo, "feat/unpushed", "written before any push", "")

        assert "written before any push" not in await _titles(graph_repo, "main")

    async def test_the_state_is_still_pending(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The fix is about who may READ it, not about pretending it is
        committed — the promotion to ``anchored`` on the first sweep with a tip
        is what makes the record honest."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/unpushed", "")])
        await _write(graph_repo, "feat/unpushed", "written before any push", "")

        rows = await graph_repo.query(
            "MATCH (k:KnowledgeEntry {project_id: $pid})-[a:ANCHORED_IN]->(:Branch) "
            "WHERE k.title = $title RETURN a.anchor_state AS state",
            pid=PID, title="written before any push",
        )

        assert [r["state"] for r in rows] == [ANCHOR_PENDING]
