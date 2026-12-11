"""Branch reachability against a real Neo4j container (ADR-061, B1.1).

The unit tests can prove the module asks for the right thing. They cannot prove
the traversal *answers* correctly — and the traversal is the part that is easy to
write backwards, because the two edges look symmetrical and are not:

    (Branch)-[:BRANCHED_FROM]->(Branch)   knowledge flows AGAINST the edge
    (Branch)-[:MERGED_INTO]->(Branch)     knowledge flows WITH the edge

Implemented symmetrically, the parent starts seeing its children's entries before
any merge — the system leaks exactly what it was built to contain, while every
shallow test still passes. ``test_a_parent_does_not_see_its_child_before_a_merge``
is the one that fails in that world.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE
from graph_service.domain.branches import (
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
    BranchSpec,
    branch_fqn,
    order_overlay,
    overlay_staleness,
    record_merge,
    set_branch_parent,
    set_overlay_watermark,
    stale_overlays,
    sync_branches,
    upsert_branch,
    visible_branches_by_distance,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
OTHER_PID = "99999999-9999-9999-9999-999999999999"
REPO = "22222222-2222-2222-2222-222222222222"
OTHER_REPO = "33333333-3333-3333-3333-333333333333"


async def visible_branch_fqns(store: object, **where: str) -> list[str]:
    """The visible set, as the traversal's rows name it."""
    return [row["fqn"] for row in await visible_branches_by_distance(store, **where)]  # type: ignore[arg-type]


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository on the shared container, clean keyspace per test.

    Async fixture on purpose: the tests are async, so a sync fixture cleaning up
    via its own ``run_until_complete`` would drive a DIFFERENT event loop than
    the one the test ran on — teardown then dies with "attached to a different
    loop", the keyspace is never cleaned, and the NEXT test fails on leftovers
    from this one. Cheap to hit, confusing to read: the failure surfaces one test
    away from its cause.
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


async def _tree(repo: Neo4jRepository) -> None:
    """stable ← feat/a ← feat/a1, and stable ← feat/b."""
    for name in ("stable", "feat/a", "feat/a1", "feat/b"):
        await upsert_branch(repo, project_id=PID, repo_id=REPO, name=name)
    await set_branch_parent(
        repo, project_id=PID, repo_id=REPO, child="feat/a", parent="stable",
    )
    await set_branch_parent(
        repo, project_id=PID, repo_id=REPO, child="feat/a1", parent="feat/a",
    )
    await set_branch_parent(
        repo, project_id=PID, repo_id=REPO, child="feat/b", parent="stable",
    )


def _names(fqns: list[str]) -> set[str]:
    return {f.split(f"{REPO}/", 1)[1] for f in fqns}


@pytest.mark.asyncio
class TestReachability:
    async def test_a_child_sees_itself_and_its_ancestors(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _tree(graph_repo)
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/a1",
        )
        assert _names(got) == {"feat/a1", "feat/a", "stable"}

    async def test_a_parent_does_not_see_its_child_before_a_merge(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The load-bearing assertion. Traverse BRANCHED_FROM the other way and
        this is what breaks — and nothing else would."""
        await _tree(graph_repo)
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="stable",
        )
        assert _names(got) == {"stable"}

    async def test_siblings_are_invisible_to_each_other(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The failure that started ADR-061: an agent on one branch being handed
        a description of code that only exists on another."""
        await _tree(graph_repo)
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/b",
        )
        assert _names(got) == {"feat/b", "stable"}

    async def test_a_merge_makes_the_source_visible_on_the_target(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """No copying step anywhere — the edge appearing IS the flow (ADR-061 §3)."""
        await _tree(graph_repo)
        await record_merge(
            graph_repo, project_id=PID, repo_id=REPO, source="feat/a", target="stable",
        )
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="stable",
        )
        assert _names(got) == {"stable", "feat/a"}
        assert "feat/b" not in _names(got)

    async def test_merges_compose_through_an_intermediate_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _tree(graph_repo)
        await record_merge(
            graph_repo, project_id=PID, repo_id=REPO, source="feat/a1", target="feat/a",
        )
        await record_merge(
            graph_repo, project_id=PID, repo_id=REPO, source="feat/a", target="stable",
        )
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="stable",
        )
        assert _names(got) == {"stable", "feat/a", "feat/a1"}


