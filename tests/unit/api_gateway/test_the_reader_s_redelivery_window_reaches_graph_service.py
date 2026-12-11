"""The reader's redelivery window crosses the gateway untouched (ADR-157).

The hook sends the person's ``knowledge_redelivery_minutes`` setting as ``redelivery_window_minutes``;
graph-service decides what to withhold with it. The gateway's only duty is the hop: forward the value
as sent, forward NOTHING when nothing was sent (absent means the installation's window there, and a
0 would mean "never withhold"), and refuse a value outside the bounds every other hop uses.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_shared.knowledge_redelivery import REDELIVERY_WINDOW_MAX_MINUTES
from api_gateway.routes import conventions
from api_gateway.routes.conventions import get_context_for_path, router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

PROJECT = "a1000000-0000-4000-8000-000000000001"


class _FakeState:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


def _pool(asked: list[Any]) -> _FakeState:
    async def _context(req: object) -> _FakeState:
        asked.append(req)
        return _FakeState(json_payload=json.dumps({}))

    async def _record(_req: object) -> None:
        return None

    return _FakeState(
        telemetry=_FakeState(record_client_hook_event=_record),
        graph=_FakeState(get_context_for_path=_context),
    )


async def _forwarded(window: int | None = None) -> Any:  # noqa: ANN401
    asked: list[Any] = []
    app = _FakeState(state=_FakeState(grpc_pool=_pool(asked)))
    request = Request({"type": "http", "method": "GET", "headers": [], "app": app,
                       "state": {"user_id": "u1"}})
    await get_context_for_path(
        request, PROJECT, path="a.py", session_id="s1", redelivery_window_minutes=window,
    )
    assert len(asked) == 1
    return asked[0]


@pytest.mark.asyncio
async def test_the_window_the_reader_sends_is_forwarded() -> None:
    forwarded = await _forwarded(60)

    assert forwarded.redelivery_window_minutes == 60


@pytest.mark.asyncio
async def test_zero_is_forwarded_as_zero() -> None:
    forwarded = await _forwarded(0)

    assert forwarded.redelivery_window_minutes == 0


@pytest.mark.asyncio
async def test_no_window_forwards_no_window() -> None:
    """The control, and every hook installed before the parameter existed."""
    forwarded = await _forwarded()

    assert forwarded.redelivery_window_minutes is None, (
        "the gateway invented a window the reader never sent — graph-service would use it "
        "instead of the installation's"
    )


async def _get(query: str) -> int:
    asked: list[Any] = []
    app = FastAPI()
    app.state.grpc_pool = _pool(asked)

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        return await call_next(request)

    # The route's permission gate is its own subject elsewhere; here only the parameter is.
    app.dependency_overrides[conventions._view.dependency] = lambda: None  # noqa: SLF001
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/projects/{PROJECT}/context-for-path?path=a.py&{query}")
    return response.status_code


@pytest.mark.parametrize("window", [-1, REDELIVERY_WINDOW_MAX_MINUTES + 1])
@pytest.mark.asyncio
async def test_a_window_outside_the_bounds_is_refused(window: int) -> None:
    assert await _get(f"redelivery_window_minutes={window}") == 422


@pytest.mark.parametrize("window", [0, REDELIVERY_WINDOW_MAX_MINUTES])
@pytest.mark.asyncio
async def test_the_bounds_themselves_are_accepted(window: int) -> None:
    """The control: without it a route that refused EVERY window would pass the test above."""
    assert await _get(f"redelivery_window_minutes={window}") == 200
