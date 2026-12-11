"""Moving a misfiled knowledge entry to the branch it belongs on — on a real graph (ADR-116).

The reported case (K3CRM, 2026-09-18): parallel worktrees of one repository, a session that
read a file in a neighbour worktree, and a knowledge entry anchored on that neighbour's
branch — which exists on nobody's origin, so ordinary readers cannot see the entry at all.
Until ADR-116 there was no repair: the anchor was never revised, and deleting the entry and
storing it again under the same title REVIVED it with the old anchor.

What the unit tests of `move_entry_anchors` cannot show, and this file does, is the READER's
view: that the Cypher detach matches the pairs Neo4j actually holds, and that visibility — a
traversal over `ANCHORED_IN`, incarnations and parents — follows the edges the move wrote.

Nothing here clears the visibility cache after a write, and that is deliberate: the product
does not either. A test that dropped the cache after every write could not see the one defect
that lives between a write and the next read (`TestTheReaderOnTheTarget`).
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
from graph_service.domain.knowledge.lifecycle import MoveAsk, delete_knowledge, move_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
MINE = "PROJ-10831"        # the session's own worktree, pushed
NEIGHBOUR = "PROJ-10853"   # the slot the session glanced into, never pushed
UNPUSHED = "PROJ-10999"    # a branch nobody has pushed, which a reader is ALREADY on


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


async def _sweep(repo: Neo4jRepository) -> None:
    """The clone Council sweeps holds `main` and the session's own pushed branch only."""
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True, parent=""),
            BranchSpec(name=MINE, tip_sha="k1", is_default=False, is_base=False, parent="main"),
        ],
        merges=[],
    )


async def _store(repo: Neo4jRepository, title: str, branch: str) -> str:
    """What `store_knowledge` sends: anchors MEASURED from the caller's tree, no commit."""
    written = await create_knowledge(
        repo, PID, "note", title, "body",
        author_ids=[AUTHOR],
        upsert_by_title=True,
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="")],
    )
    assert isinstance(written, dict)
    return str(written["fqn"])


async def _titles(repo: Neo4jRepository, branch: str) -> set[str]:
    listed = await list_knowledge(
        repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=REPO),
    )
    return {e["title"] for e in listed["entries"]}


@pytest.mark.integration
@pytest.mark.asyncio
class TestMovingAMisfiledEntry:
    async def test_the_misfiled_entry_is_invisible_where_its_author_works(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The precondition, asserted rather than assumed: without it the move below
        would pass on a graph where the entry was visible all along."""
        await _sweep(graph_repo)
        await _store(graph_repo, "the finding", NEIGHBOUR)

        assert "the finding" not in await _titles(graph_repo, MINE)
        assert "the finding" in await _titles(graph_repo, NEIGHBOUR)

    async def test_after_the_move_it_is_where_its_author_works_and_only_there(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "the finding", NEIGHBOUR)

        result = await move_knowledge(graph_repo, PID, fqn, MoveAsk(
            anchors=[BranchAnchor(repo_id=REPO, branch=MINE, commit_sha="")],
            caller_user_id=AUTHOR, caller_may_move_any=False,
        ))

        assert result["moved"] is True
        assert result["anchored_before"] == [NEIGHBOUR]
        assert result["anchored_branches"] == [MINE]
        assert "the finding" in await _titles(graph_repo, MINE)
        assert "the finding" not in await _titles(graph_repo, NEIGHBOUR)
        # And the default line still does not see work that was never merged.
        assert "the finding" not in await _titles(graph_repo, "main")

    async def test_the_move_leaves_other_entries_on_the_old_branch_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "the finding", NEIGHBOUR)
        await _store(graph_repo, "the neighbour's own note", NEIGHBOUR)

        await move_knowledge(graph_repo, PID, fqn, MoveAsk(
            anchors=[BranchAnchor(repo_id=REPO, branch=MINE, commit_sha="")],
            caller_user_id=AUTHOR, caller_may_move_any=False,
        ))

        assert "the neighbour's own note" in await _titles(graph_repo, NEIGHBOUR)


@pytest.mark.integration
@pytest.mark.asyncio
class TestReviving:
    async def test_a_new_write_places_a_revived_entry_where_its_writer_works(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The trap from the report: delete, store again from the right tree, and the entry
        came back on the WRONG branch, so the error could not be fixed in place."""
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "the finding", NEIGHBOUR)
        await delete_knowledge(graph_repo, PID, fqn, caller_user_id=AUTHOR)

        revived = await create_knowledge(
            graph_repo, PID, "note", "the finding", "body, corrected",
            author_ids=[AUTHOR],
            upsert_by_title=True,
            anchors=[BranchAnchor(repo_id=REPO, branch=MINE, commit_sha="")],
        )

        assert isinstance(revived, dict)
        assert revived["fqn"] == fqn, "the same entry came back, not a duplicate"
        assert revived.get("restored") is True
        assert revived.get("reanchored_from") == [NEIGHBOUR]
        assert "the finding" in await _titles(graph_repo, MINE)
        assert "the finding" not in await _titles(graph_repo, NEIGHBOUR)

    async def test_an_edit_of_a_live_entry_still_does_not_move_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control, and the half of ADR-061 that stays: storing over a LIVE entry from
        another branch changes its body and not its place."""
        await _sweep(graph_repo)
        await _store(graph_repo, "settled", "main")

        await _store(graph_repo, "settled", MINE)

        assert "settled" in await _titles(graph_repo, "main")


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheReaderOnTheTarget:
    """The hooks ask about every file, so the reader on a branch has ALWAYS asked just before a
    write lands there. On a branch nobody has pushed that question found no branch, and the
    answer — the default view — was cached. The write then recorded the branch; the cached
    answer must not outlive it, or the knowledge base hides what it was just told."""

    async def test_an_entry_written_on_an_unpushed_branch_is_seen_there_at_once(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        assert "fresh" not in await _titles(graph_repo, UNPUSHED)  # the hook's read

        await _store(graph_repo, "fresh", UNPUSHED)

        assert "fresh" in await _titles(graph_repo, UNPUSHED)

    async def test_an_entry_moved_onto_an_unpushed_branch_is_seen_there_at_once(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo)
        fqn = await _store(graph_repo, "settled", "main")
        # The hook's read: no such branch yet, so the default view — which has the entry.
        assert "settled" in await _titles(graph_repo, UNPUSHED)

        await move_knowledge(graph_repo, PID, fqn, MoveAsk(
            anchors=[BranchAnchor(repo_id=REPO, branch=UNPUSHED, commit_sha="")],
            caller_user_id=AUTHOR, caller_may_move_any=False,
        ))

        assert "settled" in await _titles(graph_repo, UNPUSHED)
        assert "settled" not in await _titles(graph_repo, "main")
