"""A merge request opened from a fork is a line of the graph, built only when somebody asks (ADR-181).

The clone keeps such a merge request's head under ``refs/council/merge-requests/`` and the sweep
writes it as a branch named after the forge's own ref (``pull/53258``, ``merge-requests/9``). Three
things set it apart from an ordinary branch, and each is held here:

* **it carries its number** (``merge_request``), written, compared and listed like every other
  property, so a reader can say "PR !53258" rather than guess it from the name;
* **its absence is judged by the merge-request mirror**, not the branch mirror: a clone that has
  not listed the forge's merge requests yet cannot say one was closed, and reading that silence as
  a deletion would archive every fork line's knowledge (the ADR-167 failure, one namespace over);
* **no pass builds its overlay unasked.** keycloak alone has ~510 open pull requests from forks,
  and the automatic refresh orders five overlays an hour — the fork lines would crowd out every
  branch somebody works on. A line nobody asked about is counted ``dormant``; an order (Review,
  the merge-request sweep) puts it in the queue like any branch.

What a fake cannot show — that Neo4j stores the property as written — belongs to the integration
suite; what is pinned here is what the domain ASKS for and decides.
"""
from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import BranchSpec as ProtoBranchSpec
from ai_council_proto.ai_council.graph.v1 import SyncBranchesRequest
from graph_service.domain import branches
from graph_service.domain.branches import BranchSpec, branch_row, sync_branches

from tests.unit.test_graph_service.test_branches import BASE_ROW, _branch, _OverlayStore
from tests.unit.test_graph_service.test_the_branch_sweep_writes_once_and_atomically import (
    PID,
    REPO,
    _existing,
    _rows_of,
    _TxStore,
)
from tests.unit.test_graph_service.test_the_sweep_seam_carries_what_the_clone_cannot_vouch_for import (
    _over_the_wire,
    _servicer,
)

_UNVOUCHED = "the merge-request mirror has not listed this clone's merge requests yet"


class TestTheLineCarriesItsNumber:
    def test_a_merge_request_line_writes_its_number(self) -> None:
        row = branch_row(project_id=PID, repo_id=REPO, name="pull/53258", merge_request=53258)

        assert row["props"]["merge_request"] == "53258"

    def test_an_ordinary_branch_writes_none(self) -> None:
        """Empty rather than "0": every branch written before this field has no such property,
        and an empty value compares equal to its absence — so the release that adds the field
        does not rewrite every branch of every repository once."""
        row = branch_row(project_id=PID, repo_id=REPO, name="feat/x")

        assert row["props"]["merge_request"] == ""

    def test_every_property_a_row_writes_is_one_the_sweep_compares(self) -> None:
        """Derived from the producer: a property written and never compared is rewritten on
        every pass, or — once the projection forgets it — never rewritten at all."""
        row = branch_row(
            project_id=PID, repo_id=REPO, name="pull/7", tip_sha="a",
            tip_committed_at="2026-09-28T10:00:00Z", parent_inferred=True, is_default=True,
            is_base=True, merge_request=7,
        )
        written = set(row["props"]) - {"project_id", "repo_id", "name"}

        assert written
        assert written <= set(branches.COMPARED_BRANCH_FIELDS), (
            f"branch_row writes {sorted(written - set(branches.COMPARED_BRANCH_FIELDS))} "
            f"that the sweep never compares"
        )

    @pytest.mark.asyncio
    async def test_a_line_that_did_not_move_is_not_rewritten(self) -> None:
        store = _TxStore(existing=[
            _existing("main", tip_sha="a"),
            _existing("pull/7", tip_sha="c", merge_request="7"),
        ])

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="pull/7", tip_sha="c", merge_request=7),
            ],
        )

        assert stats.branches_upserted == 0
        assert stats.branches_unchanged == 2

    @pytest.mark.asyncio
    async def test_a_line_the_graph_does_not_number_yet_is_written(self) -> None:
        """The control for the one above: the number is part of the comparison."""
        store = _TxStore(existing=[
            _existing("main", tip_sha="a"), _existing("pull/7", tip_sha="c"),
        ])

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="pull/7", tip_sha="c", merge_request=7),
            ],
        )

        assert [row["props"]["name"] for row in _rows_of(store, "branches:upsert")] == ["pull/7"]
        assert stats.branches_upserted == 1


@pytest.mark.asyncio
class TestOnlyTheMergeRequestMirrorCallsALineClosed:
    async def test_an_unvouched_line_waits_and_a_vanished_branch_does_not(self) -> None:
        store = _TxStore(existing=[
            _existing("main"), _existing("pull/7", merge_request="7"), _existing("feat/gone"),
        ])
        store.marked = 1

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
            merge_request_lines_unvouched=_UNVOUCHED,
        )

        assert stats.vanished == ["feat/gone"]
        assert stats.deletions_deferred == 1

    async def test_a_vouched_pass_marks_a_closed_merge_request(self) -> None:
        """The control: the same graph, with the mirror's word, loses the line."""
        store = _TxStore(existing=[_existing("main"), _existing("pull/7", merge_request="7")])
        store.marked = 1

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
        )

        assert stats.vanished == ["pull/7"]
        assert stats.deletions_deferred == 0

    async def test_a_branch_merely_named_like_a_line_is_judged_as_a_branch(self) -> None:
        """A repository may hold a real branch called ``pull/9``; the graph's number, not the
        name, says what a line is."""
        store = _TxStore(existing=[_existing("main"), _existing("pull/9")])
        store.marked = 1

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
            merge_request_lines_unvouched=_UNVOUCHED,
        )

        assert stats.vanished == ["pull/9"]


