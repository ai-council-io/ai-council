"""Knowledge anchors against a real Neo4j container (ADR-061, B2.1).

The unit tests prove the module asks for the right thing. What only a real graph
can settle is whether the edge writer's MATCH-both-ends behaviour does what the
module assumes — the assumption that an anchor to an unknown branch writes
nothing is the whole reason :func:`anchor_entry` checks first, and asserting it
against a fake would be asserting the fake.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest, BatchUpsertResponse
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import (
    ANCHOR_ANCHORED,
    ANCHOR_DANGLING,
    ANCHOR_PENDING,
    BranchAnchor,
    anchor_entry,
    anchors_of,
    archived_entries,
    complete_anchors_for_repo,
    complete_pending_anchors,
    discard_task_knowledge,
    migrate_unanchored_to_default,
    reanchor_onto_merge_commit,
    unanchored_entry_fqns,
)
from graph_service.domain.branches import (
    BranchSpec,
    MergeSpec,
    record_merge,
    set_branch_parent,
    sync_branches,
    upsert_branch,
)
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import list_knowledge
from graph_service.domain.knowledge.reads import get_knowledge_for_entities, get_knowledge_for_entity
from graph_service.domain.overlay_prune import prune_overlay
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.domain.anchoring import Anchor
from review_service.domain.authored import author_finding
from review_service.domain.finding import Place
from review_service.domain.persist import FINDING_LABEL, OverlayNode, compose_run
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.reply import RawFinding
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    fingerprint,
    select_units,
)
from review_service.graph_writer import GraphReviewStateWriter

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_B = "33333333-3333-3333-3333-333333333333"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository, clean keyspace at both ends.

    Async fixture on purpose: a sync one would tear down on a different event
    loop than the test ran on, fail silently, and leave the next test to trip
    over this test's nodes.
    """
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


async def _entry(repo: Neo4jRepository, fqn: str, **props: str) -> str:
    await repo.upsert_node(
        "KnowledgeEntry", fqn, {"project_id": PID, "title": "t", **props},
    )
    return fqn


async def _branch(repo: Neo4jRepository, repo_id: str, name: str) -> None:
    await upsert_branch(repo, project_id=PID, repo_id=repo_id, name=name)


class _ToTheHandler:
    """The review writer's graph stub, answered by graph-service's OWN `BatchUpsert`
    handler — so a node lands with exactly the labels and properties production gives it,
    `:Entity` included, which is the label the overlay prune matches on."""

    def __init__(self, repo: Neo4jRepository) -> None:
        self._graph = GraphServiceImpl(repository=repo)

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        return await self._graph.batch_upsert(request)


