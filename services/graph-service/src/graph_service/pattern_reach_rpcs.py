"""`CountPatternReach` (ADR-215, amendment 2026-10-23): how far each pattern reaches into a project.

The import asks it about the readings of a bundle's references that the bundle itself cannot
settle (`ai_council_shared.export.readings_to_judge`). A class of its own, mixed into
`servicer.GraphServiceImpl`, which only assembles the areas. Thin, as every handler
there: the count is `knowledge.counting.count_pattern_reach`'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    CountPatternReachRequest,
    CountPatternReachResponse,
    PatternReachCount,
)
from ai_council_shared.export import TARGET_REACH_SLICE
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.domain.knowledge import counting as knowledge_counting

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class PatternReachRpcs:
    """`CountPatternReach` over the servicer's repository."""

    _repo: Neo4jRepository

    async def count_pattern_reach(
        self, count_pattern_reach_request: CountPatternReachRequest,
    ) -> CountPatternReachResponse:
        """Per pattern, the project's code entities it matches; the uncounted ones named."""
        req = count_pattern_reach_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if len(req.patterns) > TARGET_REACH_SLICE:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                f"{len(req.patterns)} patterns in one request; send at most {TARGET_REACH_SLICE}",
            )
        if req.timeout_seconds <= 0:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                f"timeout_seconds is an allowance in seconds and must be positive, not {req.timeout_seconds}",
            )
        reach = await knowledge_counting.count_pattern_reach(
            self._repo, req.project_id, list(req.patterns), budget_s=req.timeout_seconds,
        )
        return CountPatternReachResponse(
            counted=[PatternReachCount(pattern=p, entities=n) for p, n in reach.counted.items()],
            uncounted=reach.uncounted,
            holds_code=reach.holds_code,
        )
