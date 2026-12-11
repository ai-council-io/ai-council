"""A branch that comes back on its own line keeps its knowledge (ADR-167).

Measured on production 2026-09-25: 20 live entries of one project were invisible to every read —
the default view, their branch's own, and the wide one. Each sat on a branch that had passed
through ``deleted`` and come back, which gave the branch a new incarnation; the visibility
predicate requires the anchor's incarnation to match the branch's, so the old anchors stopped
admitting their entries. For all 14 distinct (anchor commit, branch tip) pairs the commit was an
ancestor of the tip — the branches had come back on the SAME line of work.

Two halves, both against real Neo4j because both are about what the graph answers:

* re-admission — an anchor proved to be on the current line is moved onto the current
  incarnation, and the entry is visible again; an anchor that changed since it was listed is not;
* deferred deletion — a branch the clone lacks because the mirror has not fetched it yet is not
  marked deleted, so it never gets a new incarnation in the first place.

Which anchors are on the current line is decided by git in the orchestrator's sweep, and is
tested there against real repositories (``commit_ancestry``). Here the proof arrives as data.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import (
    AnchorReadmission,
    BranchAnchor,
    readmit_anchors,
    stale_anchors,
)
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import ListingLayers, list_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
ENTRY_TITLE = "written on the line before the branch vanished"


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


async def _sweep(
    repo: Neo4jRepository,
    names: list[tuple[str, str]],
    *,
    unmirrored: tuple[str, ...] = (),
    deletions_deferred: str = "",
) -> int:
    """Report exactly *names* as (branch, tip); return how many deletions were deferred."""
    stats = await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(
                name=n, tip_sha=t, is_default=(n == "main"), is_base=(n == "main"),
                parent="" if n == "main" else "main",
            )
            for n, t in names
        ],
        merges=[],
        unmirrored=unmirrored,
        deletions_deferred=deletions_deferred,
    )
    reachability_cache.clear()
    return stats.deletions_deferred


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


async def _status(repo: Neo4jRepository, name: str) -> tuple[str, str]:
    rows = await repo.query(
        "MATCH (b:Branch {project_id: $pid, repo_id: $repo, name: $name}) "
        "RETURN b.status AS status, coalesce(b.incarnation, '1') AS incarnation",
        pid=PID, repo=REPO, name=name,
    )
    return str(rows[0]["status"]), str(rows[0]["incarnation"])


async def _vanish_and_return(repo: Neo4jRepository) -> None:
    """The production shape: written on feat/x at c1, the branch vanishes from one pass, and
    comes back at c2 — a descendant of c1 in git, which is what the sweep proves before it asks
    for a re-admission."""
    await _sweep(repo, [("main", "m1"), ("feat/x", "c1")])
    await _write(repo, "feat/x", ENTRY_TITLE, "c1")
    await _sweep(repo, [("main", "m1")])
    await _sweep(repo, [("main", "m1"), ("feat/x", "c2")])


@pytest.mark.integration
@pytest.mark.asyncio
class TestAReturnedBranchHidesItsKnowledgeUntilReadmitted:
    async def test_the_new_incarnation_hides_the_entry_everywhere(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The defect, reproduced — without it the re-admission tests below prove nothing."""
        await _vanish_and_return(graph_repo)

        assert await _status(graph_repo, "feat/x") == ("active", "2")
        assert ENTRY_TITLE not in await _titles(graph_repo, "feat/x")
        assert ENTRY_TITLE not in await _titles(graph_repo, "*")

    async def test_the_stale_anchor_is_listed_with_what_the_proof_needs(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _vanish_and_return(graph_repo)

        rows = await stale_anchors(graph_repo, project_id=PID, repo_id=REPO)

        assert [(r.branch, r.commit_sha, r.anchor_incarnation, r.branch_incarnation)
                for r in rows] == [("feat/x", "c1", "1", "2")]
        assert rows[0].provable
        assert rows[0].branch_tip_sha == "c2"

    async def test_a_readmitted_anchor_brings_the_entry_back(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _vanish_and_return(graph_repo)
        [row] = await stale_anchors(graph_repo, project_id=PID, repo_id=REPO)

        result = await readmit_anchors(
            graph_repo, project_id=PID, repo_id=REPO,
            anchors=[AnchorReadmission(
                entry_fqn=row.entry_fqn, branch=row.branch, commit_sha=row.commit_sha,
                from_incarnation=row.anchor_incarnation, to_incarnation=row.branch_incarnation,
            )],
        )
        reachability_cache.clear()

        assert len(result.readmitted) == 1
        assert result.changed_since_listed == 0
        assert ENTRY_TITLE in await _titles(graph_repo, "feat/x")
        assert ENTRY_TITLE in await _titles(graph_repo, "*")
        assert await stale_anchors(graph_repo, project_id=PID, repo_id=REPO) == []

    async def test_an_anchor_that_changed_since_it_was_listed_is_left_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Compare-and-set: a proof about incarnation 1 says nothing about an anchor that is on
        some other incarnation now."""
        await _vanish_and_return(graph_repo)
        [row] = await stale_anchors(graph_repo, project_id=PID, repo_id=REPO)

        result = await readmit_anchors(
            graph_repo, project_id=PID, repo_id=REPO,
            anchors=[AnchorReadmission(
                entry_fqn=row.entry_fqn, branch=row.branch, commit_sha=row.commit_sha,
                from_incarnation="7", to_incarnation=row.branch_incarnation,
            )],
        )
        reachability_cache.clear()

        assert result.readmitted == []
        assert result.changed_since_listed == 1
        assert ENTRY_TITLE not in await _titles(graph_repo, "feat/x")

    async def test_a_branch_that_moved_on_again_is_left_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The proof was taken against incarnation 2's tip. If the branch went through deleted
        once more meanwhile, that tip may belong to other work."""
        await _vanish_and_return(graph_repo)
        [row] = await stale_anchors(graph_repo, project_id=PID, repo_id=REPO)
        await _sweep(graph_repo, [("main", "m1")])
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c3")])

        result = await readmit_anchors(
            graph_repo, project_id=PID, repo_id=REPO,
            anchors=[AnchorReadmission(
                entry_fqn=row.entry_fqn, branch=row.branch, commit_sha=row.commit_sha,
                from_incarnation=row.anchor_incarnation, to_incarnation=row.branch_incarnation,
            )],
        )

        assert result.readmitted == []

    async def test_a_deleted_branch_keeps_its_entry_archived(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """ADR-061 §12 is untouched: a branch gone for good lists no stale anchor to re-admit."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c1")])
        await _write(graph_repo, "feat/x", ENTRY_TITLE, "c1")
        await _sweep(graph_repo, [("main", "m1")])

        assert await stale_anchors(graph_repo, project_id=PID, repo_id=REPO) == []

    async def test_a_branch_deleted_again_after_it_came_back_lists_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The input where the status filter is the ONLY thing that decides: the anchor is stale
        by incarnation (1 against 2), and the branch is gone again. The test above cannot tell —
        its anchor shares the branch's incarnation, so it is not stale at all."""
        await _vanish_and_return(graph_repo)
        await _sweep(graph_repo, [("main", "m1")])

        assert await _status(graph_repo, "feat/x") == ("deleted", "2")
        assert await stale_anchors(graph_repo, project_id=PID, repo_id=REPO) == []

    async def test_a_proof_about_another_commit_is_left_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Compare-and-set on the commit: git proved THAT commit is on the line, and the anchor
        now names a different one (a squash repair moves anchors onto the merge commit)."""
        await _vanish_and_return(graph_repo)
        [row] = await stale_anchors(graph_repo, project_id=PID, repo_id=REPO)

        result = await readmit_anchors(
            graph_repo, project_id=PID, repo_id=REPO,
            anchors=[AnchorReadmission(
                entry_fqn=row.entry_fqn, branch=row.branch, commit_sha="c-proved-elsewhere",
                from_incarnation=row.anchor_incarnation, to_incarnation=row.branch_incarnation,
            )],
        )
        reachability_cache.clear()

        assert result.readmitted == []
        assert result.changed_since_listed == 1
        assert ENTRY_TITLE not in await _titles(graph_repo, "feat/x")


@pytest.mark.integration
@pytest.mark.asyncio
class TestABranchTheCloneLacksIsNotDeleted:
    async def test_an_unmirrored_branch_stays_active_and_keeps_its_incarnation(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c1")])
        await _write(graph_repo, "feat/x", ENTRY_TITLE, "c1")

        deferred = await _sweep(graph_repo, [("main", "m1")], unmirrored=("feat/x",))
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c2")])

        assert deferred == 1
        assert await _status(graph_repo, "feat/x") == ("active", "1")
        assert ENTRY_TITLE in await _titles(graph_repo, "feat/x")

    async def test_a_pass_that_cannot_vouch_for_the_forge_marks_nothing_deleted(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c1"), ("feat/y", "y1")])

        deferred = await _sweep(
            graph_repo, [("main", "m1")],
            deletions_deferred="the branch mirror has not listed the forge's heads yet",
        )

        assert deferred == 2
        assert await _status(graph_repo, "feat/x") == ("active", "1")
        assert await _status(graph_repo, "feat/y") == ("active", "1")

    async def test_control_without_either_the_absent_branch_is_deleted(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The same input without the caller's word marks it deleted — so the two tests above
        are about the new fields, not about a sweep that never deletes."""
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c1")])

        deferred = await _sweep(graph_repo, [("main", "m1")])

        assert deferred == 0
        assert (await _status(graph_repo, "feat/x"))[0] == "deleted"

    async def test_unmirrored_defers_only_the_names_it_carries(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _sweep(graph_repo, [("main", "m1"), ("feat/x", "c1"), ("feat/gone", "g1")])

        deferred = await _sweep(graph_repo, [("main", "m1")], unmirrored=("feat/x",))

        assert deferred == 1
        assert (await _status(graph_repo, "feat/x"))[0] == "active"
        assert (await _status(graph_repo, "feat/gone"))[0] == "deleted"


ME = "33333333-3333-3333-3333-333333333333"
SOMEONE_ELSE = "44444444-4444-4444-4444-444444444444"


async def _draft(repo: Neo4jRepository, branch: str, title: str, owner: str) -> None:
    await create_knowledge(
        repo, PID, "note", title, "body",
        is_draft=True, draft_owner_id=owner,
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="c1")],
    )
    reachability_cache.clear()


async def _listed(
    repo: Neo4jRepository, *, caller: str, branch: str, only_my_drafts: bool,
) -> set[str]:
    listed = await list_knowledge(
        repo, PID, caller_user_id=caller, apply_branch_scope=True,
        line=visibility.ReaderLine(branch=branch, repo_id=REPO), layers=ListingLayers(only_my_drafts=only_my_drafts),
    )
    return {e["title"] for e in listed["entries"]}


@pytest.mark.integration
@pytest.mark.asyncio
class TestMyDraftsAreFoundWhereverTheyWereWritten:
    """The client's question of 2026-09-25: six drafts were on a feature branch, the page read
    the default one, and nothing offered a way to find them."""

    async def _world(self, repo: Neo4jRepository) -> None:
        await _sweep(repo, [("main", "c1"), ("PROJ-10722", "c1")])
        await _draft(repo, "PROJ-10722", "my draft on a feature branch", ME)
        await _draft(repo, "main", "my draft on main", ME)
        await _draft(repo, "PROJ-10722", "a colleague's draft", SOMEONE_ELSE)
        await _write(repo, "main", "published on main", "c1")

    async def test_all_branches_shows_every_draft_of_mine_and_nothing_else(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._world(graph_repo)

        assert await _listed(graph_repo, caller=ME, branch="*", only_my_drafts=True) == {
            "my draft on a feature branch", "my draft on main",
        }

    async def test_the_default_view_alone_is_what_hid_them(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Control: the same filter on the default branch misses the feature-branch draft — the
        exact shape of the report, and the reason the page asks for every branch."""
        await self._world(graph_repo)

        assert await _listed(graph_repo, caller=ME, branch="", only_my_drafts=True) == {
            "my draft on main",
        }

    async def test_without_the_filter_published_entries_come_too(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Control for the narrowing: the same read without it is the ordinary listing."""
        await self._world(graph_repo)

        titles = await _listed(graph_repo, caller=ME, branch="*", only_my_drafts=False)

        assert "published on main" in titles
        assert "a colleague's draft" not in titles

    async def test_a_caller_with_no_identity_gets_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._world(graph_repo)

        assert await _listed(graph_repo, caller="", branch="*", only_my_drafts=True) == set()
