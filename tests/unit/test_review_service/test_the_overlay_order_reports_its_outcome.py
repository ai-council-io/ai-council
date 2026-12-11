"""Ordering a branch's analysis reports whether the order landed — and never raises.

It sits in front of a refusal a person reads ("its analysis has been ordered"), so
an order that did not land must come back as exactly that, with its cause: the
sentence a caller builds on `demanded=True` sends a person to wait for an analysis,
and one built on a lost order would send them to wait for nothing.
"""

from __future__ import annotations

import logging

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DemandBranchOverlayRequest,
    DemandBranchOverlayResponse,
    OverlayOrderRefused,
)
from review_service.overlay_demand import GraphOverlayDemand


class _Graph:
    def __init__(
        self, response: DemandBranchOverlayResponse | None = None, raises: Exception | None = None,
    ) -> None:
        # `is not None`, never `or`: a betterproto message whose fields are all
        # default is FALSY, and `demanded=False` with no reason is exactly that.
        self.response = (
            response if response is not None else DemandBranchOverlayResponse(demanded=True)
        )
        self.raises = raises
        self.sent: list[DemandBranchOverlayRequest] = []

    async def demand_branch_overlay(
        self, request: DemandBranchOverlayRequest,
    ) -> DemandBranchOverlayResponse:
        self.sent.append(request)
        if self.raises is not None:
            raise self.raises
        return self.response


async def _demand(graph: _Graph):  # noqa: ANN202 - the outcome type is the subject
    return await GraphOverlayDemand(graph).demand(  # type: ignore[arg-type]
        project_id="pid", repo_id="repo", branch="feat/x",
    )


@pytest.mark.asyncio
async def test_the_order_names_the_branch_it_is_for() -> None:
    graph = _Graph()
    outcome = await _demand(graph)

    assert outcome.demanded is True and outcome.reason == ""
    assert [(r.project_id, r.repo_id, r.branch) for r in graph.sent] == [
        ("pid", "repo", "feat/x"),
    ]


@pytest.mark.asyncio
async def test_graph_services_refusal_travels_with_its_words_and_its_value() -> None:
    """The value is what the caller branches on; the words are what a person reads.
    Losing the value here would leave review-service to guess the refusal from prose."""
    graph = _Graph(DemandBranchOverlayResponse(
        demanded=False, reason="feat/x is merged", refused=OverlayOrderRefused.NOT_A_LIVE_LINE,
    ))
    outcome = await _demand(graph)

    assert outcome.demanded is False
    assert outcome.reason == "feat/x is merged"
    assert outcome.refused == OverlayOrderRefused.NOT_A_LIVE_LINE


@pytest.mark.asyncio
async def test_an_order_that_landed_carries_no_refusal() -> None:
    """The control: a translator that stamped every outcome with a refusal value
    would pass the test above."""
    outcome = await _demand(_Graph())

    assert outcome.refused == OverlayOrderRefused.UNSPECIFIED


@pytest.mark.asyncio
async def test_a_refusal_with_no_words_still_says_it_did_not_land() -> None:
    """A producer that answers `demanded=False` and nothing else must not become a
    blank in the sentence a person reads."""
    outcome = await _demand(_Graph(DemandBranchOverlayResponse(demanded=False)))

    assert outcome.demanded is False
    assert outcome.reason, "an order that did not land needs a cause to print"


@pytest.mark.asyncio
async def test_a_call_that_failed_is_an_order_not_placed(caplog: pytest.LogCaptureFixture) -> None:
    """Errors as data: the caller is mid-refusal and has nothing useful to do with an
    exception, but the cause is logged with its traceback before it is flattened."""
    with caplog.at_level(logging.WARNING, logger="review_service.overlay_demand"):
        outcome = await _demand(_Graph(raises=ConnectionError("graph-service unreachable")))

    assert outcome.demanded is False
    assert "graph-service unreachable" in outcome.reason
    # Nobody said no — the order's fate is unknown, which is not a refusal value.
    assert outcome.refused == OverlayOrderRefused.UNSPECIFIED
    assert any(record.exc_info for record in caplog.records), (
        "the cause was flattened into a sentence without the traceback reaching the log"
    )
