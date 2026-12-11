"""KR-20: a reader on a line is recorded — `:Branch.reader_seen_at`, written by the read path alone
(`branches.mark_reader_seen`), against a real Neo4j.

`branches.worked_on` reads it: a line somebody reads on is worked on for the activity window, whatever
its tip. The stamp is an observation, not the order for an overlay (``overlay_demanded_at``): the build
of an overlay clears the order and must leave the stamp, and the branch sweep — which writes every line
it lists — must leave it too. Only a new incarnation drops it: a reader of the old line is not one of the
line that reuses its name (ADR-061 §12). The rules live inside the statements, so only a real store can
tell them from their opposites.

WHAT TURNS THIS RED: the sweep or the build clearing the stamp; a rebirth keeping it; the stamp written on
the base line, on a line no pass builds, or onto a node the writer created for a line the graph did not
hold; the order judged apart from the stamp (a merge request's line not ordered aside).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import (
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
    MARK_READER_SEEN,
    BranchSpec,
    branch_fqn,
    mark_reader_seen,
    overlay_demand_fqn,
    set_overlay_watermark,
    sync_branches,
    upsert_branch,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-04")]

PID = "20202020-2020-2020-2020-202020202020"
REPO = "30303030-3030-3030-3030-303030303030"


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


async def _read_on(repo: Neo4jRepository, name: str, *, overlay_lags: bool = False) -> bool:
    visit = await mark_reader_seen(repo, project_id=PID, repo_id=REPO, name=name, overlay_lags=overlay_lags)
    return visit.seen


async def _feat(repo: Neo4jRepository) -> None:
    """``feat`` as the sweep writes it, with the base beside it."""
    stats = await sync_branches(repo, project_id=PID, repo_id=REPO, branches=[
        BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True),
        BranchSpec(name="feat", tip_sha="f1", tip_committed_at="2026-10-27T10:00:00Z"),
    ])
    assert not stats.refused, stats.refused


class TestTheReadPathStampsTheLinesTheRuleReads:
    async def test_a_live_line_is_stamped_whether_or_not_its_overlay_lags(self, graph_repo: Neo4jRepository) -> None:
        await _feat(graph_repo)

        assert await _read_on(graph_repo, "feat") is True
        node = await _branch(graph_repo, "feat")
        assert (bool(node.get("reader_seen_at")), node.get("overlay_demanded_at")) == (True, None), (
            "a fresh overlay is not ordered, and the reader is recorded all the same"
        )

    async def test_a_lagging_overlay_is_ordered_beside_the_stamp(self, graph_repo: Neo4jRepository) -> None:
        await _feat(graph_repo)

        await _read_on(graph_repo, "feat", overlay_lags=True)

        node = await _branch(graph_repo, "feat")
        assert (bool(node.get("reader_seen_at")), bool(node.get("overlay_demanded_at"))) == (True, True)

    async def test_the_base_line_is_not_stamped(self, graph_repo: Neo4jRepository) -> None:
        """The base is worked on always: a stamp there is a write no rule reads."""
        await _feat(graph_repo)

        assert await _read_on(graph_repo, "main") is False
        assert "reader_seen_at" not in await _branch(graph_repo, "main")

    async def test_a_line_no_pass_builds_is_not_stamped(self, graph_repo: Neo4jRepository) -> None:
        await _feat(graph_repo)
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="feat", status=BRANCH_STATUS_MERGED)

        assert await _read_on(graph_repo, "feat", overlay_lags=True) is False
        node = await _branch(graph_repo, "feat")
        assert ("reader_seen_at" in node, node.get("overlay_demanded_at")) == (False, None)

    async def test_a_line_the_graph_does_not_hold_gets_no_node(self, graph_repo: Neo4jRepository) -> None:
        """A `MATCH`, never a `MERGE`: a node made for a stamp would be a line no sweep ever listed."""
        await _feat(graph_repo)

        assert await _read_on(graph_repo, "feat/pushed-a-minute-ago", overlay_lags=True) is False
        rows = await graph_repo.query("MATCH (b:Branch {project_id: $pid}) RETURN count(b) AS n", pid=PID)
        assert rows[0]["n"] == 2  # noqa: PLR2004 — main and feat, nothing for the unknown line

    async def test_the_stamp_written_after_the_line_left_the_graph_makes_no_node(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The race between the read of the line and the write of the stamp: the line deleted in between. The
        statement itself must find nothing — a node it made would be a line no sweep ever listed."""
        await _feat(graph_repo)

        rows = await graph_repo.query(
            MARK_READER_SEEN, project_id=PID, repo_id=REPO, name="feat/gone", at="2026-10-27T12:00:00Z",
        )

        count = await graph_repo.query("MATCH (b:Branch {project_id: $pid}) RETURN count(b) AS n", pid=PID)
        assert (rows, count[0]["n"]) == ([], 2)

    async def test_a_merge_request_s_line_not_in_the_graph_is_ordered_aside(self, graph_repo: Neo4jRepository) -> None:
        """The order is judged exactly as `order_overlay` judges it (ADR-181): the merge request opened since
        the last pass gets its order kept for the pass that brings it in — and no stamp, there is no line."""
        await _feat(graph_repo)

        visit = await mark_reader_seen(graph_repo, project_id=PID, repo_id=REPO, name="pull/7", overlay_lags=True)

        rows = await graph_repo.query(
            "MATCH (d:OverlayDemand {fqn: $fqn}) RETURN d.name AS name", fqn=overlay_demand_fqn(PID, REPO, "pull/7"),
        )
        assert (visit.seen, visit.order is not None and visit.order.placed, [r["name"] for r in rows]) == (
            False, True, ["pull/7"],
        )


