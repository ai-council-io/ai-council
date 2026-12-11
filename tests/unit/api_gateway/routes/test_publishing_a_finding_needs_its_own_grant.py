"""The route that lets `review:publish` be spent, the gate that guards it, and the
journal read beside it.

Step 0 minted `review:publish` in the authz catalog, mirrored it into
`ui/.../roles/catalog.ts`, and pinned both with a drift gate. Its own changelog
then recorded what could not be checked: *"the acceptance «403 without grants» — there is nothing to
gate yet, there are no routes."* The acceptance that was unbuildable is the point of
this file: without the grant nothing is published, with it the note lands, and
the two are asserted against the SAME route.

Since 2026-09-23 the route publishes through review-service's `PublishFindings`,
not straight into forge-service: the merge request is the publication journal
(design B7 rule 5), and checking "does it already hold these findings" before
writing is domain logic a thin proxy must not carry.

## Why the body is not composed here

The caller sends the text. A gateway that re-rendered the finding would produce a
second rendering, and the screen's preview could then differ from what the
author's colleagues read — the reviewer approves one paragraph and the team gets
another. Sending exactly what was shown makes the preview the payload.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    ListPublishedFindingsResponse,
    PublishedFinding,
    PublishFindingsResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import router as review_router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

_PROJECT = "11111111-2222-3333-4444-555555555555"
_URL = f"/api/v1/projects/{_PROJECT}/review-comments"
_FP = "3f" * 32
_PAYLOAD = {
    "provider": "gitlab",
    "provider_repo_id": "90",
    "provider_mr_id": "9",
    "body": "This function ignores the retry budget.\n\nSee ADR-024 §3.\n",
    "fingerprints": [_FP],
}
_JOURNAL_URL = f"{_URL}?provider=gitlab&provider_repo_id=90&provider_mr_id=9"


#: 2026-09-02T10:00:00Z, as the forge dated the note.
_CREATED_SECONDS = 1788343200


def _published(**over: Any) -> PublishFindingsResponse:
    """review-service's answer, built from the REAL message rather than a MagicMock.

    This used to stand in for the FORGE, as `MagicMock()` with `created_at` set to
    a STRING — the one line that hid a defect making every successful publish
    answer 500. A mock returns whatever you assign; the generated message will not
    hold a value of the wrong type.
    """
    seconds = over.get("created_at", _CREATED_SECONDS)
    return PublishFindingsResponse(
        provider_note_id=over.get("id", "4242"),
        author_username=over.get("author", "council-bot"),
        published_at_seconds=seconds if seconds else None,
        recorded=[_FP],
    )


def _review(result: object, journal: object = None) -> MagicMock:
    review = MagicMock()
    if isinstance(result, BaseException):
        review.publish_findings = AsyncMock(side_effect=result)
    else:
        review.publish_findings = AsyncMock(return_value=result)
    if isinstance(journal, BaseException):
        review.list_published_findings = AsyncMock(side_effect=journal)
    else:
        review.list_published_findings = AsyncMock(
            return_value=journal or ListPublishedFindingsResponse(),
        )
    return review


def _app(review: MagicMock, *, user_id: str = "publisher-1") -> FastAPI:
    """The router under the app-level dependencies production applies.

    `GLOBAL_DEPENDENCIES` rather than a bare `FastAPI()`: a bare test app once
    kept 829 gateway tests green while every WebSocket handshake in production
    failed, and it also lets a test drive a request the edge would have refused.
    """
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = user_id
        return await call_next(request)

    app.include_router(review_router)
    # Neutralised HERE so these tests answer "what does the route do", and the
    # rights are answered separately, unmocked, at the bottom of this file. Keyed
    # on the dependency object so a renamed gate fails loudly instead of quietly
    # overriding nothing.
    app.dependency_overrides[review_module._publish.dependency] = lambda: None  # noqa: SLF001
    app.dependency_overrides[review_module._view.dependency] = lambda: None  # noqa: SLF001
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


# --- what reaches review-service ----------------------------------------------


@pytest.mark.asyncio
async def test_the_text_shown_is_the_text_sent_with_the_findings_it_carries() -> None:
    """Byte-for-byte, including the blank line and the trailing newline — and the
    fingerprints, which are what the merge request's journal will be read by."""
    review = _review(_published())
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.status_code == 200
    sent = review.publish_findings.await_args.args[0]
    assert sent.body == _PAYLOAD["body"]
    assert list(sent.fingerprints) == [_FP]
    assert (sent.merge_request.provider, sent.merge_request.provider_repo_id,
            sent.merge_request.provider_mr_id) == ("gitlab", "90", "9")


