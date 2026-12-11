"""The review queue survives the gateway: every field review-service sets, with its value.

`GET /review-queue` had no test at all until ADR-162 added `dismissed_count` to its
rows — so a field the schema did not declare, or the route did not assign, would have
been dropped with no error. The expectation is DERIVED from the producer: review-
service's real `_queue_to_proto` builds the answer, and every field it set on a row
must arrive with that value. A list of expected fields typed here would be typed by
whoever forgot one, and would forget the same one.
"""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.review.v1 import ListReviewedLinesResponse
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import review as review_module
from api_gateway.routes.review import ReviewedLineSchema
from api_gateway.routes.review import router as review_router
from betterproto import Casing
from betterproto.casing import snake_case
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from review_service.domain.reconcile import Coverage
from review_service.domain.state import ReviewedLine, listed
from review_service.servicer import _queue_to_proto

#: betterproto's `Casing` members are plain functions, so pyright cannot type
#: `Casing.SNAKE`; the other gateway gate names the function directly the same way.
_SNAKE = cast("Casing", snake_case)

_PROJECT = "11111111-1111-1111-1111-111111111111"
_URL = f"/api/v1/projects/{_PROJECT}/review-queue"


def _line(**overrides: Any) -> ReviewedLine:
    values: dict[str, Any] = {
        "repo_id": "repo-1", "branch": "feat/x",
        "coverage": Coverage(
            selected=3, reused=0, checked=3, failed=0, waived=0, verdict="covered",
            reasons={}, reviewed_sha="675321f0c1", reviewer_model="claude-opus-5",
        ),
        "finding_count": 2, "by_severity": {"high": 1, "medium": 1},
        "updated_at": "2026-09-24T10:00:00Z",
        # Findings a person marked "not an issue" (ADR-162), counted apart from the grade.
        "dismissed_count": 1,
    }
    values.update(overrides)
    return ReviewedLine(**values)


def _answer() -> ListReviewedLinesResponse:
    return _queue_to_proto(listed((_line(),), 12))


def _app(response: ListReviewedLinesResponse) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.review.list_reviewed_lines = AsyncMock(return_value=response)
    app.state.grpc_pool = pool
    app.include_router(review_router)
    app.dependency_overrides[review_module._view.dependency] = lambda: None  # noqa: SLF001
    return app


@pytest.mark.asyncio
async def test_every_row_field_the_producer_sets_arrives_with_its_value() -> None:
    proto = _answer()
    sent = proto.to_dict(casing=_SNAKE, include_default_values=True)["lines"][0]
    moved = proto.to_dict(casing=_SNAKE)["lines"][0]

    async with AsyncClient(transport=ASGITransport(app=_app(proto)), base_url="http://gw") as client:
        body = (await client.get(_URL)).json()

    arrived = body["lines"][0]
    undeclared = set(moved) - set(ReviewedLineSchema.model_fields)
    assert not undeclared, f"the queue row drops {sorted(undeclared)} in silence"
    compared = 0
    for key in moved:
        if key == "coverage":
            continue  # its own gate: test_a_review_state_survives_the_gateway
        assert arrived[key] == sent[key], f"{key!r} arrives as {arrived[key]!r}, not {sent[key]!r}"
        compared += 1
    # The control: the walk read the producer, including the ADR-162 count.
    assert "dismissed_count" in moved and compared >= 5, moved
    assert body["lines_total"] == 12


@pytest.mark.asyncio
async def test_a_line_with_no_marks_says_zero_not_absent() -> None:
    proto = _queue_to_proto(listed((_line(dismissed_count=0),), 1))

    async with AsyncClient(transport=ASGITransport(app=_app(proto)), base_url="http://gw") as client:
        body = (await client.get(_URL)).json()

    assert body["lines"][0]["dismissed_count"] == 0