class TestTheStampOutlivesEveryWriterButARebirth:
    async def test_the_branch_sweep_leaves_the_stamp(self, graph_repo: Neo4jRepository) -> None:
        """The sweep writes every line it lists — a moved tip, or a line written for its missing first tip
        — through one statement, and that statement never touches the reader's field."""
        await _feat(graph_repo)
        await _read_on(graph_repo, "feat")
        stamped = (await _branch(graph_repo, "feat"))["reader_seen_at"]

        stats = await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=[
            BranchSpec(name="main", tip_sha="m1", is_default=True, is_base=True),
            BranchSpec(name="feat", tip_sha="f2", tip_committed_at="2026-10-27T11:00:00Z"),
        ])

        assert stats.branches_upserted >= 1, "the control: the sweep did write the line"
        assert (await _branch(graph_repo, "feat"))["reader_seen_at"] == stamped

    async def test_the_build_of_the_overlay_clears_the_order_and_leaves_the_stamp(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The build carries the order out; it does not send the reader away."""
        await _feat(graph_repo)
        await _read_on(graph_repo, "feat", overlay_lags=True)
        stamped = (await _branch(graph_repo, "feat"))["reader_seen_at"]

        await set_overlay_watermark(graph_repo, project_id=PID, repo_id=REPO, name="feat", sha="f1", recipe="3")

        node = await _branch(graph_repo, "feat")
        assert (node.get("overlay_demanded_at"), node.get("reader_seen_at")) == (None, stamped)

    async def test_a_line_back_from_deleted_drops_the_old_line_s_reader(self, graph_repo: Neo4jRepository) -> None:
        """The name was recycled (ADR-061 §12): who read on the previous line says nothing about this one."""
        await _feat(graph_repo)
        await _read_on(graph_repo, "feat")
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="feat", status=BRANCH_STATUS_DELETED)
        assert "reader_seen_at" in await _branch(graph_repo, "feat"), "the control: deletion alone keeps it"

        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="feat", tip_sha="f9")

        node = await _branch(graph_repo, "feat")
        assert (node["incarnation"], "reader_seen_at" in node) == ("2", False)