@pytest.mark.asyncio
async def test_the_publisher_signs_it_not_the_project_owner() -> None:
    """Publishing is an act with an author, and the forge's audit log records it."""
    review = _review(_published())
    async with _client(_app(review, user_id="publisher-1")) as client:
        await client.post(_URL, json=_PAYLOAD)

    assert review.publish_findings.await_args.args[0].merge_request.user_id == "publisher-1"


@pytest.mark.asyncio
async def test_the_forge_handle_comes_back() -> None:
    async with _client(_app(_review(_published(id="99")))) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.json()["provider_note_id"] == "99"
    assert resp.json()["author_username"] == "council-bot"
    assert resp.json()["created_at_seconds"] == _CREATED_SECONDS
    assert resp.json()["recorded"] == [_FP]


@pytest.mark.asyncio
async def test_a_note_the_forge_did_not_date_says_so_rather_than_claiming_1970() -> None:
    async with _client(_app(_review(_published(created_at=0)))) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.status_code == 200
    assert resp.json()["created_at_seconds"] is None


@pytest.mark.asyncio
async def test_a_finding_the_merge_request_already_holds_is_a_conflict_naming_the_note() -> None:
    """409, and review-service's sentence — it knows which note holds what."""
    review = _review(GRPCError(
        GRPCStatus.ALREADY_EXISTS,
        "1 of these findings is already on the merge request (note 33295); nothing was posted",
    ))
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.status_code == 409
    assert "33295" in resp.text


@pytest.mark.asyncio
async def test_a_forge_refusal_reaches_the_person() -> None:
    review = _review(GRPCError(GRPCStatus.FAILED_PRECONDITION, "insufficient scope"))
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.status_code >= 400
    assert "scope" in resp.text


@pytest.mark.asyncio
async def test_a_failed_publish_is_attempted_exactly_once() -> None:
    """No forge offers an idempotency key on a note, so a retry duplicates."""
    review = _review(GRPCError(GRPCStatus.UNAVAILABLE, "review-service down"))
    async with _client(_app(review)) as client:
        await client.post(_URL, json=_PAYLOAD)

    assert review.publish_findings.await_count == 1


@pytest.mark.parametrize(
    "payload",
    [{**_PAYLOAD, "body": ""}, {**_PAYLOAD, "fingerprints": []}],
    ids=["no-body", "no-findings"],
)
@pytest.mark.asyncio
async def test_what_cannot_be_published_never_leaves_the_gateway(payload: dict[str, Any]) -> None:
    """A note naming no finding could never be recognised on the merge request
    again, so it would be published blind; an empty one publishes nothing."""
    review = _review(_published())
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json=payload)

    assert resp.status_code == 422
    review.publish_findings.assert_not_awaited()