@pytest.mark.asyncio
class TestLifecycle:
    async def test_a_branch_abandoned_without_a_merge_is_not_served(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _tree(graph_repo)
        await upsert_branch(
            graph_repo,
            project_id=PID,
            repo_id=REPO,
            name="feat/b",
            status=BRANCH_STATUS_DELETED,
        )
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/b",
        )
        assert "feat/b" not in _names(got)

    async def test_merged_then_deleted_stays_visible_on_its_target(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The ordinary end of a feature branch, not a special case: both things
        happened, and `merged` wins. Recording it as `deleted` would archive
        knowledge that is legitimately part of the target now."""
        await _tree(graph_repo)
        await record_merge(
            graph_repo, project_id=PID, repo_id=REPO, source="feat/a", target="stable",
        )
        await upsert_branch(
            graph_repo,
            project_id=PID,
            repo_id=REPO,
            name="feat/a",
            status=BRANCH_STATUS_MERGED,
        )
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="stable",
        )
        assert _names(got) == {"stable", "feat/a"}


@pytest.mark.asyncio
class TestIsolation:
    async def test_another_project_with_the_same_branch_names_is_invisible(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _tree(graph_repo)
        for name in ("stable", "feat/a"):
            await upsert_branch(
                graph_repo, project_id=OTHER_PID, repo_id=REPO, name=name,
            )
        await set_branch_parent(
            graph_repo,
            project_id=OTHER_PID,
            repo_id=REPO,
            child="feat/a",
            parent="stable",
        )
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/a",
        )
        assert all(f.startswith(PID) for f in got)

    async def test_another_repo_with_the_same_branch_names_is_invisible(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Multi-repo (ADR-046): `main` in repo A and `main` in repo B are
        different branches with different histories."""
        await _tree(graph_repo)
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=OTHER_REPO, name="stable",
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=OTHER_REPO, name="feat/a",
        )
        await set_branch_parent(
            graph_repo,
            project_id=PID,
            repo_id=OTHER_REPO,
            child="feat/a",
            parent="stable",
        )
        got = await visible_branch_fqns(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/a",
        )
        assert all(f"branch/{REPO}/" in f for f in got)


