"""Order a branch's analysis when a review needs an overlay that does not exist yet.

**What this does NOT do.** It does not wait for the analysis and does not start it.
It writes the demand mark graph-service keeps on the branch (ADR-075); the
branch-overlay sweep takes demanded branches FIRST and whatever the age of their
last commit — but on its own schedule (hourly by default,
`branch_overlay_sweep_interval_seconds`). So an order placed now is answered by the
next sweep, not by this call. A person who needs it sooner starts the sweep from the
Branches page; the MR sweep simply asks again on its next tick.

It is also not a second opinion on staleness: the caller asks only when it has
already established that the line has no two ends to compare. Nor on eligibility:
whether any pass will ever build this branch's overlay is graph-service's rule, the
one the pass itself filters by, and its refusal comes back as a value (ADR-146).

Never raises. It sits inside a refusal a person reads, and the one thing that
sentence must not do is claim an order that did not land — so a failure comes back
as an outcome with its cause, and the traceback goes to the log first.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.graph.v1 import (
    DemandBranchOverlayRequest,
    GraphServiceStub,
    OverlayOrderRefused,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OverlayDemandOutcome:
    """Whether the order landed. ``reason`` is set exactly when it did not.

    ``refused`` is graph-service's own answer to WHY not, and only graph-service
    gives one: a call that failed on the way leaves it UNSPECIFIED, because nobody
    said no — the order's fate is unknown, which is a different fact from a branch
    no pass will ever analyse.
    """

    demanded: bool
    reason: str = ""
    refused: OverlayOrderRefused = OverlayOrderRefused.UNSPECIFIED


class OverlayDemand(Protocol):
    """Places the order; see the module docstring for what an order buys."""

    async def demand(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> OverlayDemandOutcome: ...


class GraphOverlayDemand:
    """Orders through graph-service, the one owner of the branch node.

    Takes a stub for the same reason the reader and the writer do: the service opens
    one channel for its lifetime, and a component opening its own would be a second
    place deciding the transport deadline.
    """

    def __init__(self, graph: GraphServiceStub) -> None:
        self._graph = graph

    async def demand(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> OverlayDemandOutcome:
        try:
            response = await self._graph.demand_branch_overlay(DemandBranchOverlayRequest(
                project_id=project_id, repo_id=repo_id, branch=branch,
            ))
        except Exception as exc:  # noqa: BLE001 - every failure is one answer: not placed
            logger.warning(
                "ordering the overlay of %s/%s failed", repo_id, branch, exc_info=True,
            )
            return OverlayDemandOutcome(
                demanded=False, reason=f"the order did not reach graph-service: {exc}",
            )
        if response.demanded:
            return OverlayDemandOutcome(demanded=True)
        return OverlayDemandOutcome(
            demanded=False,
            reason=response.reason or "graph-service did not record the order and gave no reason",
            refused=response.refused,
        )
