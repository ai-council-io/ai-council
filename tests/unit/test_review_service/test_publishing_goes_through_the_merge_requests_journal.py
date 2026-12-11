"""`PublishFindings` / `ListPublishedFindings` over the real wire.

The journal's rules are pinned in `test_a_merge_request_is_its_own_publication_
journal.py` against the module; here the RPC half: what each refusal crosses the
wire as, so the gateway's one status table can map it for a person —

    the merge request already holds a finding   ALREADY_EXISTS   409, "already on it"
    nothing to publish, or a bad address        INVALID_ARGUMENT 400, the caller's
    the forge refused (no credential, …)        ITS status       passed through whole
    the forge could not be reached              UNAVAILABLE      503, ask again later
    no forge client wired                       FAILED_PRECONDITION

`grpclib.testing.ChannelFor` runs the real client and server machinery in memory;
the only double is the forge, the one external boundary.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrNoteRequest,
    CreateMrNoteResponse,
    ListMrNotesRequest,
    ListMrNotesResponse,
)
from ai_council_proto.ai_council.review.v1 import (
    ListPublishedFindingsRequest,
    MergeRequestAddress,
    PublishFindingsRequest,
    ReviewServiceStub,
)
from grpclib import GRPCError
from grpclib.const import Status
from grpclib.testing import ChannelFor
from review_service.publication import Publisher
from review_service.servicer import ReviewServicer

from .test_a_merge_request_is_its_own_publication_journal import _BODY, _Forge

_ADDRESS = MergeRequestAddress(
    user_id="u-publisher", provider="gitlab", provider_repo_id="90", provider_mr_id="10",
)
_A, _C = "a" * 64, "c" * 64


class _NoState:
    async def read(self, **_: str) -> object:  # pragma: no cover - never asked here
        raise AssertionError("the journal RPCs read no review state")


async def _call(servicer: ReviewServicer, rpc: str, request: object) -> object:
    async with ChannelFor([servicer]) as channel:
        return await getattr(ReviewServiceStub(channel), rpc)(request)


def _servicer(forge: object | None) -> ReviewServicer:
    return ReviewServicer(
        reader=_NoState(),  # type: ignore[arg-type]
        publisher=Publisher(forge) if forge is not None else None,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_a_publication_is_read_back_from_the_merge_request() -> None:
    forge = _Forge()
    servicer = _servicer(forge)

    published = await _call(servicer, "publish_findings", PublishFindingsRequest(
        merge_request=_ADDRESS, body=_BODY, fingerprints=[_A],
    ))
    held = await _call(servicer, "list_published_findings", ListPublishedFindingsRequest(
        merge_request=_ADDRESS,
    ))

    assert published.recorded == [_A]  # type: ignore[attr-defined]
    assert [(p.fingerprint, p.provider_note_id) for p in held.published] == [  # type: ignore[attr-defined]
        (_A, published.provider_note_id),  # type: ignore[attr-defined]
    ]
    assert held.published[0].published_at_seconds == 1_790_000_000  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_second_press_is_refused_as_already_existing_and_names_the_note() -> None:
    forge = _Forge()
    servicer = _servicer(forge)
    first = await _call(servicer, "publish_findings", PublishFindingsRequest(
        merge_request=_ADDRESS, body=_BODY, fingerprints=[_A],
    ))

    with pytest.raises(GRPCError) as refused:
        await _call(servicer, "publish_findings", PublishFindingsRequest(
            merge_request=_ADDRESS, body=_BODY, fingerprints=[_A, _C],
        ))

    assert refused.value.status == Status.ALREADY_EXISTS
    assert first.provider_note_id in (refused.value.message or "")  # type: ignore[attr-defined]
    assert len(forge.created) == 1


@pytest.mark.parametrize(
    "request_",
    [
        PublishFindingsRequest(merge_request=_ADDRESS, body=_BODY, fingerprints=[]),
        PublishFindingsRequest(merge_request=_ADDRESS, body="", fingerprints=[_A]),
        PublishFindingsRequest(
            merge_request=MergeRequestAddress(provider="gitlab", provider_repo_id="90"),
            body=_BODY, fingerprints=[_A],
        ),
    ],
    ids=["no-findings", "no-body", "half-an-address"],
)
@pytest.mark.asyncio
async def test_what_the_caller_must_fix_is_invalid_argument(request_: PublishFindingsRequest) -> None:
    forge = _Forge()

    with pytest.raises(GRPCError) as refused:
        await _call(_servicer(forge), "publish_findings", request_)

    assert refused.value.status == Status.INVALID_ARGUMENT
    assert refused.value.message
    assert forge.created == []


class _RefusingForge(_Forge):
    async def list_mr_notes(self, request: ListMrNotesRequest) -> ListMrNotesResponse:
        raise GRPCError(
            Status.FAILED_PRECONDITION, "the publisher has no GitLab connection",
        )


class _UnreachableForge(_Forge):
    async def list_mr_notes(self, request: ListMrNotesRequest) -> ListMrNotesResponse:
        raise ConnectionRefusedError("forge-service:50059")

    async def create_mr_note(self, request: CreateMrNoteRequest) -> CreateMrNoteResponse:
        raise AssertionError("never reached: the journal could not be read")


@pytest.mark.asyncio
async def test_the_forges_own_refusal_crosses_whole() -> None:
    """Its status AND its sentence: the forge knows it is a missing credential and
    who repairs it, and a status rewritten here would send a person elsewhere."""
    with pytest.raises(GRPCError) as refused:
        await _call(_servicer(_RefusingForge()), "list_published_findings",
                    ListPublishedFindingsRequest(merge_request=_ADDRESS))

    assert refused.value.status == Status.FAILED_PRECONDITION
    assert "no GitLab connection" in (refused.value.message or "")


@pytest.mark.asyncio
async def test_an_unreachable_forge_is_unavailable_and_nothing_is_published() -> None:
    with pytest.raises(GRPCError) as refused:
        await _call(_servicer(_UnreachableForge()), "publish_findings",
                    PublishFindingsRequest(merge_request=_ADDRESS, body=_BODY, fingerprints=[_A]))

    assert refused.value.status == Status.UNAVAILABLE
    assert "forge" in (refused.value.message or "")


@pytest.mark.asyncio
async def test_a_service_without_a_forge_client_says_so() -> None:
    with pytest.raises(GRPCError) as refused:
        await _call(_servicer(None), "list_published_findings",
                    ListPublishedFindingsRequest(merge_request=_ADDRESS))

    assert refused.value.status == Status.FAILED_PRECONDITION
    assert "forge" in (refused.value.message or "")
