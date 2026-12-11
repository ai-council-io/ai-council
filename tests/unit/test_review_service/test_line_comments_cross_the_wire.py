"""`PublishFindings` with line comments, over the real wire (ADR-162).

The publisher's rules are pinned in `test_a_finding_is_published_on_its_line.py`; here
the RPC half — what each outcome crosses as, so the gateway's one status table maps it:

    lines that cannot be placed (MR moved, no commit recorded)   FAILED_PRECONDITION  409
    the stored review could not be read                          UNAVAILABLE          503
    a finding the caller named wrongly                           INVALID_ARGUMENT     400
    comments posted, some refused or unconfirmed                 OK, one outcome each

`grpclib.testing.ChannelFor` runs the real client and server machinery in memory.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.review.v1 import (
    LineComment,
    MergeRequestAddress,
    PostState,
    PublishFindingsRequest,
    ReviewServiceStub,
)
from grpclib import GRPCError
from grpclib.const import Status
from grpclib.testing import ChannelFor
from review_service.domain.state import unavailable
from review_service.publication import Publisher
from review_service.servicer import ReviewServicer

from .test_a_finding_is_published_on_its_line import _A, _B, _HEAD, _finding, _Forge, _Reviews, _state

_ADDRESS = MergeRequestAddress(
    user_id="u-publisher", provider="gitlab", provider_repo_id="90", provider_mr_id="10",
)


def _request(*fps: str, body: str = "", note: tuple[str, ...] = ()) -> PublishFindingsRequest:
    return PublishFindingsRequest(
        merge_request=_ADDRESS, body=body, fingerprints=list(note),
        line_comments=[LineComment(fingerprint=fp, body=f"on {fp[:2]}") for fp in fps],
        project_id="11111111-1111-1111-1111-111111111111", repo_id="repo-1",
        branch="review/block6",
    )


async def _call(forge: _Forge, reviews: _Reviews, request: PublishFindingsRequest) -> object:
    servicer = ReviewServicer(
        reader=reviews,  # type: ignore[arg-type]
        publisher=Publisher(forge, reviews=reviews),  # type: ignore[arg-type]
    )
    async with ChannelFor([servicer]) as channel:
        return await ReviewServiceStub(channel).publish_findings(request)


@pytest.mark.asyncio
async def test_each_line_outcome_crosses_by_name() -> None:
    from grpclib import GRPCError as ForgeError  # noqa: PLC0415

    forge = _Forge()
    forge.refuse_line[8] = ForgeError(Status.FAILED_PRECONDITION, "line_code must be valid")

    response = await _call(
        forge, _Reviews(_state(_finding(_A, 1), _finding(_B, 8))), _request(_A, _B),
    )

    first, second = response.line_comments  # type: ignore[attr-defined]
    assert (first.fingerprint, first.state) == (_A, PostState.POSTED)
    assert first.provider_note_id
    assert (second.fingerprint, second.state) == (_B, PostState.REFUSED)
    assert "line_code" in second.reason
    assert response.note_state == PostState.UNSPECIFIED  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_merge_request_that_moved_is_a_precondition() -> None:
    with pytest.raises(GRPCError) as caught:
        await _call(_Forge(head="f" * 40), _Reviews(_state(_finding(_A, 1))), _request(_A))

    assert caught.value.status is Status.FAILED_PRECONDITION
    assert "has commits the review has not seen" in str(caught.value.message)


@pytest.mark.asyncio
async def test_a_review_that_could_not_be_read_is_unavailable() -> None:
    with pytest.raises(GRPCError) as caught:
        await _call(_Forge(), _Reviews(unavailable("neo4j went away", transient=True)), _request(_A))

    assert caught.value.status is Status.UNAVAILABLE


@pytest.mark.asyncio
async def test_a_finding_the_review_does_not_raise_is_the_callers_to_fix() -> None:
    with pytest.raises(GRPCError) as caught:
        await _call(_Forge(), _Reviews(_state(_finding(_B, 8))), _request(_A))

    assert caught.value.status is Status.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_line_comments_need_the_change_they_are_placed_by() -> None:
    request = _request(_A)
    request.branch = ""

    with pytest.raises(GRPCError) as caught:
        await _call(_Forge(), _Reviews(_state(_finding(_A, 1))), request)

    assert caught.value.status is Status.INVALID_ARGUMENT
    assert "branch" in str(caught.value.message)


@pytest.mark.asyncio
async def test_the_head_the_review_judged_is_the_head_the_forge_is_asked_about() -> None:
    forge = _Forge()

    await _call(forge, _Reviews(_state(_finding(_A, 1))), _request(_A))

    assert forge.line_requests[0].head_sha == _HEAD
