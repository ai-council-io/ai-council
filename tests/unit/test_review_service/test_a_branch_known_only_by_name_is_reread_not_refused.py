"""A branch the graph knows only by name is refused as LINE_UNKNOWN, with its analysis ordered.

Such a branch is in the graph because knowledge was written on it (or a task registered it)
before any branch pass found it in Council's clone: ``observed = 'false'``, no commits on record.
Measured 2026-11-16 on the stand, `fix/single-defect` — written on at 08:49Z, pushed at 09:24Z,
after the 09:00Z pass. "Review a branch" answered LINE_NOT_LIVE: "…Council has never seen it in
a clone of the repository — push it, then sync the branches", with nothing to press, about a
branch that WAS pushed. LINE_NOT_LIVE is the value of what no pass repairs (merged, deleted);
this one a branch pass repairs, which is LINE_UNKNOWN, the value the page offers "Re-read
branches and review" for.

The analysis is ordered before the refusal: the pass that finds the branch marks it seen before
it plans, and the standing order makes that same pass build it — one press, one pass.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.graph.v1 import OverlayOrderRefused
from ai_council_proto.ai_council.review.v1 import ReviewNotStarted
from review_service.graph_reader import LineIdentity
from review_service.overlay_demand import OverlayDemandOutcome

from .test_a_branch_review_measures_its_own_material import _Measurer, _Reader, _request, _servicer
from .test_a_refusal_says_who_repairs_it import _Overlays

#: What the identity read returns for such a branch: placed, no overlay, never in the clone.
_UNREAD = LineIdentity(incarnation="1", in_clone=False)


@pytest.mark.asyncio
async def test_it_is_refused_as_what_a_branch_pass_repairs_and_its_analysis_is_ordered() -> None:
    overlays = _Overlays()
    measurer = _Measurer()

    answer = await _servicer(reader=_Reader(_UNREAD), overlays=overlays, measurer=measurer).review_branch(
        _request(branch="fix/single-defect"),
    )

    assert answer.run_id == ""
    assert ReviewNotStarted(answer.not_started) == ReviewNotStarted.LINE_UNKNOWN
    assert overlays.asked == [("pid", "repo", "fix/single-defect")]
    assert measurer.asked == [], "a branch no pass has read has nothing to measure"
    reason = answer.unavailable_reason
    assert "fix/single-defect" in reason
    assert "re-read" in reason and "ordered" in reason
    assert "never pushed" in reason, "the other cause a person can tell apart is named too"
    for jargon in ("overlay", "watermark", "incarnation", "clone"):
        assert jargon not in reason, f"{jargon!r} is a word from inside Council: {reason}"


@pytest.mark.asyncio
@pytest.mark.parametrize("overlays", [
    pytest.param(None, id="no-order-channel"),
    pytest.param(_Overlays(OverlayDemandOutcome(
        demanded=False, reason="the graph has no branch fix/x", refused=OverlayOrderRefused.NOT_IN_GRAPH,
    )), id="order-not-placed"),
])
async def test_an_order_that_did_not_land_is_not_called_ordered(overlays: _Overlays | None) -> None:
    """A person waits on the word "ordered". The value stays: a branch pass still repairs it,
    and the review asked again after it orders the analysis itself."""
    answer = await _servicer(reader=_Reader(_UNREAD), overlays=overlays).review_branch(_request())

    assert ReviewNotStarted(answer.not_started) == ReviewNotStarted.LINE_UNKNOWN
    assert "ordered" not in answer.unavailable_reason
    assert "re-read" in answer.unavailable_reason


@pytest.mark.asyncio
async def test_the_control_a_branch_the_clone_has_had_is_still_not_analysed() -> None:
    """The discriminating pair: the same identity seen in the clone, without an overlay, is the
    analysis LINE_NOT_ANALYSED orders — so the flag, not the missing ends, decides above."""
    seen = LineIdentity(incarnation="1", in_clone=True)

    answer = await _servicer(reader=_Reader(seen), overlays=_Overlays()).review_branch(_request())

    assert ReviewNotStarted(answer.not_started) == ReviewNotStarted.LINE_NOT_ANALYSED
