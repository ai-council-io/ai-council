"""The routes that let `review:dismiss` be spent, and the gate that guards them (ADR-162).

Marking a finding "not an issue" changes what every reader of a change sees — the
finding stops counting against merging and stops being offered for publication — so
it is its own grant, not a side effect of `review:view`. The acceptance is asserted
against the SAME route both ways: without the grant nothing is marked, with it the
mark lands.

The route is a thin proxy. Who marks it comes from the signed-in caller — never from
the body, where a page could sign a mark with somebody else's name — and whether the
finding may be marked (the line's current review must raise it) is review-service's
decision, which crosses as its own status.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import (
    DismissFindingResponse,
    FindingDismissal,
    RestoreFindingResponse,
    Severity,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import router as review_router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

_PROJECT = "11111111-2222-3333-4444-555555555555"
_FP = "3f" * 32
_URL = f"/api/v1/projects/{_PROJECT}/repos/repo-1/branches/feat/x/dismissals"
_ONE = f"{_URL}/{_FP}"

_STORED = FindingDismissal(
    fingerprint=_FP, dismissed_by="caller-1", dismissed_by_name="dev@example.com",
    dismissed_at="2026-09-24T10:00:00Z", title="Shell command built from input",
    category="correctness", severity=Severity.HIGH, file_path="export_report.py", line=8,
)


def _review(*, dismiss: object = None, restore: object = None) -> MagicMock:
    review = MagicMock()
    for name, answer, default in (
        ("dismiss_finding", dismiss, DismissFindingResponse(dismissal=_STORED)),
        ("restore_finding", restore, RestoreFindingResponse(removed=1)),
    ):
        answer = default if answer is None else answer
        if isinstance(answer, BaseException):
            setattr(review, name, AsyncMock(side_effect=answer))
        else:
            setattr(review, name, AsyncMock(return_value=answer))
    return review


def _app(review: MagicMock) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review = review
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_email = "dev@example.com"
        return await call_next(request)

    app.include_router(review_router)
    # Rights are answered separately, unmocked, below. Keyed on the dependency
    # object so a renamed gate fails loudly instead of quietly overriding nothing.
    app.dependency_overrides[review_module._dismiss.dependency] = lambda: None  # noqa: SLF001
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


@pytest.mark.asyncio
async def test_the_mark_is_signed_by_the_caller_and_addresses_the_line() -> None:
    review = _review()
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json={"fingerprint": _FP})

    assert resp.status_code == 200
    sent = review.dismiss_finding.await_args.args[0]
    assert (sent.project_id, sent.repo_id, sent.branch, sent.fingerprint) == (
        _PROJECT, "repo-1", "feat/x", _FP,
    )
    assert (sent.user_id, sent.user_name) == ("caller-1", "dev@example.com")
    assert resp.json() == {
        "fingerprint": _FP, "dismissed_by": "caller-1",
        "dismissed_by_name": "dev@example.com", "dismissed_at": "2026-09-24T10:00:00Z",
        "title": "Shell command built from input", "category": "correctness",
        "severity": "high", "file_path": "export_report.py", "line": 8,
    }


@pytest.mark.asyncio
async def test_a_body_cannot_sign_the_mark_with_another_name() -> None:
    review = _review()
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json={
            "fingerprint": _FP, "user_id": "someone-else", "user_name": "boss@example.com",
        })

    assert resp.status_code == 422
    review.dismiss_finding.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_finding_the_review_does_not_raise_is_404_with_the_reason() -> None:
    review = _review(dismiss=GRPCError(
        GRPCStatus.NOT_FOUND, "the current review of feat/x raises no finding x",
    ))
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json={"fingerprint": _FP})

    assert resp.status_code == 404
    assert "raises no finding" in resp.text


@pytest.mark.asyncio
async def test_an_unreachable_store_is_503_not_a_500() -> None:
    review = _review(dismiss=GRPCError(GRPCStatus.UNAVAILABLE, "graph-service is down"))
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json={"fingerprint": _FP})

    assert resp.status_code == 503
    assert "graph-service is down" in resp.text


@pytest.mark.asyncio
async def test_restore_addresses_the_mark_and_says_how_many_went() -> None:
    review = _review(restore=RestoreFindingResponse(removed=0))
    async with _client(_app(review)) as client:
        resp = await client.delete(_ONE)

    assert resp.status_code == 200
    assert resp.json() == {"removed": 0}
    sent = review.restore_finding.await_args.args[0]
    assert (sent.project_id, sent.repo_id, sent.branch, sent.fingerprint) == (
        _PROJECT, "repo-1", "feat/x", _FP,
    )


# --- the gate, unmocked ---------------------------------------------------------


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
    project = MagicMock(id=_PROJECT, owner_id="someone-else", company_id="co-1")
    pool.state.get_project = AsyncMock(return_value=MagicMock(project=project))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "caller-1"
        request.state.user_email = "dev@example.com"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(review_router)
    return app, checked


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["post", "delete"])
async def test_without_the_grant_nothing_is_marked_or_restored(
    monkeypatch: pytest.MonkeyPatch, method: str,
) -> None:
    review = _review()
    app, _ = _gated_app(review, monkeypatch, allowed=False)
    async with _client(app) as client:
        resp = await (
            client.post(_URL, json={"fingerprint": _FP}) if method == "post"
            else client.delete(_ONE)
        )

    assert resp.status_code == 403
    review.dismiss_finding.assert_not_awaited()
    review.restore_finding.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["post", "delete"])
async def test_the_gate_asks_for_dismiss_and_the_grant_lets_it_through(
    monkeypatch: pytest.MonkeyPatch, method: str,
) -> None:
    """The control for the refusal above, and the key the gate asks for."""
    review = _review()
    app, checked = _gated_app(review, monkeypatch, allowed=True)
    async with _client(app) as client:
        resp = await (
            client.post(_URL, json={"fingerprint": _FP}) if method == "post"
            else client.delete(_ONE)
        )

    assert resp.status_code == 200
    asked = {(c.get("feature"), c.get("action")) for c in checked}
    assert ("review", "dismiss") in asked, asked
    assert ("review", "publish") not in asked, asked
