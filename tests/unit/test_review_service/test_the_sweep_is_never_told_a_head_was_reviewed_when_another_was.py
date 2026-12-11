"""The MR sweep's dispatch against the REAL review-service, over a real gRPC wire.

The two halves are pinned on their own elsewhere: what the activity puts on the wire
(`test_the_mr_sweep_asks_the_forge_for_the_head_it_compares.py`, against a mocked stub)
and what the servicer decides (`test_a_refusal_says_who_repairs_it.py`, called
directly). Each is checked against a double of the other, written by the same author —
so neither can say whether `head_sha` survives the encoding, or whether the value the
servicer mints is the one the activity files as "awaiting analysis".

Here the activity is the real one, the servicer is the real one, and `grpclib.testing.
ChannelFor` runs the real client and server machinery in memory. The only doubles are
the graph's two answers — the line's identity and the overlay order — which is the
boundary this seam does not cross.

## The defect this seam exists to keep out

`ReviewBranch` reviews a line at the commit Council ANALYSED last; the sweep records the
head the FORGE reported. A push the branch pass had not read yet was reviewed at the
commit before it, recorded at the new one, and — a recorded head being never retried —
never reviewed at all.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from ai_council_proto.ai_council.review.v1 import ReviewRunHandle, ReviewServiceStub
from grpclib.testing import ChannelFor
from orchestrator_service.activities.mr_review_sweep import (
    DispatchResult,
    dispatch_mr_review,
)
from review_service.graph_reader import LineIdentity
from review_service.servicer import ReviewServicer

from .dispatched_run import ended
from .test_a_branch_review_measures_its_own_material import _Measurer, _Reader, _servicer
from .test_a_refusal_says_who_repairs_it import _Overlays

_ACTIVITY = "orchestrator_service.activities.mr_review_sweep"
_ANALYSED = "a" * 40
_PUSHED = "b" * 40


async def _dispatch_over_the_wire(servicer: ReviewServicer, head: str) -> DispatchResult:
    async with ChannelFor([servicer]) as channel:
        stub = ReviewServiceStub(channel)
        with patch(f"{_ACTIVITY}.create_stub", return_value=(stub, MagicMock())):
            return await dispatch_mr_review("pid", "repo", "feat/x", head)


@pytest.mark.asyncio
async def test_a_push_the_pass_has_not_read_is_waited_for_not_recorded() -> None:
    overlays = _Overlays()
    measurer = _Measurer()
    servicer = _servicer(
        reader=_Reader(LineIdentity(
            incarnation="1", overlay_base_sha="base", overlay_tip_sha=_ANALYSED,
        )),
        measurer=measurer,
        overlays=overlays,
    )

    result = await _dispatch_over_the_wire(servicer, _PUSHED)

    assert result.run_id == "", (
        "a run id sends the workflow on to stamp the watermark — for a head this run "
        "would not have reviewed"
    )
    assert result.awaiting_analysis is True, (
        "the value minted by review-service must arrive as the one the sweep files "
        "under 'awaiting analysis', or the next tick never comes back for this head"
    )
    assert _PUSHED[:12] in result.refused and _ANALYSED[:12] in result.refused
    assert result.error == ""
    assert overlays.asked == [("pid", "repo", "feat/x")]
    assert measurer.asked == []


@pytest.mark.asyncio
async def test_the_head_that_was_analysed_is_reviewed() -> None:
    """The control: the same line, asked about the commit Council analysed. A seam that
    refused every named head would pass the test above and never review anything."""
    overlays = _Overlays()
    measurer = _Measurer()
    servicer = _servicer(
        reader=_Reader(LineIdentity(
            incarnation="1", overlay_base_sha="base", overlay_tip_sha=_ANALYSED,
        )),
        measurer=measurer,
        overlays=overlays,
    )

    result = await _dispatch_over_the_wire(servicer, _ANALYSED)
    await ended(servicer, ReviewRunHandle(run_id=result.run_id))

    assert result.run_id and not result.refused and not result.error
    assert [address.head_sha for address in measurer.asked] == [_ANALYSED]
    assert overlays.asked == []
