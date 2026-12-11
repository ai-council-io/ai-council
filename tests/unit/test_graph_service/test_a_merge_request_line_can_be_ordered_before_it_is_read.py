"""A merge request opened after the last branch pass can be ordered before the graph has it.

Measured 2026-09-28 on keycloak: pull request #53273 was opened at 21:05:02 UTC, one minute after
the hourly branch pass had listed the forge's merge requests. Review answered LINE_UNKNOWN, the
page's "Re-read branches and review" ran a pass that brought the line in — and, because a
merge-request line's overlay is built only on demand (ADR-181), the review asked again got
LINE_NOT_ANALYSED and needed a SECOND pass. Three presses and two passes of minutes each for the
commonest thing a person does with a fresh pull request.

The order could not be placed earlier because an order is a mark on the line's node, and the node
did not exist. So an order for a MERGE-REQUEST line the graph does not have yet is kept aside —
an `:OverlayDemand` — and the branch pass that writes the line moves it onto the line, in the same
transaction and before that pass plans its overlays. The pass that brings the line in then builds
it first.

What stays refused: an ordinary branch name the graph does not know. A typo is the commonest
reason for that, and a demand nobody's pass will ever meet is a mark with no reader.

What a fake cannot show — that Neo4j executes the move and the expiry as written — is pinned in
`tests/integration/test_a_merge_request_line_ordered_before_it_is_read_is_built_by_its_first_pass_neo4j.py`.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DemandBranchOverlayRequest,
    DemandBranchOverlayResponse,
    OverlayOrderRefused,
)
from graph_service.domain import branches
from graph_service.domain.branches import (
    APPLY_OVERLAY_DEMANDS,
    MARK_OVERLAY_DEMANDED,
    OVERLAY_DEMAND_LABEL,
    OVERLAY_DEMAND_TTL,
    PLACE_OVERLAY_DEMAND,
    READ_OVERLAY_ORDER_SUBJECT,
    BranchSpec,
    overlay_demand_fqn,
    sync_branches,
)
from graph_service.servicer import GraphServiceImpl

from tests.unit.test_graph_service.test_the_branch_sweep_writes_once_and_atomically import (
    PID,
    REPO,
    _sentinels,
    _TxStore,
)


class _Store:
    """The graph has no branch by the name asked; the order's statements are recorded."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.opened_labels: list[tuple[str, ...]] = []

    @asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_Store]:
        self.opened_labels.append(labels)
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, params))
        if cypher == READ_OVERLAY_ORDER_SUBJECT:
            return []
        if cypher == PLACE_OVERLAY_DEMAND:
            return [{"name": params.get("name")}]
        if cypher == MARK_OVERLAY_DEMANDED:
            raise AssertionError("a line the graph does not have has no node to mark")
        raise AssertionError(f"an order ran a query it has no business running: {cypher[:60]}")

    def placed(self) -> list[dict[str, Any]]:
        return [params for cypher, params in self.queries if cypher == PLACE_OVERLAY_DEMAND]


async def _order(store: _Store, branch: str) -> DemandBranchOverlayResponse:
    return await GraphServiceImpl(repository=store).demand_branch_overlay(  # type: ignore[arg-type]
        DemandBranchOverlayRequest(project_id=PID, repo_id=REPO, branch=branch),
    )


class TestAnOrderForALineNotReadYet:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("line", ["pull/53273", "merge-requests/9"])
    async def test_a_merge_request_line_is_ordered_aside_and_says_it_was_ordered(
        self, line: str,
    ) -> None:
        store = _Store()

        response = await _order(store, line)

        assert response.demanded is True, response
        assert response.refused == OverlayOrderRefused.UNSPECIFIED
        [placed] = store.placed()
        assert store.opened_labels == [(OVERLAY_DEMAND_LABEL,)], (
            "the order's label names its transaction: that is what indexes it on a store with no order yet"
        )
        assert placed["fqn"] == overlay_demand_fqn(PID, REPO, line)
        assert (placed["project_id"], placed["repo_id"], placed["name"]) == (PID, REPO, line)
        assert placed["at"], "a demand with no time can neither be applied first nor expire"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["feat/x", "pull/x", "pull/0", "merge-requests"])
    async def test_a_name_that_is_no_merge_request_line_is_refused_as_before(self, name: str) -> None:
        """The control: without it, "ordered" above could be a servicer that orders anything."""
        store = _Store()

        response = await _order(store, name)

        assert response.demanded is False
        assert response.refused == OverlayOrderRefused.NOT_IN_GRAPH
        assert store.placed() == []

    def test_the_demand_is_an_entity_of_the_project_so_deleting_the_project_takes_it(self) -> None:
        """ADR-180 deletes a project by `Entity(project_id)`: a demand without the label or
        without the property would outlive the project it names."""
        assert "SET d:Entity" in PLACE_OVERLAY_DEMAND
        assert "d.project_id = $project_id" in PLACE_OVERLAY_DEMAND
        assert overlay_demand_fqn(PID, REPO, "pull/7").startswith(f"{PID}::")


class TestThePassThatWritesTheLineCarriesTheOrder:
    @pytest.mark.asyncio
    async def test_the_orders_are_applied_inside_the_write_after_the_branches(self) -> None:
        store = _TxStore()

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="m", is_default=True, is_base=True),
                BranchSpec(name="pull/53273", tip_sha="f", parent="main", merge_request=53273),
            ],
        )

        sentinels = _sentinels(store)
        assert "branches:apply-overlay-demands" in sentinels, sentinels
        assert sentinels.index("branches:apply-overlay-demands") > sentinels.index("branches:upsert")
        assert not [c for c, _ in store.outside if "apply-overlay-demands" in c], (
            "the orders must move in the same transaction as the lines they land on"
        )

    @pytest.mark.asyncio
    async def test_an_order_older_than_its_lifetime_is_dropped_by_the_same_statement(self) -> None:
        store = _TxStore()
        before = datetime.now(UTC)

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="m", is_default=True, is_base=True)],
        )

        [params] = [p for c, p in store.statements if "apply-overlay-demands" in c]
        assert (params["project_id"], params["repo_id"]) == (PID, REPO)
        cutoff = datetime.fromisoformat(params["expired_before"])
        assert before - OVERLAY_DEMAND_TTL - timedelta(seconds=5) <= cutoff <= datetime.now(UTC) - OVERLAY_DEMAND_TTL

    def test_the_move_keeps_the_later_demand_and_removes_the_order(self) -> None:
        """What the statement asks for. Whether Neo4j does it is the integration file's."""
        assert "overlay_demanded_at" in APPLY_OVERLAY_DEMANDS
        assert "DETACH DELETE d" in APPLY_OVERLAY_DEMANDS
        assert "$expired_before" in APPLY_OVERLAY_DEMANDS

    def test_a_day_is_the_lifetime(self) -> None:
        """A pass runs every hour, so a day is two dozen chances for the line to appear; a merge
        request still unlisted after that was closed, or never existed."""
        assert timedelta(hours=1) * 12 <= OVERLAY_DEMAND_TTL <= timedelta(days=2)


def test_the_statements_are_the_domains_own() -> None:
    """Named from the module, not restated: a renamed sentinel must fail here, not pass silently."""
    assert "// branches:place-overlay-demand" in PLACE_OVERLAY_DEMAND
    assert "// branches:apply-overlay-demands" in APPLY_OVERLAY_DEMANDS
    assert branches.PLACE_OVERLAY_DEMAND is PLACE_OVERLAY_DEMAND
