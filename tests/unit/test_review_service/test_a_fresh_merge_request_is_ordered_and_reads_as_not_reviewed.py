"""A merge request opened after the last branch pass: its review orders it, and it reads "not reviewed".

Measured 2026-09-28 on keycloak: pull request #53273, opened a minute after the hourly pass listed
the forge's merge requests. Its card said "Review state unavailable — the graph knows no branch
'pull/53273'", and Review answered LINE_UNKNOWN without ordering anything — so the pass the page
then ran brought the line in, left it dormant (ADR-181 builds a merge-request line only on
demand), and the review asked again needed a second pass.

Two answers change, both for a MERGE-REQUEST line only:

* Review orders the line's analysis although the graph does not have it yet; graph-service keeps
  the order aside and the pass that writes the line builds it (`order_overlay`). The value stays
  LINE_UNKNOWN — the remedy is still a branch pass — and the sentence says it was ordered.
* The stored state reads NEVER REVIEWED, not unavailable: a review is stored on its line, and a
  line Council never brought in cannot have one. An ordinary branch the graph does not know stays
  unavailable — there the likelier story is a typo, and "not reviewed" would vouch for a branch
  that may not exist.
"""
from __future__ import annotations

import pytest
from ai_council_proto.ai_council.graph.v1 import OverlayOrderRefused
from ai_council_proto.ai_council.review.v1 import ReviewNotStarted
from review_service.graph_reader import GraphReviewStateReader, LineIdentity
from review_service.overlay_demand import OverlayDemandOutcome

from tests.unit.test_review_service.test_a_branch_review_measures_its_own_material import (
    _Reader,
    _request,
    _servicer,
)
from tests.unit.test_review_service.test_a_refusal_says_who_repairs_it import _Overlays
from tests.unit.test_review_service.test_the_queue_counts_findings_a_line_actually_has import (
    _Graph,
)


async def _unknown_identity(branch: str) -> LineIdentity:
    return await GraphReviewStateReader(_Graph([])).read_line_identity(  # type: ignore[arg-type]
        project_id="pid", repo_id="repo", branch=branch,
    )


@pytest.mark.asyncio
class TestReviewOrdersALineTheGraphHasNotRead:
    async def test_a_merge_request_line_is_ordered_and_the_sentence_says_so(self) -> None:
        overlays = _Overlays()
        identity = await _unknown_identity("pull/53273")

        handle = await _servicer(reader=_Reader(identity), overlays=overlays).review_branch(
            _request(branch="pull/53273"),
        )

        assert handle.run_id == ""
        assert handle.not_started == ReviewNotStarted.LINE_UNKNOWN
        assert overlays.asked == [("pid", "repo", "pull/53273")]
        assert "pull request #53273" in handle.unavailable_reason, "named as GitHub names it"
        assert "ordered" in handle.unavailable_reason
        assert "check the name" not in handle.unavailable_reason

    async def test_a_bitbucket_pull_request_is_named_as_bitbucket_names_it(self) -> None:
        overlays = _Overlays()
        identity = await _unknown_identity("pull-requests/7")

        handle = await _servicer(reader=_Reader(identity), overlays=overlays).review_branch(
            _request(branch="pull-requests/7"),
        )

        assert overlays.asked == [("pid", "repo", "pull-requests/7")]
        assert "pull request #7" in handle.unavailable_reason

    async def test_an_ordinary_branch_is_not_ordered(self) -> None:
        """The control: a name the graph does not know is most often a typo."""
        overlays = _Overlays()
        identity = await _unknown_identity("feat/typo")

        handle = await _servicer(reader=_Reader(identity), overlays=overlays).review_branch(
            _request(branch="feat/typo"),
        )

        assert handle.not_started == ReviewNotStarted.LINE_UNKNOWN
        assert overlays.asked == []
        assert "check the name" in handle.unavailable_reason

    async def test_an_order_graph_service_refused_keeps_the_plain_sentence(self) -> None:
        """"ordered" is said only when the order landed: a person waits on that word."""
        overlays = _Overlays(OverlayDemandOutcome(
            demanded=False, reason="graph-service is down",
            refused=OverlayOrderRefused.UNSPECIFIED,
        ))
        identity = await _unknown_identity("pull/53273")

        handle = await _servicer(reader=_Reader(identity), overlays=overlays).review_branch(
            _request(branch="pull/53273"),
        )

        assert handle.not_started == ReviewNotStarted.LINE_UNKNOWN
        assert "ordered" not in handle.unavailable_reason
        assert "re-read" in handle.unavailable_reason

    async def test_without_an_orderer_the_refusal_stands_alone(self) -> None:
        identity = await _unknown_identity("pull/53273")

        handle = await _servicer(reader=_Reader(identity)).review_branch(
            _request(branch="pull/53273"),
        )

        assert handle.not_started == ReviewNotStarted.LINE_UNKNOWN
        assert "ordered" not in handle.unavailable_reason


@pytest.mark.asyncio
class TestTheStateOfALineTheGraphHasNotRead:
    async def test_a_merge_request_line_reads_as_never_reviewed(self) -> None:
        answer = await GraphReviewStateReader(_Graph([])).read(  # type: ignore[arg-type]
            project_id="pid", repo_id="repo", branch="pull/53273",
        )

        assert answer.unavailable_reason == ""
        assert not answer.was_reviewed

    async def test_an_ordinary_branch_stays_unavailable(self) -> None:
        """The control: without it, the answer above could be a reader that stopped saying
        unavailable altogether."""
        answer = await GraphReviewStateReader(_Graph([])).read(  # type: ignore[arg-type]
            project_id="pid", repo_id="repo", branch="feat/typo",
        )

        assert "knows no branch" in answer.unavailable_reason
        assert answer.transient is False