# --- the journal ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_journal_says_which_findings_the_merge_request_holds() -> None:
    journal = ListPublishedFindingsResponse(published=[
        PublishedFinding(
            fingerprint=_FP, provider_note_id="33295", author_username="owner",
            published_at_seconds=_CREATED_SECONDS,
        ),
        PublishedFinding(fingerprint="ab" * 32, provider_note_id="33301"),
    ])
    review = _review(_published(), journal)
    async with _client(_app(review, user_id="viewer-1")) as client:
        resp = await client.get(_JOURNAL_URL)

    assert resp.status_code == 200
    assert resp.json()["published"] == [
        {"fingerprint": _FP, "provider_note_id": "33295", "author_username": "owner",
         "published_at_seconds": _CREATED_SECONDS},
        {"fingerprint": "ab" * 32, "provider_note_id": "33301", "author_username": "",
         "published_at_seconds": None},
    ]
    asked = review.list_published_findings.await_args.args[0].merge_request
    assert (asked.user_id, asked.provider, asked.provider_repo_id, asked.provider_mr_id) == (
        "viewer-1", "gitlab", "90", "9",
    )


@pytest.mark.asyncio
async def test_a_journal_that_could_not_be_read_is_not_an_empty_one() -> None:
    """An unreadable journal must not read as "the merge request holds nothing" —
    that answer would invite the very duplicate the journal exists to prevent."""
    review = _review(_published(), GRPCError(
        GRPCStatus.FAILED_PRECONDITION, "the viewer has no GitLab connection",
    ))
    async with _client(_app(review)) as client:
        resp = await client.get(_JOURNAL_URL)

    assert resp.status_code >= 400
    assert "GitLab connection" in resp.text


# --- the grant, unmocked ------------------------------------------------------


def _gated_app(
    review: MagicMock, monkeypatch: pytest.MonkeyPatch, *, allowed: bool,
) -> tuple[FastAPI, list[dict[str, Any]]]:
    """The route behind the real gate, with only the permission ANSWER stubbed."""
    from api_gateway.authz_cache import permission_cache  # noqa: PLC0415

    checked: list[dict[str, Any]] = []

    async def _decide(_pool: object, **kwargs: Any) -> bool:  # noqa: ANN401
        checked.append(kwargs)
        return allowed

    monkeypatch.setattr(permission_cache, "check", _decide)

    app = FastAPI()
    pool = MagicMock()
    pool.review = review
    # A project in the caller's company owned by somebody else: cross-company 404
    # off and owner bypass off, so the permission check is what decides.
    project = MagicMock(id=_PROJECT, owner_id="someone-else", company_id="co-1")
    pool.state.get_project = AsyncMock(return_value=MagicMock(project=project))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(review_router)
    return app, checked


@pytest.mark.asyncio
async def test_without_the_grant_nothing_is_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The load-bearing half is the service assertion: a 403 with the comment
    already posted would be the worst of both, and a status alone cannot tell."""
    review = _review(_published())
    app, _ = _gated_app(review, monkeypatch, allowed=False)
    async with _client(app) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.status_code == 403
    review.publish_findings.assert_not_awaited()


@pytest.mark.asyncio
async def test_with_the_grant_it_publishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control, without which the refusal above proves nothing."""
    review = _review(_published())
    app, _ = _gated_app(review, monkeypatch, allowed=True)
    async with _client(app) as client:
        resp = await client.post(_URL, json=_PAYLOAD)

    assert resp.status_code == 200
    review.publish_findings.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_gate_asks_for_publish_and_not_for_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, checked = _gated_app(_review(_published()), monkeypatch, allowed=True)
    async with _client(app) as client:
        await client.post(_URL, json=_PAYLOAD)

    assert checked, "the permission cache was never consulted"
    asked = {(c.get("feature"), c.get("action")) for c in checked}
    assert ("review", "publish") in asked, asked
    assert ("review", "run") not in asked, asked


@pytest.mark.asyncio
async def test_reading_the_journal_asks_for_view_and_not_for_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seeing what a merge request already holds is part of READING a review; a
    person who may view it must be able to tell what was published."""
    app, checked = _gated_app(_review(_published()), monkeypatch, allowed=True)
    async with _client(app) as client:
        resp = await client.get(_JOURNAL_URL)

    assert resp.status_code == 200
    asked = {(c.get("feature"), c.get("action")) for c in checked}
    assert ("review", "view") in asked, asked
    assert ("review", "publish") not in asked, asked
