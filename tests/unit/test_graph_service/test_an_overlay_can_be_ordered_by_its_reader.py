"""`DemandBranchOverlay`: the review of a branch nobody analysed orders its analysis.

The mark itself is old (ADR-075): a read that hits a stale or missing overlay writes
`overlay_demanded_at`, and the branch-overlay sweep takes demanded branches first,
whatever the age of their last commit. What was missing was a way for a service
OUTSIDE graph-service to place it — review-service reads the graph only through the
read-only Query RPC, so the one caller that most needs an overlay could not order one.

The answer must say whether the order LANDED, and landed means a pass will honour it.
review-service turns it into a sentence a person acts on ("its analysis has been
ordered"). So two kinds of "no" come back as values, never as an order placed:

    the graph has no such branch         the write matches nothing
    no pass will ever build it           the base line; a merged, deleted or
                                         commitless line — judged by the rule
                                         the pass itself filters by, and NOT written

A branch Council's clone has not had yet — in the graph only by name, because knowledge
was written on it — is neither: no pass builds it today, and the pass that finds it in the
clone does, so its order is placed and honoured one pass later.
"""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DemandBranchOverlayRequest,
    DemandBranchOverlayResponse,
    OverlayOrderRefused,
)
from graph_service.domain.branches import MARK_OVERLAY_DEMANDED, READ_OVERLAY_ORDER_SUBJECT
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"

LIVE = {"name": "feat/x", "is_base": "false", "status": "active", "observed": "true", "tip_sha": "t1"}


class _Store:
    """Answers the two statements of an order with what a real MATCH would return.

    ``subject`` is the branch as the read projects it (``None``: the graph has no such
    branch). ``vanishes`` makes the WRITE match nothing although the read found the
    branch — it was deleted in between.
    """

    def __init__(self, subject: dict[str, str] | None, *, vanishes: bool = False) -> None:
        self.subject = subject
        self.vanishes = vanishes
        self.queries: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if cypher == READ_OVERLAY_ORDER_SUBJECT:
            return [dict(self.subject)] if self.subject is not None else []
        if cypher == MARK_OVERLAY_DEMANDED:
            return [] if self.subject is None or self.vanishes else [{"name": params.get("name")}]
        raise AssertionError(f"an order ran a query it has no business running: {cypher[:60]}")

    def writes(self) -> list[dict[str, Any]]:
        return [params for cypher, params in self.queries if cypher == MARK_OVERLAY_DEMANDED]


def _request(**over: str) -> DemandBranchOverlayRequest:
    fields = {"project_id": PID, "repo_id": "r1", "branch": "feat/x"}
    fields.update(over)
    return DemandBranchOverlayRequest(**fields)


async def _order(store: _Store, **over: str) -> DemandBranchOverlayResponse:
    return await GraphServiceImpl(repository=store).demand_branch_overlay(  # type: ignore[arg-type]
        _request(**over),
    )


@pytest.mark.asyncio
async def test_a_live_branch_is_marked_and_says_so() -> None:
    store = _Store(LIVE)
    response = await _order(store)

    assert response.demanded is True and response.reason == ""
    assert response.refused == OverlayOrderRefused.UNSPECIFIED
    [params] = store.writes()
    assert (params["project_id"], params["repo_id"], params["name"]) == (PID, "r1", "feat/x")
    assert params["at"], "a demand with no time cannot be ordered against the last attempt"


@pytest.mark.asyncio
async def test_a_branch_the_graph_does_not_have_is_not_an_order_placed() -> None:
    response = await _order(_Store(None))

    assert response.demanded is False
    assert response.refused == OverlayOrderRefused.NOT_IN_GRAPH
    assert "feat/x" in response.reason and "r1" in response.reason


@pytest.mark.asyncio
async def test_a_branch_that_left_between_the_read_and_the_write_is_not_an_order_placed() -> None:
    """The discriminating input for reading the write's rows: a servicer that
    answered from "the query ran" says ordered here."""
    response = await _order(_Store(LIVE, vanishes=True))

    assert response.demanded is False
    assert response.refused == OverlayOrderRefused.NOT_IN_GRAPH


@pytest.mark.asyncio
@pytest.mark.parametrize(("subject", "refused", "said"), [
    pytest.param({**LIVE, "is_base": "true"}, OverlayOrderRefused.BASE_LINE, "base line",
                 id="base-line"),
    pytest.param({**LIVE, "status": "merged"}, OverlayOrderRefused.NOT_A_LIVE_LINE, "merged",
                 id="merged"),
    pytest.param({**LIVE, "status": "deleted"}, OverlayOrderRefused.NOT_A_LIVE_LINE, "deleted",
                 id="deleted"),
    # Never seen AND merged: what ended is refused whatever the clone had — a branch that was
    # seen and ended is not one waiting to be seen.
    pytest.param({**LIVE, "observed": "false", "status": "merged"}, OverlayOrderRefused.NOT_A_LIVE_LINE,
                 "merged", id="merged-and-never-seen"),
    pytest.param({**LIVE, "tip_sha": ""}, OverlayOrderRefused.NOT_A_LIVE_LINE, "no commits",
                 id="no-commits"),
])
async def test_a_branch_no_pass_builds_is_refused_and_nothing_is_written(
    subject: dict[str, str], refused: OverlayOrderRefused, said: str,
) -> None:
    """An order for a branch the pass never takes would be a mark nobody reads —
    and the sentence built on it would promise an analysis that never comes."""
    store = _Store(subject)
    response = await _order(store)

    assert response.demanded is False
    assert response.refused == refused
    assert said in response.reason and "feat/x" in response.reason
    assert store.writes() == [], "a refused order must not write the mark"


@pytest.mark.asyncio
async def test_a_branch_the_clone_has_not_had_yet_is_marked_for_the_pass_that_finds_it() -> None:
    """The shape the knowledge write leaves (`anchors._create_unseen_branch`): no tip, never
    seen. The pass that finds the branch in the clone marks it seen before it plans and leaves
    the mark standing, so the mark has a reader. Measured 2026-11-16: refused as "push it"
    about a branch pushed after the last pass, the review offered nothing to press."""
    store = _Store({**LIVE, "observed": "false", "tip_sha": ""})
    response = await _order(store)

    assert response.demanded is True and response.reason == ""
    assert response.refused == OverlayOrderRefused.UNSPECIFIED
    [params] = store.writes()
    assert params["name"] == "feat/x"


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["project_id", "repo_id", "branch"])
async def test_an_unaddressed_order_is_refused_before_anything_is_written(missing: str) -> None:
    store = _Store(LIVE)
    response = await _order(store, **{missing: ""})

    assert response.demanded is False
    assert response.refused == OverlayOrderRefused.INCOMPLETE
    assert missing in response.reason
    assert store.queries == [], "nothing may be read or written for an order with no address"