@pytest.mark.asyncio
class TestWritePath:
    async def test_the_label_is_indexed_by_its_first_write(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """ADR-060 §1: the write path creates the index, so no registry has to be
        kept in sync. Writing branches through raw `query` would skip this and
        regress the label into a full scan."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="stable")
        rows = await graph_repo.query("SHOW INDEXES YIELD name RETURN name")
        assert any(r["name"] == "idx_fqn_branch" for r in rows)

    async def test_upsert_is_idempotent_and_updates_in_place(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="stable", tip_sha="aaa",
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="stable", tip_sha="bbb",
        )
        rows = await graph_repo.query(
            "MATCH (b:Branch {fqn: $fqn}) RETURN b.tip_sha AS sha",
            fqn=branch_fqn(PID, REPO, "stable"),
        )
        assert [r["sha"] for r in rows] == ["bbb"]


@pytest.mark.integration
@pytest.mark.asyncio
class TestVanishingWithAMergeIsNotDeletion:
    """The invariant «merged beats deleted» was implemented as "never downgrade a
    merged branch" — and nothing ever SET the status to merged, so no branch was
    ever in a state to protect. Found 2026-08-02 by an entry that should not have
    been archived and was.
    """

    async def test_a_branch_that_vanished_after_merging_is_merged(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        for name in ("stable", "feat/x"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO, name=name, tip_sha="c1",
            )
        await record_merge(
            graph_repo, project_id=PID, repo_id=REPO,
            source="feat/x", target="stable",
        )

        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="stable", tip_sha="c2")],
        )

        rows = await graph_repo.query(
            "MATCH (b:Branch {project_id: $pid, name: 'feat/x'}) "
            "RETURN b.status AS status",
            pid=PID,
        )
        assert rows[0]["status"] == BRANCH_STATUS_MERGED

    async def test_a_branch_that_vanished_with_nothing_merged_is_deleted(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        for name in ("stable", "feat/abandoned"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO, name=name, tip_sha="c1",
            )

        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="stable", tip_sha="c2")],
        )

        rows = await graph_repo.query(
            "MATCH (b:Branch {project_id: $pid, name: 'feat/abandoned'}) "
            "RETURN b.status AS status",
            pid=PID,
        )
        assert rows[0]["status"] == BRANCH_STATUS_DELETED


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheSweepNamesWhatVanished:
    """A count cannot say WHICH branch is gone, and the overlay teardown needs
    the name (ADR-061 §12)."""

    async def test_it_reports_the_vanished_branch_by_name(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        for name in ("stable", "feat/gone"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO, name=name, tip_sha="c1",
            )

        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="stable", tip_sha="c2")],
        )

        assert stats.vanished == ["feat/gone"]
        assert stats.marked_deleted == 1

    async def test_a_sweep_that_lost_nobody_names_nobody(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="stable", tip_sha="c1",
        )

        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="stable", tip_sha="c2")],
        )

        assert stats.vanished == []

    async def test_a_refused_sweep_names_nobody(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An empty report over a populated graph is refused, and refusing must
        not look like "every branch vanished" — that would tear down every
        overlay the project has."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="stable", tip_sha="c1",
        )

        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO, branches=[],
        )

        assert stats.refused
        assert stats.vanished == []


@pytest.mark.integration
@pytest.mark.asyncio
class TestOverlayWatermark:
    """Which commit a branch's overlay was computed from (B4.4). Without it
    "what changed since" has no answer and the only honest fallback is
    recomputing everything — the cost incremental analysis exists to avoid."""

    async def test_a_branch_nobody_analysed_reads_as_stale(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )

        state = await overlay_staleness(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x",
        )

        assert state["stale"] == "true"
        assert state["computed_from"] == ""
        assert state["tip"] == "c1"

    async def test_a_freshly_computed_overlay_is_not_stale(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )
        await set_overlay_watermark(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", sha="c1",
            recipe=OVERLAY_RECIPE,
        )

        state = await overlay_staleness(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x",
        )

        assert state["stale"] == "false"

    async def test_a_push_makes_it_stale_again(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )
        await set_overlay_watermark(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", sha="c1",
            recipe=OVERLAY_RECIPE,
        )
        # The sweep sees a new tip.
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c2",
        )

        state = await overlay_staleness(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x",
        )

        assert state["stale"] == "true"
        # Both facts, not one verdict: recomputing needs to know where from.
        assert state["computed_from"] == "c1"
        assert state["tip"] == "c2"

    async def test_the_watermark_survives_the_sweep_rewriting_the_branch(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """`upsert_branch` writes a fixed property set. If it cleared the
        watermark, every sweep would silently order a full rebuild."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )
        await set_overlay_watermark(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", sha="c1",
            recipe=OVERLAY_RECIPE,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )

        state = await overlay_staleness(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x",
        )

        assert state["computed_from"] == "c1"

    async def test_an_empty_watermark_is_refused(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        with pytest.raises(ValueError, match="needs a commit"):
            await set_overlay_watermark(
                graph_repo, project_id=PID, repo_id=REPO, name="feat/x", sha="",
            )


@pytest.mark.integration
@pytest.mark.asyncio
class TestStaleOverlays:
    """The input a recompute trigger needs (B4.4.d), against a real Neo4j.

    Since AF-66 the answer has two axes: an overlay is a difference between the branch's commit
    and its BASE's, so it goes stale when either moves. The unit tests drive the rule; these
    drive the Cypher, which is where the join to the repository's base branch lives and where a
    wrong `is_base` filter would show up as "everything is fresh".
    """

    async def test_a_branch_that_moved_is_listed_with_where_to_start(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """`computed_from` rather than a bare "stale" flag: an overlay that
        lagged needs only the diff since its watermark."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )
        await set_overlay_watermark(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", sha="c1",
            recipe=OVERLAY_RECIPE,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c2",
        )

        report = await stale_overlays(graph_repo, PID)

        assert [
            (e["repo_id"], e["name"], e["computed_from"], e["tip"], e["reason"])
            for e in report.entries
        ] == [(REPO, "feat/x", "c1", "c2", "branch_moved")]

    async def test_a_never_analysed_branch_says_so(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An empty `computed_from` means a full pass, not a diff. Collapsing
        the two into one verdict would force the expensive answer on every
        branch that merely moved. A line somebody works on: cut at ``cut`` and
        committed to since — one still at its first recorded tip is nobody's
        work yet (KR-19)."""
        for tip in ("cut", "c1"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO, name="feat/new", tip_sha=tip,
            )

        report = await stale_overlays(graph_repo, PID)

        assert report.entries[0]["computed_from"] == ""
        assert report.entries[0]["reason"] == "never_computed"

    async def test_a_line_still_at_the_tip_it_was_born_at_is_dormant_until_somebody_asks(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """KR-19 through the real writer and the real reading: a release line is cut with one machine
        commit and never moves, so its overlay is not built — counted ``dormant``, not dropped — until a
        reader's order asks for it."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="release-1", tip_sha="r1",
        )
        idle = await stale_overlays(graph_repo, PID, active_days=30)

        await order_overlay(graph_repo, project_id=PID, repo_id=REPO, name="release-1")
        asked = await stale_overlays(graph_repo, PID, active_days=30)

        assert ((idle.entries, idle.dormant), [e["name"] for e in asked.entries]) == (([], 1), ["release-1"])

    async def test_an_up_to_date_branch_is_not_listed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="c1",
        )
        await set_overlay_watermark(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", sha="c1",
            recipe=OVERLAY_RECIPE,
        )

        assert (await stale_overlays(graph_repo, PID)).entries == []

    async def test_a_branch_with_no_commits_is_not_listed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A task's branch is registered before its first commit — there is
        nothing to analyse, and listing it would order a pass over nothing."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/fresh", tip_sha="",
        )

        assert (await stale_overlays(graph_repo, PID)).entries == []

    async def test_a_moved_base_makes_a_motionless_branch_stale(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The case that was invisible before AF-66, driven through the real query.

        The branch does not move at all after its overlay was built. Its base does. Its overlay
        therefore states a difference from a commit that is no longer the base — and the answer used
        to call it fresh. The branch is one somebody works on: it moved off the tip it was born at
        before its overlay was built (KR-19).
        """
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="main",
            tip_sha="base1", is_base=True,
        )
        for tip in ("cut", "c1"):
            await upsert_branch(
                graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha=tip,
            )
        await set_overlay_watermark(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x",
            sha="c1", base_sha="base1", base_branch="main", recipe=OVERLAY_RECIPE,
        )

        # Control first: both ends where the overlay left them.
        assert (await stale_overlays(graph_repo, PID)).entries == []

        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="main",
            tip_sha="base2", is_base=True,
        )

        report = await stale_overlays(graph_repo, PID)

        assert [(e["name"], e["reason"], e["base_computed_from"], e["base_tip"])
                for e in report.entries] == [("feat/x", "base_moved", "base1", "base2")]

    async def test_the_base_branch_itself_is_never_listed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """It IS the base graph. Listed, it puts a permanent no-op in every sweep's work list —
        which is what it used to do, on every project, forever."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="main",
            tip_sha="base1", is_base=True,
        )

        assert (await stale_overlays(graph_repo, PID)).entries == []

    async def test_a_deleted_branch_is_not_listed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Its overlay is torn down, not refreshed (ADR-061 §12)."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/gone",
            tip_sha="c1", status=BRANCH_STATUS_DELETED,
        )

        assert (await stale_overlays(graph_repo, PID)).entries == []