class _MergesAnswered:
    """A transaction whose merge statement answers as Neo4j does: ``written`` edges, not rows."""

    def __init__(self, tx: Any, *, written: int) -> None:  # noqa: ANN401
        self._tx = tx
        self._written = written

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        answer = await self._tx.query(cypher, **params)
        return [{"written": self._written}] if "branches:record-merges" in cypher else answer


class _OneOfTwoMergesPlaced(_TxStore):
    @contextlib.asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[Any]:
        async with super().write_transaction(*labels) as tx:
            yield _MergesAnswered(tx, written=1)


@pytest.mark.asyncio
class TestAMergeTheGraphCannotPlaceIsNotCounted:
    async def test_the_count_is_what_the_statement_wrote(self) -> None:
        """The forge reports a merged pull request from a fork whose line the graph never held:
        the MATCH finds no source, nothing is written, and the pass must not say otherwise."""
        store = _OneOfTwoMergesPlaced(existing=[_existing("main")])

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
            merges=[
                branches.MergeSpec(source="pull/9", target="main"),
                branches.MergeSpec(source="feat/x", target="main"),
            ],
        )

        assert len(_rows_of(store, "branches:record-merges")) == 2
        assert stats.edges_written == 1


class TestNoPassBuildsALineUnasked:
    async def _report(self, rows: list[dict[str, str]]) -> branches.StaleOverlayReport:
        return await branches.stale_overlays(
            _OverlayStore(rows),  # type: ignore[arg-type]
            PID, now="2026-09-28T12:00:00Z", active_days=30,
        )

    @pytest.mark.asyncio
    async def test_a_fresh_line_nobody_asked_about_is_dormant(self) -> None:
        # Committed an hour ago: inside any activity window, so recency alone would take it.
        line = _branch(
            "pull/53258", tip_sha="head2", overlay_sha="", merge_request="53258",
            tip_committed_at="2026-09-28T11:00:00Z",
        )

        report = await self._report([BASE_ROW, line])

        assert (report.entries, report.dormant) == ([], 1)

    @pytest.mark.asyncio
    async def test_a_line_somebody_asked_about_is_work(self) -> None:
        line = _branch(
            "pull/53258", tip_sha="head2", overlay_sha="", merge_request="53258",
            tip_committed_at="2026-09-28T11:00:00Z", overlay_demanded_at="2026-09-28T11:30:00Z",
        )

        report = await self._report([BASE_ROW, line])

        assert [entry["name"] for entry in report.entries] == ["pull/53258"]
        assert report.dormant == 0

    @pytest.mark.asyncio
    async def test_an_ordinary_branch_as_fresh_is_work(self) -> None:
        """The control: without it the rule above cannot be told from "nothing is ever work"."""
        branch = _branch(
            "feat/x", tip_sha="head2", overlay_sha="", tip_committed_at="2026-09-28T11:00:00Z",
        )

        report = await self._report([BASE_ROW, branch])

        assert [entry["name"] for entry in report.entries] == ["feat/x"]


@pytest.mark.asyncio
class TestTheListingNamesTheMergeRequest:
    async def test_a_line_is_listed_with_its_number_and_a_branch_with_none(self) -> None:
        store = AsyncMock()
        store.query = AsyncMock(return_value=[
            {"repo_id": REPO, "name": "pull/53258", "merge_request": "53258"},
            {"repo_id": REPO, "name": "feat/x", "merge_request": ""},
        ])

        listed = await branches.list_project_branches(store, PID)

        assert [(row["name"], row["merge_request"]) for row in listed] == [
            ("pull/53258", 53258), ("feat/x", 0),
        ]

    async def test_the_listing_asks_the_graph_for_the_number(self) -> None:
        """What a fake cannot produce: the projection the listing is read through."""
        assert " AS merge_request" in branches.LIST_BRANCHES


@pytest.mark.asyncio
class TestTheSweepRequestCarriesTheLine:
    async def test_every_field_of_a_branch_and_the_mirrors_word_reach_the_domain(self) -> None:
        """Derived from the domain dataclass: a field it gains and the servicer does not copy
        arrives as its default, which for ``merge_request`` is "an ordinary branch"."""
        produced = BranchSpec(
            name="pull/53258", tip_sha="c0ffee", tip_committed_at="2026-09-28T10:00:00Z",
            status=branches.BRANCH_STATUS_ACTIVE, parent="main", parent_inferred=False,
            is_default=False, is_base=False, merge_request=53258,
        )
        domain = AsyncMock(return_value=branches.SyncStats())
        request = _over_the_wire(SyncBranchesRequest(
            project_id=PID, repo_id=REPO,
            branches=[ProtoBranchSpec(**dataclasses.asdict(produced))],
            merge_request_lines_unvouched=_UNVOUCHED,
        ))

        with patch("graph_service.branch_sync_rpcs.branches.sync_branches", domain), patch(
            "graph_service.branch_sync_rpcs.anchors.migrate_unanchored_to_default",
            AsyncMock(return_value=type("R", (), {"entries_anchored": 0, "left_unanchored": []})()),
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.complete_anchors_for_repo", AsyncMock(return_value=0),
        ), patch(
            "graph_service.servicer.GraphServiceImpl._stale_overlays_after_sweep",
            AsyncMock(return_value=type(
                "S", (), {"overlays": [], "deferred": 0, "dormant": 0, "inactive": 0},
            )()),
        ):
            await _servicer().sync_branches(request)

        assert domain.await_args is not None
        kwargs = domain.await_args.kwargs
        assert kwargs["branches"] == [produced]
        assert kwargs["merge_request_lines_unvouched"] == _UNVOUCHED
