"""What the reader holds crosses the gateway as the hook wrote it (KC-0.1).

The hook sends the entries it showed the reader whole as ``held=<key>.<age>_<key>.<age>…`` — every
character unreserved, so nothing on the road re-encodes or cuts it. The gateway's only duty is the
hop: turn each item into a ``HeldKnowledge`` and forward them in order. Judging the keys, the cap
and the window is graph-service's (``graph_service.domain.redelivery.held_within``) — a thin proxy
translates, it does not decide.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from api_gateway.routes import conventions
from api_gateway.routes.conventions import get_context_for_path, router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.requests import Request

PROJECT = "a1000000-0000-4000-8000-000000000001"
K1 = "0123456789abcdef"
K2 = "fedcba9876543210"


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


async def _forwarded(held: str) -> list[tuple[str, int]]:
    asked: list[Any] = []
    app = _FakeState(state=_FakeState(grpc_pool=_pool(asked)))
    request = Request({"type": "http", "method": "GET", "headers": [], "app": app,
                       "state": {"user_id": "u1"}})
    await get_context_for_path(request, PROJECT, path="a.py", session_id="s1", held=held)
    assert len(asked) == 1
    return [(h.key, h.age_minutes) for h in asked[0].held]


@pytest.mark.asyncio
async def test_each_item_is_forwarded_in_order() -> None:
    assert await _forwarded(f"{K1}.3_{K2}.47") == [(K1, 3), (K2, 47)]


@pytest.mark.asyncio
async def test_nothing_held_forwards_nothing() -> None:
    """The control, and every hook installed before the parameter existed."""
    assert await _forwarded("") == []


@pytest.mark.asyncio
async def test_an_item_that_is_not_key_dot_age_is_dropped() -> None:
    """Dropped, not guessed at: an item read loosely could name an entry the reader never saw,
    and a dropped one only costs a repeat. The key itself is judged downstream."""
    assert await _forwarded(f"{K1}_{K2}.x_.5_{K1}.-1_{K1}.²_{K1}.9999999999_{K2}.12_") == [(K2, 12)]


async def _get(query: str) -> tuple[int, list[Any]]:
    asked: list[Any] = []
    app = FastAPI()
    app.state.grpc_pool = _pool(asked)

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        return await call_next(request)

    app.dependency_overrides[conventions._view.dependency] = lambda: None  # noqa: SLF001
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/projects/{PROJECT}/context-for-path?path=a.py&{query}")
    return response.status_code, asked


@pytest.mark.asyncio
async def test_the_parameter_reaches_the_route_over_http() -> None:
    """Declared on the route, so FastAPI hands it over rather than dropping an unknown key."""
    status, asked = await _get(f"held={K1}.3_{K2}.47")

    assert status == 200
    assert [(h.key, h.age_minutes) for h in asked[0].held] == [(K1, 3), (K2, 47)]