@pytest.mark.integration
@pytest.mark.asyncio
class TestAnchorsInARealGraph:
    async def test_an_anchor_survives_the_round_trip(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/a")
        await _branch(graph_repo, REPO_A, "feat/x")

        result = await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )

        assert result.complete
        assert await anchors_of(graph_repo, fqn) == [
            {
                "repo_id": REPO_A, "branch": "feat/x", "branch_status": "active",
                "commit_sha": "", "anchor_state": ANCHOR_PENDING, "task_id": "",
            },
        ]

    async def test_anchoring_to_an_unknown_branch_writes_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The assumption the whole guard rests on. If the edge writer created
        the missing end instead of matching it, the check in ``anchor_entry``
        would be pointless and entries would anchor to phantom branches."""
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/b")

        result = await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="never-synced")],
        )

        assert result.complete is False
        assert result.missing_branches == [f"{REPO_A}/never-synced"]
        assert await anchors_of(graph_repo, fqn) == []

    async def test_re_anchoring_updates_rather_than_duplicates(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An entry is re-anchored on its first commit, and again if a squash
        moves that commit. Two edges to one branch would make the entry visible
        from a commit it no longer describes."""
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/c")
        await _branch(graph_repo, REPO_A, "feat/x")
        anchor = BranchAnchor(repo_id=REPO_A, branch="feat/x")

        await anchor_entry(graph_repo, project_id=PID, entry_fqn=fqn, anchors=[anchor])
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="c0ffee")],
        )

        found = await anchors_of(graph_repo, fqn)
        assert len(found) == 1, "one branch, one edge"
        assert found[0]["commit_sha"] == "c0ffee"
        assert found[0]["anchor_state"] == ANCHOR_ANCHORED

    async def test_one_entry_spans_two_repositories(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Multi-repo is the normal shape (ADR-046), and the commit differs per
        repository — which is why the anchor is an edge and not a node field."""
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/d")
        await _branch(graph_repo, REPO_A, "feat/x")
        await _branch(graph_repo, REPO_B, "feat/x")

        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="aaa"),
                BranchAnchor(repo_id=REPO_B, branch="feat/x", commit_sha="bbb"),
            ],
        )

        found = await anchors_of(graph_repo, fqn)
        assert [(a["repo_id"], a["commit_sha"]) for a in found] == sorted(
            [(REPO_A, "aaa"), (REPO_B, "bbb")],
        )


@pytest.mark.integration
@pytest.mark.asyncio
class TestCompletingAnchors:
    async def test_the_first_commit_completes_only_the_waiting_entries(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        waiting = await _entry(graph_repo, f"{PID}::knowledge/note/w")
        already = await _entry(graph_repo, f"{PID}::knowledge/note/e")
        await _branch(graph_repo, REPO_A, "feat/x")
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=waiting,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=already,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="older"),
            ],
        )

        completed = await complete_pending_anchors(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/x",
            commit_sha="newer",
        )

        assert completed == 1
        assert (await anchors_of(graph_repo, waiting))[0]["commit_sha"] == "newer"
        # The already-anchored entry describes the older commit and keeps it.
        assert (await anchors_of(graph_repo, already))[0]["commit_sha"] == "older"

    async def test_it_does_not_reach_into_another_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        other = await _entry(graph_repo, f"{PID}::knowledge/note/o")
        await _branch(graph_repo, REPO_A, "feat/x")
        await _branch(graph_repo, REPO_A, "feat/y")
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=other,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/y")],
        )

        completed = await complete_pending_anchors(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/x",
            commit_sha="nope",
        )

        assert completed == 0
        assert (await anchors_of(graph_repo, other))[0]["commit_sha"] == ""


@pytest.mark.integration
@pytest.mark.asyncio
class TestFindingUnanchored:
    async def test_it_finds_what_the_migration_must_fix(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        loose = await _entry(graph_repo, f"{PID}::knowledge/note/loose")
        bound = await _entry(graph_repo, f"{PID}::knowledge/note/bound")
        await _branch(graph_repo, REPO_A, "main")
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=bound,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="main")],
        )

        assert await unanchored_entry_fqns(graph_repo, PID) == [loose]

    async def test_a_deleted_entry_is_not_the_migration_s_problem(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Soft-deleted entries answer nobody by design. Anchoring them would
        resurrect them into the branch dimension."""
        await _entry(
            graph_repo, f"{PID}::knowledge/note/gone", deleted_at="2026-01-01",
        )
        assert await unanchored_entry_fqns(graph_repo, PID) == []


@pytest.mark.integration
@pytest.mark.asyncio
class TestMigrationInARealGraph:
    async def test_it_binds_legacy_entries_to_every_default_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """ADR-061 §14, against a real graph — including that `is_default` round
        trips as the string node properties actually carry."""
        legacy = await _entry(graph_repo, f"{PID}::knowledge/note/legacy")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="main",
            tip_sha="tipA", is_default=True,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_B, name="stable",
            tip_sha="tipB", is_default=True,
        )
        # A non-default branch must not attract the entry.
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
        )

        result = await migrate_unanchored_to_default(graph_repo, PID)

        assert result.entries_anchored == 1
        assert result.anchors_written == 2
        found = await anchors_of(graph_repo, legacy)
        assert [(a["repo_id"], a["branch"], a["commit_sha"]) for a in found] == [
            (REPO_A, "main", "tipA"),
            (REPO_B, "stable", "tipB"),
        ]
        assert {a["anchor_state"] for a in found} == {ANCHOR_ANCHORED}

    async def test_a_second_run_changes_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _entry(graph_repo, f"{PID}::knowledge/note/once")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="main",
            tip_sha="tipA", is_default=True,
        )

        first = await migrate_unanchored_to_default(graph_repo, PID)
        second = await migrate_unanchored_to_default(graph_repo, PID)

        assert first.entries_anchored == 1
        assert second.entries_anchored == 0
        assert second.skipped_reason == ""

    async def test_a_project_with_no_swept_branches_is_left_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The sweep has not run. Anchoring to nothing and reporting success would
        mark the migration done for a project it never touched."""
        entry = await _entry(graph_repo, f"{PID}::knowledge/note/orphan")

        result = await migrate_unanchored_to_default(graph_repo, PID)

        assert result.skipped_reason
        assert await anchors_of(graph_repo, entry) == []

    async def test_a_deleted_default_branch_is_not_a_target(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A default branch marked deleted is a repository that moved on. Binding
        legacy knowledge to it would archive the lot (ADR-061 §12)."""
        await _entry(graph_repo, f"{PID}::knowledge/note/x")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="master",
            tip_sha="old", status="deleted", is_default=True,
        )

        result = await migrate_unanchored_to_default(graph_repo, PID)

        assert result.skipped_reason
        assert result.entries_anchored == 0


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheWritePath:
    """`create_knowledge` binds what it writes. An entry written but not anchored
    is worse than one not written: the author is told it succeeded."""

    async def test_a_new_entry_lands_on_the_default_branches(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="main",
            tip_sha="tipA", is_default=True,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_B, name="main",
            tip_sha="tipB", is_default=True,
        )

        created = await create_knowledge(
            graph_repo, PID, "note", "Written today", "body",
        )

        assert created["anchor_count"] == 2
        found = await anchors_of(graph_repo, created["fqn"])
        assert [(a["repo_id"], a["branch"]) for a in found] == [
            (REPO_A, "main"), (REPO_B, "main"),
        ]

    async def test_an_explicit_branch_beats_the_default(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The shape the MCP contract will use (B2.4): a caller that knows its
        branch must not have the default substituted underneath it."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="main",
            tip_sha="tipA", is_default=True,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
        )

        created = await create_knowledge(
            graph_repo, PID, "note", "On a branch", "body",
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )

        found = await anchors_of(graph_repo, created["fqn"])
        assert [a["branch"] for a in found] == ["feat/x"]
        assert found[0]["anchor_state"] == ANCHOR_PENDING

    async def test_a_project_without_branches_still_accepts_the_entry(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Refusing the write would lose the content over a graph gap the author
        cannot see or fix. The entry stands, unanchored, and the migration binds
        it on the next sweep."""
        created = await create_knowledge(
            graph_repo, PID, "note", "Before any sweep", "body",
        )

        assert created["anchor_count"] == 0
        assert await unanchored_entry_fqns(graph_repo, PID) == [created["fqn"]]

        # ... and the next sweep picks it up.
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="main",
            tip_sha="tipA", is_default=True,
        )
        result = await migrate_unanchored_to_default(graph_repo, PID)

        assert result.entries_anchored == 1
        assert await unanchored_entry_fqns(graph_repo, PID) == []


@pytest.mark.integration
@pytest.mark.asyncio
class TestDeferredAnchorsCompleteOnObservation:
    """ADR-061 §2. The commit is filled in when Council SEES one on the branch —
    which is a sweep, not a report. An entry stays inside its own task stand
    until then."""

    async def test_a_branch_without_commits_leaves_the_entry_waiting(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A task's branch is registered with no tip: it lives in the VM stand and
        has nothing Council can reach. Anchoring it anyway would publish an entry
        pointing at a commit nobody has."""
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/waiting")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x", tip_sha="",
        )
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )

        completed = await complete_anchors_for_repo(
            graph_repo, project_id=PID, repo_id=REPO_A,
        )

        assert completed == 0
        assert (await anchors_of(graph_repo, fqn))[0]["anchor_state"] == ANCHOR_PENDING

    async def test_the_first_observed_commit_completes_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/pushed")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x", tip_sha="",
        )
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )
        # The work is committed and pushed; the next sweep sees a tip.
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
            tip_sha="c0ffee1",
        )

        completed = await complete_anchors_for_repo(
            graph_repo, project_id=PID, repo_id=REPO_A,
        )

        assert completed == 1
        found = await anchors_of(graph_repo, fqn)
        assert found[0]["anchor_state"] == ANCHOR_ANCHORED
        assert found[0]["commit_sha"] == "c0ffee1"

    async def test_it_never_re_dates_an_entry_already_anchored(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Every later sweep runs this. Touching anchored edges would drag every
        entry a branch ever carried forward to its newest commit."""
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/older")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
            tip_sha="newest",
        )
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="original"),
            ],
        )

        completed = await complete_anchors_for_repo(
            graph_repo, project_id=PID, repo_id=REPO_A,
        )

        assert completed == 0
        assert (await anchors_of(graph_repo, fqn))[0]["commit_sha"] == "original"

    async def test_it_does_not_reach_into_another_repository(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _entry(graph_repo, f"{PID}::knowledge/note/elsewhere")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_B, name="feat/x",
            tip_sha="bbb",
        )
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=fqn,
            anchors=[BranchAnchor(repo_id=REPO_B, branch="feat/x")],
        )

        completed = await complete_anchors_for_repo(
            graph_repo, project_id=PID, repo_id=REPO_A,
        )

        assert completed == 0
        assert (await anchors_of(graph_repo, fqn))[0]["anchor_state"] == ANCHOR_PENDING


@pytest.mark.integration
@pytest.mark.asyncio
class TestVisibilityInARealGraph:
    """The whole point of the phase, end to end: who sees whose knowledge."""

    async def _setup_stack(self, repo: Neo4jRepository) -> dict[str, str]:
        """stable ← feat/x, stable ← feat/y. One entry anchored on each."""
        for name in ("stable", "feat/x", "feat/y"):
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO_A, name=name,
                tip_sha=f"tip-{name}", is_default=(name == "stable"),
            )
        for child in ("feat/x", "feat/y"):
            await set_branch_parent(
                repo, project_id=PID, repo_id=REPO_A, child=child, parent="stable",
            )

        fqns = {}
        for name in ("stable", "feat/x", "feat/y"):
            fqn = await _entry(repo, f"{PID}::knowledge/note/on-{name}")
            await anchor_entry(
                repo, project_id=PID, entry_fqn=fqn,
                anchors=[
                    BranchAnchor(
                        repo_id=REPO_A, branch=name, commit_sha=f"tip-{name}",
                    ),
                ],
            )
            fqns[name] = fqn
        return fqns

    async def test_a_branch_sees_its_ancestor_but_not_its_sibling(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The requirement the whole design exists for: an entry written on
        feat/y must not reach an agent on feat/x, who does not have that code."""
        fqns = await self._setup_stack(graph_repo)

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/x",
        )

        assert fqns["stable"] in visible
        assert fqns["feat/x"] in visible
        assert fqns["feat/y"] not in visible

    async def test_the_parent_does_not_see_its_child_before_a_merge(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqns = await self._setup_stack(graph_repo)

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="stable",
        )

        assert fqns["stable"] in visible
        assert fqns["feat/x"] not in visible

    async def test_after_a_merge_the_target_sees_it_with_no_extra_step(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """ADR-061 §3: no "now copy the knowledge across" step exists or should.
        The edge appearing IS the flow."""
        fqns = await self._setup_stack(graph_repo)
        await record_merge(
            graph_repo, project_id=PID, repo_id=REPO_A,
            source="feat/x", target="stable",
        )
        reachability_cache.clear()

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="stable",
        )

        assert fqns["feat/x"] in visible
        assert fqns["feat/y"] not in visible

    async def test_a_pending_entry_stays_in_its_own_stand(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._setup_stack(graph_repo)
        waiting = await _entry(graph_repo, f"{PID}::knowledge/note/uncommitted")
        await anchor_entry(
            graph_repo, project_id=PID, entry_fqn=waiting,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )
        reachability_cache.clear()

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/x",
        )

        assert waiting not in visible

    async def test_the_other_repository_is_a_different_world(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Same branch name, different repository (ADR-046). Merging them would
        serve one repository's knowledge as the other's."""
        await self._setup_stack(graph_repo)
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_B, name="feat/x",
            tip_sha="other",
        )
        reachability_cache.clear()

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_B, branch="feat/x",
        )

        assert visible == []


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheReadPathNarrows:
    """`list_knowledge` with a branch (ADR-061 §13, B2.5). The two degradations
    mean different things and the tests keep them apart."""

    async def _stack(self, repo: Neo4jRepository) -> dict[str, str]:
        for name in ("stable", "feat/x", "feat/y"):
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO_A, name=name,
                tip_sha=f"tip-{name}", is_default=(name == "stable"),
            )
        for child in ("feat/x", "feat/y"):
            await set_branch_parent(
                repo, project_id=PID, repo_id=REPO_A, child=child, parent="stable",
            )
        titles = {}
        for name in ("stable", "feat/x", "feat/y"):
            created = await create_knowledge(
                repo, PID, "note", f"about {name}", "body",
                anchors=[
                    BranchAnchor(
                        repo_id=REPO_A, branch=name, commit_sha=f"tip-{name}",
                    ),
                ],
            )
            titles[name] = created["fqn"]
        reachability_cache.clear()
        return titles

    async def _titles(self, repo: Neo4jRepository, branch: str = "", repo_id: str = "") -> set[str]:
        listed = await list_knowledge(
            repo, PID, apply_branch_scope=True, line=visibility.ReaderLine(branch=branch, repo_id=repo_id),
        )
        return {e["title"] for e in listed["entries"]}

    async def test_a_reader_on_a_branch_sees_its_line_only(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._stack(graph_repo)

        titles = await self._titles(
            graph_repo, branch="feat/x", repo_id=REPO_A,
        )

        assert titles == {"about stable", "about feat/x"}

    async def test_a_reader_without_a_branch_gets_the_base_layer(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Not "everything": showing every branch to a caller who named none
        would leak feature work to the default-branch view."""
        await self._stack(graph_repo)

        assert await self._titles(graph_repo) == {"about stable"}

    async def test_an_unknown_branch_also_gets_the_base_layer(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A local branch nobody has pushed. The reader cannot be placed, so they
        get the base — leaking other feature branches to them would be worse than
        showing less."""
        await self._stack(graph_repo)

        titles = await self._titles(
            graph_repo, branch="feat/never-pushed", repo_id=REPO_A,
        )

        assert titles == {"about stable"}

    async def test_a_project_with_no_branch_graph_is_not_filtered(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The case that decides whether this is safe to deploy: a project that
        has not run an analysis since the phase shipped has no branches and no
        anchors, and filtering would empty its knowledge base."""
        await create_knowledge(graph_repo, PID, "note", "legacy", "body")

        assert await self._titles(graph_repo) == {"legacy"}
        assert await self._titles(
            graph_repo, branch="anything", repo_id=REPO_A,
        ) == {"legacy"}

    async def test_without_the_flag_nothing_is_filtered(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The phase invariant, pinned. While B2 is open every caller that has not
        been switched over deliberately must answer exactly as it does today —
        a visibility rule applied to some readers and not others lies selectively.
        Passing a branch without asking for scope is a no-op, not a filter."""
        await self._stack(graph_repo)

        listed = await list_knowledge(graph_repo, PID, line=visibility.ReaderLine(branch="feat/x"))
        assert {e["title"] for e in listed["entries"]} == {
            "about stable", "about feat/x", "about feat/y",
        }

    async def test_the_count_matches_the_filtered_page(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Page and total are two queries sharing one WHERE. A filter applied to
        one only would page three entries and claim there are five."""
        await self._stack(graph_repo)

        listed = await list_knowledge(
            graph_repo, PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A),
            apply_branch_scope=True,
        )

        assert listed["total"] == len(listed["entries"]) == 2


@pytest.mark.integration
@pytest.mark.asyncio
class TestContextDeliveryNarrows:
    """The hooks' path (`brief_me_on`, per-file context) must narrow the same way
    the list does. One filtered and one not is the selective lie the phase
    invariant forbids."""

    async def _entity_with_entries(self, repo: Neo4jRepository) -> str:
        entity = f"{PID}::file/api/x.py"
        await repo.upsert_node("Entity", entity, {"project_id": PID})
        for name in ("stable", "feat/y"):
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO_A, name=name,
                tip_sha=f"tip-{name}", is_default=(name == "stable"),
            )
        await upsert_branch(
            repo, project_id=PID, repo_id=REPO_A, name="feat/x", tip_sha="tip-x",
        )
        for child in ("feat/x", "feat/y"):
            await set_branch_parent(
                repo, project_id=PID, repo_id=REPO_A, child=child, parent="stable",
            )
        for name in ("stable", "feat/x", "feat/y"):
            created = await create_knowledge(
                repo, PID, "note", f"about {name}", "body",
                affected_patterns=None,
                anchors=[
                    BranchAnchor(
                        repo_id=REPO_A, branch=name, commit_sha=f"tip-{name}",
                    ),
                ],
            )
            await repo.create_edge(created["fqn"], entity, "DOCUMENTS")
        reachability_cache.clear()
        return entity

    async def test_a_reader_on_a_branch_gets_its_line_only(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        entity = await self._entity_with_entries(graph_repo)

        found = await get_knowledge_for_entity(
            graph_repo, PID, entity,
            line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A), apply_branch_scope=True,
        )

        assert {e["title"] for e in found} == {"about stable", "about feat/x"}

    async def test_the_many_entity_path_narrows_identically(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        entity = await self._entity_with_entries(graph_repo)

        found = await get_knowledge_for_entities(
            graph_repo, PID, [entity],
            line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A), apply_branch_scope=True,
        )

        assert {e["title"] for e in found} == {"about stable", "about feat/x"}

    async def test_without_the_flag_context_delivery_is_unchanged(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        entity = await self._entity_with_entries(graph_repo)

        found = await get_knowledge_for_entity(graph_repo, PID, entity)

        assert {e["title"] for e in found} == {
            "about stable", "about feat/x", "about feat/y",
        }


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheListSaysWhereEntriesLive:
    """The Knowledge screen has to show which branch an entry belongs to. Without
    it a filtered list and an unfiltered one look identical, and the reader has
    no way to tell which they are looking at (ADR-061 B2.6)."""

    async def test_an_entry_reports_its_branches(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        for repo_id in (REPO_A, REPO_B):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=repo_id, name="feat/x",
                tip_sha="t",
            )
        created = await create_knowledge(
            graph_repo, PID, "note", "spans two repos", "body",
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="a"),
                BranchAnchor(repo_id=REPO_B, branch="feat/x", commit_sha="b"),
            ],
        )

        listed = await list_knowledge(graph_repo, PID)
        entry = next(e for e in listed["entries"] if e["fqn"] == created["fqn"])

        # One name, not two: the same branch in two repositories is one place as
        # far as a reader is concerned.
        assert entry["branches"] == ["feat/x"]

    async def test_an_unanchored_entry_reports_none(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await create_knowledge(graph_repo, PID, "note", "loose", "body")

        listed = await list_knowledge(graph_repo, PID)

        assert listed["entries"][0]["branches"] == []


@pytest.mark.integration
@pytest.mark.asyncio
class TestUncommittedBelongsToItsOwnStand:
    """ADR-061 §4. An entry whose work is not committed is real to its author and
    to nobody else — and it leaves with the task if that work never lands."""

    TASK = "task-1111"
    OTHER_TASK = "task-2222"

    async def _pending_entry(self, repo: Neo4jRepository, task: str) -> str:
        await upsert_branch(
            repo, project_id=PID, repo_id=REPO_A, name="feat/x", tip_sha="",
        )
        created = await create_knowledge(
            repo, PID, "note", f"written in {task}", "body",
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", task_id=task),
            ],
        )
        reachability_cache.clear()
        return created["fqn"]

    async def test_the_author_can_read_back_what_it_just_wrote(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Without this an agent is told the write succeeded and then cannot find
        it — lied to about its own work."""
        fqn = await self._pending_entry(graph_repo, self.TASK)

        scope = await visibility.read_scope(
            graph_repo, project_id=PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A, task_id=self.TASK),
        )
        listed = await list_knowledge(
            graph_repo, PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A, task_id=self.TASK),
            apply_branch_scope=True,
        )

        assert scope.task_id == self.TASK
        assert fqn in {e["fqn"] for e in listed["entries"]}

    async def test_another_task_on_the_same_branch_does_not_see_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await self._pending_entry(graph_repo, self.TASK)

        listed = await list_knowledge(
            graph_repo, PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A, task_id=self.OTHER_TASK),
            apply_branch_scope=True,
        )

        assert fqn not in {e["fqn"] for e in listed["entries"]}

    async def test_a_reader_outside_any_stand_does_not_see_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An empty task id must match no anchor — not every anchor."""
        fqn = await self._pending_entry(graph_repo, self.TASK)

        listed = await list_knowledge(
            graph_repo, PID, line=visibility.ReaderLine(branch="feat/x", repo_id=REPO_A),
            apply_branch_scope=True,
        )

        assert fqn not in {e["fqn"] for e in listed["entries"]}

    async def test_deleting_the_task_takes_its_uncommitted_entries(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A task can be abandoned having committed nothing. Its entries describe
        work that exists nowhere, so they leave with it."""
        fqn = await self._pending_entry(graph_repo, self.TASK)

        discarded = await discard_task_knowledge(graph_repo, self.TASK)

        assert discarded == 1
        listed = await list_knowledge(graph_repo, PID)
        assert fqn not in {e["fqn"] for e in listed["entries"]}

    async def test_it_never_takes_work_that_landed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Once the anchor is completed the entry describes code in the
        repository. The task row is bookkeeping; deleting knowledge about merged
        code because the bookkeeping was tidied would lose the point of it."""
        fqn = await self._pending_entry(graph_repo, self.TASK)
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
            tip_sha="landed",
        )
        await complete_anchors_for_repo(
            graph_repo, project_id=PID, repo_id=REPO_A,
        )

        discarded = await discard_task_knowledge(graph_repo, self.TASK)

        assert discarded == 0
        listed = await list_knowledge(graph_repo, PID)
        assert fqn in {e["fqn"] for e in listed["entries"]}

    async def test_discarding_without_a_task_is_refused(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An empty id would match every anchor written before this field
        existed and delete the lot."""
        with pytest.raises(ValueError, match="task id"):
            await discard_task_knowledge(graph_repo, "")


@pytest.mark.integration
@pytest.mark.asyncio
class TestAnchorsSurviveASquash:
    """ADR-061 §8. A squash or rebase replaces the source's commits, so every
    anchor on that branch names a commit that resolves nowhere."""

    async def _merged_stack(
        self, repo: Neo4jRepository, kind: str,
    ) -> tuple[str, Any]:
        for name, tip in (("stable", "s1"), ("feat/x", "x1")):
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO_A, name=name, tip_sha=tip,
                is_default=(name == "stable"),
            )
        created = await create_knowledge(
            repo, PID, "note", "written on feat/x", "body",
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="x1"),
            ],
        )
        stats = await sync_branches(
            repo,
            project_id=PID,
            repo_id=REPO_A,
            branches=[
                BranchSpec(name="stable", tip_sha="s2", is_default=True),
                BranchSpec(name="feat/x", tip_sha="x1", parent="stable"),
            ],
            merges=[
                MergeSpec(
                    source="feat/x", target="stable",
                    merge_commit_sha="squashed99", kind=kind,
                ),
            ],
        )
        reachability_cache.clear()
        return created["fqn"], stats

    async def test_the_entry_gains_the_commit_the_merge_produced(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn, stats = await self._merged_stack(graph_repo, "squash")

        assert stats.reanchored == 1
        found = {a["branch"]: a for a in await anchors_of(graph_repo, fqn)}
        assert found["stable"]["commit_sha"] == "squashed99"
        assert found["stable"]["anchor_state"] == ANCHOR_ANCHORED

    async def test_the_original_anchor_is_marked_dangling_not_deleted(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The branch name outlives both operations and is the last handle left
        if the commit is ever needed again (ADR-061 §8)."""
        fqn, _ = await self._merged_stack(graph_repo, "squash")

        found = {a["branch"]: a for a in await anchors_of(graph_repo, fqn)}
        assert found["feat/x"]["anchor_state"] == ANCHOR_DANGLING

    async def test_a_rebase_is_treated_the_same(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        _fqn, stats = await self._merged_stack(graph_repo, "rebase")
        assert stats.reanchored == 1

    async def test_an_ordinary_merge_needs_no_repair(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """B3.4 in miniature: the source's commits are still there, as ancestors
        of the target. A "flow step" here would be inventing work."""
        fqn, stats = await self._merged_stack(graph_repo, "merge")

        assert stats.reanchored == 0
        found = {a["branch"]: a for a in await anchors_of(graph_repo, fqn)}
        assert list(found) == ["feat/x"]
        assert found["feat/x"]["anchor_state"] == ANCHOR_ANCHORED

    async def test_the_entry_is_still_visible_on_the_target(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The repair is about the commit being resolvable, not about
        visibility — that never depended on it."""
        fqn, _ = await self._merged_stack(graph_repo, "squash")

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="stable",
        )

        assert fqn in visible

    async def test_a_squash_without_a_commit_is_refused(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Trading a stale commit for no commit at all is not a repair."""
        with pytest.raises(ValueError, match="merge commit"):
            await reanchor_onto_merge_commit(
                graph_repo, project_id=PID, repo_id=REPO_A,
                source="feat/x", target="stable", merge_commit_sha="",
            )


@pytest.mark.integration
@pytest.mark.asyncio
class TestAnAbandonedBranchIsArchivedNotLost:
    """ADR-061 §12. A branch deleted without ever being merged takes its entries
    out of circulation — but "we tried it this way and it did not work" is
    knowledge, and archived must be distinguishable from lost."""

    async def _entry_on(
        self, repo: Neo4jRepository, branch: str, *, title: str,
    ) -> str:
        created = await create_knowledge(
            repo, PID, "note", title, "body",
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch=branch, commit_sha="c1"),
            ],
        )
        reachability_cache.clear()
        return created["fqn"]

    async def test_its_entries_leave_circulation(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="stable",
            tip_sha="s1", is_default=True,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/dead",
            tip_sha="d1",
        )
        fqn = await self._entry_on(graph_repo, "feat/dead", title="the attempt")
        # The sweep no longer sees the branch: deleted without a merge.
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO_A,
            branches=[BranchSpec(name="stable", tip_sha="s1", is_default=True)],
        )
        reachability_cache.clear()

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="stable",
        )

        assert fqn not in visible

    async def test_but_they_are_still_there_and_findable(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The claim "archived, not deleted" has to be checkable, or it is just a
        claim about knowledge disappearing."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/dead",
            tip_sha="d1",
        )
        fqn = await self._entry_on(graph_repo, "feat/dead", title="the attempt")
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO_A,
            branches=[BranchSpec(name="stable", tip_sha="s1", is_default=True)],
        )

        archived = await archived_entries(graph_repo, PID)

        assert [a["title"] for a in archived] == ["the attempt"]
        assert archived[0]["fqn"] == fqn
        assert archived[0]["branches"] == ["feat/dead"]

    async def test_an_entry_with_one_surviving_branch_is_not_archived(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """One live anchor is enough to make it ordinary knowledge."""
        for name in ("stable", "feat/dead"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO_A, name=name,
                tip_sha="c1", is_default=(name == "stable"),
            )
        created = await create_knowledge(
            graph_repo, PID, "note", "spans both", "body",
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="stable", commit_sha="c1"),
                BranchAnchor(repo_id=REPO_A, branch="feat/dead", commit_sha="c1"),
            ],
        )
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO_A,
            branches=[BranchSpec(name="stable", tip_sha="s1", is_default=True)],
        )

        archived = await archived_entries(graph_repo, PID)

        assert created["fqn"] not in {a["fqn"] for a in archived}

    async def test_the_ordinary_end_of_a_feature_branch_is_not_archiving(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Merged, then deleted. Both happened, and the merge decides: those
        entries are legitimately part of the target now."""
        for name in ("stable", "feat/x"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO_A, name=name,
                tip_sha="c1", is_default=(name == "stable"),
            )
        fqn = await self._entry_on(graph_repo, "feat/x", title="landed work")
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO_A,
            branches=[BranchSpec(name="stable", tip_sha="s2", is_default=True)],
            merges=[MergeSpec(source="feat/x", target="stable", kind="merge")],
        )
        reachability_cache.clear()

        assert await archived_entries(graph_repo, PID) == []
        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="stable",
        )
        assert fqn in visible


@pytest.mark.integration
@pytest.mark.asyncio
class TestAPlainMergeNeedsNoMachinery:
    """ADR-061 §3 and B3.4. After an ordinary merge the source's commits ARE
    ancestors of the target, so its knowledge appears there by reachability
    alone. This is a consequence of the model, not a step anyone triggers.

    The test exists because the failure it guards against is invisible: someone
    adds a well-meaning "now flow the knowledge across" step, everything keeps
    working, and the model quietly acquires a second, redundant mechanism that
    will one day disagree with the first.
    """

    async def _merge_and_count_writes(
        self, repo: Neo4jRepository,
    ) -> tuple[str, int, Any]:
        for name in ("stable", "feat/x"):
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO_A, name=name, tip_sha="c1",
                is_default=(name == "stable"),
            )
        created = await create_knowledge(
            repo, PID, "note", "written on the branch", "body",
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x", commit_sha="c1"),
            ],
        )
        before = await anchors_of(repo, created["fqn"])

        stats = await sync_branches(
            repo, project_id=PID, repo_id=REPO_A,
            branches=[
                BranchSpec(name="stable", tip_sha="c2", is_default=True),
                BranchSpec(name="feat/x", tip_sha="c1", parent="stable"),
            ],
            merges=[MergeSpec(source="feat/x", target="stable", kind="merge")],
        )
        reachability_cache.clear()
        return created["fqn"], len(before), stats

    async def test_the_target_sees_it_with_no_repair_at_all(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn, _before, stats = await self._merge_and_count_writes(graph_repo)

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="stable",
        )

        assert fqn in visible
        assert stats.reanchored == 0, (
            "a plain merge must not trigger the squash repair — the source's "
            "commits are still there"
        )

    async def test_the_entry_gains_no_new_anchor(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The visibility comes from the branch graph. An extra anchor on the
        target would be a second copy of the same fact, free to drift."""
        fqn, before, _stats = await self._merge_and_count_writes(graph_repo)

        after = await anchors_of(graph_repo, fqn)

        assert len(after) == before == 1
        assert after[0]["branch"] == "feat/x"
        assert after[0]["anchor_state"] == ANCHOR_ANCHORED

    async def test_and_the_source_keeps_seeing_its_own(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn, _b, _s = await self._merge_and_count_writes(graph_repo)

        visible = await visibility.visible_entry_fqns(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/x",
        )

        assert fqn in visible


@pytest.mark.integration
@pytest.mark.asyncio
class TestLayeredReadOrder:
    """ADR-061 §5: base, then each reachable ancestor from the farthest in, then
    the reader's own branch, then its uncommitted working copy. Later wins."""

    async def _stack(self, repo: Neo4jRepository) -> None:
        """stable ← feat/a ← feat/a1."""
        for name, tip in (("stable", "s"), ("feat/a", "a"), ("feat/a1", "a1")):
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO_A, name=name, tip_sha=tip,
                is_default=(name == "stable"),
            )
        await set_branch_parent(
            repo, project_id=PID, repo_id=REPO_A, child="feat/a", parent="stable",
        )
        await set_branch_parent(
            repo, project_id=PID, repo_id=REPO_A, child="feat/a1", parent="feat/a",
        )
        reachability_cache.clear()

    async def test_the_base_comes_first_and_the_own_branch_last(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._stack(graph_repo)

        layers = await visibility.read_layers(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/a1",
        )

        assert layers[0].kind == "base"
        assert layers[0].scope == PID
        assert layers[-1].branch == "feat/a1"
        assert layers[-1].kind == "branch"

    async def test_a_nearer_ancestor_is_applied_after_a_farther_one(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Two ancestors changing the same file is ordinary. Without the order
        the winner would be whichever row the database happened to return, and
        the same read would answer differently on different days."""
        await self._stack(graph_repo)

        layers = await visibility.read_layers(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/a1",
        )

        branches = [layer.branch for layer in layers if layer.branch]
        assert branches == ["stable", "feat/a", "feat/a1"]

    async def test_the_working_copy_is_applied_last_of_all(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._stack(graph_repo)

        layers = await visibility.read_layers(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="feat/a1",
            task_id="t-1",
        )

        assert layers[-1].kind == "working"
        assert "task/t-1" in layers[-1].scope

    async def test_a_reader_with_no_branch_gets_the_base_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Not a degradation — exactly what someone outside any checkout sees."""
        await self._stack(graph_repo)

        layers = await visibility.read_layers(
            graph_repo, project_id=PID, repo_id=REPO_A, branch="",
        )

        assert [layer.kind for layer in layers] == ["base"]


class TestMergingLayers:
    """Layers are ``(scope, rows)`` pairs because overlay FQNs are rebased into
    the overlay's namespace: the same file is ``pid::file/a.py`` in the base and
    ``pid::overlay/...::file/a.py`` in an overlay. Keyed on the raw FQN the two
    are different rows and the overlay overrides nothing — the layering
    degrades into concatenation, which reads as a project with every file
    twice."""

    BASE = "pid"
    OVERLAY = "pid::overlay/branch/r1/feat-x"

    def test_the_overlay_version_replaces_the_base_one(self) -> None:
        merged = visibility.merge_layered([
            (self.BASE, [{"fqn": f"{self.BASE}::file/a.py", "loc": 10}]),
            (self.OVERLAY, [{"fqn": f"{self.OVERLAY}::file/a.py", "loc": 42}]),
        ])

        assert len(merged) == 1, "the same file must not appear twice"
        assert merged[0]["loc"] == 42

    def test_a_file_only_the_overlay_has_survives(self) -> None:
        merged = visibility.merge_layered([
            (self.BASE, [{"fqn": f"{self.BASE}::file/a.py", "loc": 10}]),
            (self.OVERLAY, [{"fqn": f"{self.OVERLAY}::file/new.py", "loc": 3}]),
        ])

        assert len(merged) == 2

    def test_a_stub_never_beats_the_real_node(self) -> None:
        """An overlay keeps stubs so its edges have ends (B4.1.c). Letting one
        win would replace a fully described node with a husk."""
        merged = visibility.merge_layered([
            (self.BASE, [{"fqn": f"{self.BASE}::file/a.py", "loc": 10}]),
            (self.OVERLAY, [
                {"fqn": f"{self.OVERLAY}::file/a.py", "overlay_stub": "true"},
            ]),
        ])

        assert merged[0]["loc"] == 10

    def test_a_real_node_replaces_a_stub_seen_earlier(self) -> None:
        merged = visibility.merge_layered([
            (self.BASE, [
                {"fqn": f"{self.BASE}::file/a.py", "overlay_stub": "true"},
            ]),
            (self.OVERLAY, [{"fqn": f"{self.OVERLAY}::file/a.py", "loc": 7}]),
        ])

        assert merged[0]["loc"] == 7

    def test_rows_without_an_identity_are_dropped(self) -> None:
        assert visibility.merge_layered([(self.BASE, [{"loc": 1}])]) == []


@pytest.mark.integration
@pytest.mark.asyncio
class TestPruningAnOverlay:
    """A file changed on a branch and then reverted must LEAVE the overlay
    (B4.4.c). Without this an overlay only grows, and becomes a record of
    everything the branch ever touched rather than of what it differs by."""

    OVERLAY = f"{PID}::overlay/branch/{REPO_A}/feat-x"

    async def _overlay_file(
        self, repo: Neo4jRepository, path: str, *, stub: bool = False,
    ) -> str:
        fqn = f"{self.OVERLAY}::file/{path}"
        props = {"project_id": self.OVERLAY, "path": path}
        if stub:
            props["overlay_stub"] = "true"
        await repo.upsert_node("File", fqn, props)
        return fqn

    async def _remaining(self, repo: Neo4jRepository) -> set[str]:
        rows = await repo.query(
            "MATCH (n {project_id: $o}) RETURN n.fqn AS fqn", o=self.OVERLAY,
        )
        return {r["fqn"] for r in rows}

    async def test_a_reverted_file_leaves(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        # `api/still.py` has no edges on purpose: a standalone changed file is
        # ordinary, and an orphan sweep that took it would delete exactly what
        # the overlay exists to hold. That is what this caught (2026-08-02).
        kept = await self._overlay_file(graph_repo, "api/still.py")
        await self._overlay_file(graph_repo, "api/reverted.py")

        await prune_overlay(
            graph_repo, overlay_id=self.OVERLAY, keep_paths=["api/still.py"],
        )

        assert await self._remaining(graph_repo) == {kept}

    async def test_a_stub_is_not_pruned_by_path(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A stub's path is the BASE file's, which is of course not in the diff.
        Pruning it there would cut the far end off every cross-boundary edge the
        overlay legitimately holds (B4.1.c)."""
        changed = await self._overlay_file(graph_repo, "api/x.py")
        stub = await self._overlay_file(graph_repo, "lib/util.py", stub=True)
        await graph_repo.create_edge(changed, stub, "IMPORTS")

        await prune_overlay(
            graph_repo, overlay_id=self.OVERLAY, keep_paths=["api/x.py"],
        )

        assert await self._remaining(graph_repo) == {changed, stub}

    async def test_a_stub_left_without_edges_goes(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A stub exists solely so an edge has an end. Edge-less, it is rubbish
        by definition."""
        changed = await self._overlay_file(graph_repo, "api/x.py")
        stub = await self._overlay_file(graph_repo, "lib/util.py", stub=True)
        await graph_repo.create_edge(changed, stub, "IMPORTS")

        # The change is reverted: its node goes, and the stub loses its reason.
        await prune_overlay(
            graph_repo, overlay_id=self.OVERLAY, keep_paths=[],
        )

        assert await self._remaining(graph_repo) == set()
        assert changed not in await self._remaining(graph_repo)

    async def test_a_pathless_node_left_without_edges_goes(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A package node is in the overlay because one of its modules differed.
        Once the modules are gone it describes nothing."""
        module = await self._overlay_file(graph_repo, "api/x.py")
        package = f"{self.OVERLAY}::package/api"
        await graph_repo.upsert_node(
            "PythonPackage", package, {"project_id": self.OVERLAY, "name": "api"},
        )
        await graph_repo.create_edge(package, module, "CONTAINS")

        await prune_overlay(
            graph_repo, overlay_id=self.OVERLAY, keep_paths=[],
        )

        assert await self._remaining(graph_repo) == set()

    async def _review_of(self, repo: Neo4jRepository, path: str) -> dict[str, str]:
        """What review-service stores about one reviewed file of this line, stored ITS way.

        The nodes come from the real producers — `author_finding` for a finding placed in
        ``path``, `compose_run` for the file's verdict and the line's state — and reach the
        graph through the real writer and graph-service's own `BatchUpsert` handler. So each
        carries exactly what production writes: the place ON the finding (`file_path`), the
        `:Entity` label every write adds, the authored stamp.

        The fixture this replaces was hand-built: a pathless finding with its place as a
        separate node on a `DETECTED_IN` edge. The review writer never produced that shape,
        and on it the path pass looked harmless while it deleted every verdict and finding of
        a merged line (ADR-171).

        Returns ``{label: fqn}`` of what was written.
        """
        branch = "feat-x"
        assert branch_overlay_id(PID, REPO_A, branch) == self.OVERLAY
        units = select_units([DiffFile(operation="modified", path=path)])
        ledger = Ledger(units)
        for unit in units:
            ledger.record(unit.key, Outcome.CHECKED)
        prints = {
            unit.key: fingerprint(
                key=unit.key, material=f"blob of {path}", rules=(),
                reviewer=ReviewerIdentity(reviewer_class="claude", prompt_text="review"),
                group_anchor=path.rsplit("/", 1)[0],
                overlay=OverlayWatermark(tip_sha="tip1", base_sha="base1"),
            )
            for unit in units
        }
        authoring = author_finding(
            project_id=PID, repo_id=REPO_A, branch=branch, rule="thin-gateway",
            raw=RawFinding(
                file_path=path, fragment="return db.query(sql)",
                comment="The gateway reaches the database around the repository.",
                category="architecture", severity=Severity.HIGH,
            ),
            anchor=Anchor(place=Place(file_path=path, line=4)),
            speaks_for=(path,),
        )
        assert authoring.finding is not None, authoring.refused_reason
        finding = OverlayNode(
            fqn=authoring.finding.fqn, label=FINDING_LABEL,
            properties=authoring.finding.properties, absent=authoring.finding.absent,
        )
        nodes = (
            *compose_run(
                project_id=PID, repo_id=REPO_A, branch=branch, incarnation="1",
                ledger=ledger, fingerprints=prints, reach=None,
            ),
            finding,
        )
        outcome = await GraphReviewStateWriter(_ToTheHandler(repo)).store(  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO_A, branch=branch, nodes=nodes,
        )
        assert outcome.stored, outcome.reason
        return {node.label: node.fqn for node in nodes}

    async def test_a_merged_line_keeps_its_review_through_the_path_pass(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The discriminating input: a review of a line whose files no longer differ.

        A merged branch's own files match the base's tip, so the overlay's keep set holds
        none of them — while they are exactly the change its review judged (ADR-169). The
        pass took the finding (its place is ON the node) and the file's verdict, and left
        the state reading "covered" over nothing: PROJ-10387, 2026-09-27, `pruned: 25 by path`.

        The control is in the same input: the CODE node of that file is derived from the
        overlay's difference, and it still goes.
        """
        code = await self._overlay_file(graph_repo, "api/gateway.py")
        review = await self._review_of(graph_repo, "api/gateway.py")

        # Merged: nothing differs from the base's tip any more.
        await prune_overlay(graph_repo, overlay_id=self.OVERLAY, keep_paths=[])

        remaining = await self._remaining(graph_repo)
        assert code not in remaining, "the control: a derived node of that file still goes"
        assert {
            label: fqn for label, fqn in review.items() if fqn not in remaining
        } == {}, "the pass took what the review wrote about a file it judged"

    async def test_the_line_s_state_survives_having_no_edges(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The orphan pass takes a node with no path and no edges — and the state of a
        line's review is exactly that: it describes the line, not a file. Edge-lessness
        cannot tell it from a stub, so the authored stamp does."""
        review = await self._review_of(graph_repo, "api/gateway.py")

        await prune_overlay(
            graph_repo, overlay_id=self.OVERLAY, keep_paths=["api/gateway.py"],
        )

        assert review["ReviewState"] in await self._remaining(graph_repo)

    async def test_an_unmarked_pathless_node_is_still_swept(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The positive control. Without it, an exemption that matched EVERY
        node would satisfy the test above and quietly disable the sweep."""
        package = f"{self.OVERLAY}::package/api"
        await graph_repo.upsert_node(
            "PythonPackage", package, {"project_id": self.OVERLAY, "name": "api"},
        )

        await prune_overlay(graph_repo, overlay_id=self.OVERLAY, keep_paths=[])

        assert await self._remaining(graph_repo) == set()

    async def test_the_base_graph_is_untouched(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The prune addresses one overlay. Reaching the base would delete a
        project's real nodes because a branch reverted a file."""
        base = f"{PID}::file/api/x.py"
        await graph_repo.upsert_node(
            "File", base, {"project_id": PID, "path": "api/x.py"},
        )
        await self._overlay_file(graph_repo, "api/x.py")

        await prune_overlay(
            graph_repo, overlay_id=self.OVERLAY, keep_paths=[],
        )

        rows = await graph_repo.query(
            "MATCH (n {project_id: $p}) RETURN n.fqn AS fqn", p=PID,
        )
        assert {r["fqn"] for r in rows} == {base}


@pytest.mark.integration
@pytest.mark.asyncio
class TestOffBaseAnchorsInARealGraph:
    """`off_base_anchors` decides whether the curator may delete an entry as an
    orphan (ADR-061 B5.2), so it is verified against real Cypher — a unit fake
    cannot tell a working query from one that does not parse.
    """

    async def _branches(self, graph_repo: Neo4jRepository) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="stable",
            tip_sha="tip-stable", is_default=True, is_base=True,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO_A, name="feat/x",
            tip_sha="tip-feat",
        )

    async def _entry(
        self, graph_repo: Neo4jRepository, title: str, branches: list[str],
    ) -> str:
        created = await create_knowledge(
            graph_repo, project_id=PID, entry_type="note", title=title,
            content="body", author_ids=["u1"],
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch=b, commit_sha=f"sha-{b}")
                for b in branches
            ],
        )
        return created["fqn"]

    async def _row(self, graph_repo: Neo4jRepository, fqn: str) -> dict[str, object]:
        listed = await list_knowledge(graph_repo, project_id=PID)
        return next(e for e in listed["entries"] if e["fqn"] == fqn)

    async def test_an_entry_on_the_base_branch_reports_none(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._branches(graph_repo)
        fqn = await self._entry(graph_repo, "on-base", ["stable"])

        assert (await self._row(graph_repo, fqn))["off_base_anchors"] == 0

    async def test_an_entry_on_a_feature_branch_reports_one(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The whole point: this entry may describe code that exists only on
        feat/x, so zero DOCUMENTS edges proves nothing about it."""
        await self._branches(graph_repo)
        fqn = await self._entry(graph_repo, "on-feature", ["feat/x"])

        assert (await self._row(graph_repo, fqn))["off_base_anchors"] == 1

    async def test_an_entry_on_both_still_reports_the_off_base_one(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await self._branches(graph_repo)
        fqn = await self._entry(graph_repo, "on-both", ["stable", "feat/x"])

        assert (await self._row(graph_repo, fqn))["off_base_anchors"] == 1

    async def test_an_unanchored_entry_reports_none(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """No anchors must read as zero, not as one — otherwise the orphan
        sweep switches itself off for every project without a branch graph."""
        await self._branches(graph_repo)
        created = await create_knowledge(
            graph_repo, project_id=PID, entry_type="note", title="floating",
            content="body", author_ids=["u1"],
        )

        assert (await self._row(graph_repo, created["fqn"]))["off_base_anchors"] == 0
