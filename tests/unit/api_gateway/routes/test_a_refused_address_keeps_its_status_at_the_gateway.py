"""The two halves of a rejected base_url must stay apart at the last hop.

ticketing-service learned on 2026-09-10 to tell a REFUSED address from a resolver
that did not ANSWER, because they ask the operator for opposite things. That
distinction is worth nothing if the gateway flattens both into one status on the
way to the browser — which is what happened before the fix, when neither existed
as a `GRPCError` at all and both arrived as 500 "Internal Server Error".

This file pins the hop the person actually reads: the «Test connection» button on
Settings → Ticket sources.

    FAILED_PRECONDITION  -> 412   the address is refused; the caller fixes it
    UNAVAILABLE          -> 503   our resolver is down; the caller waits

and in both cases the guard's own sentence survives as `detail`. The sentence is
the load-bearing part: it names the host, what it resolved to, and the env var
that would permit it, and a route-side string would throw all of that away.

## What this file does NOT prove

It drives the route against a double of the ticketing stub, so it says nothing
about whether ticketing-service really raises these statuses. That is pinned one
layer down by
`tests/unit/test_ticketing_service/test_a_refused_address_reaches_the_operator.py`,
and was read off a real gRPC wire in the deployed container the same day.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import ticket_credentials as module
from api_gateway.routes.ticket_credentials import router as ticketing_router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

_URL = "/api/v1/auth/ticketing/redmine/credentials/test"

_REFUSED = (
    "'neo4j' resolves to 172.30.1.24, an internal address, and the server does "
    "not fetch internal addresses by default. If this host is genuinely yours "
    "(an on-prem forge, for example), add it or its range to "
    "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"
)
_UNRESOLVED = (
    "could not resolve 'redmine.example.net' right now ([Errno -3] Try again). This is a "
    "TEMPORARY name-resolution failure: the resolver did not answer, which says "
    "nothing about the address itself."
)


def _app(outcome: object) -> FastAPI:
    """The router under the app-level dependencies production applies.

    `GLOBAL_DEPENDENCIES` rather than a bare `FastAPI()`: a bare test app once
    kept 829 gateway tests green while every WebSocket handshake in production
    failed.
    """
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    ticketing = MagicMock()
    if isinstance(outcome, BaseException):
        ticketing.test_connection = AsyncMock(side_effect=outcome)
    else:
        ticketing.test_connection = AsyncMock(return_value=outcome)
    pool = MagicMock()
    pool.ticketing = ticketing
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "operator-1"
        return await call_next(request)

    app.include_router(ticketing_router)
    # Keyed on the dependency object so a renamed gate fails loudly instead of
    # quietly overriding nothing. Rights are not what this file asks about.
    app.dependency_overrides[module._view.dependency] = lambda: None  # noqa: SLF001
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


@pytest.mark.asyncio
async def test_a_refused_address_is_the_callers_to_fix() -> None:
    """412, not 500 — and the sentence that says what to change survives."""
    app = _app(GRPCError(GRPCStatus.FAILED_PRECONDITION, _REFUSED))
    async with _client(app) as client:
        resp = await client.post(_URL)

    assert resp.status_code == 412, (
        f"a refused address answered {resp.status_code}; anything in the 5xx "
        "range reads as 'the server is broken' and invites a retry that cannot "
        "succeed"
    )
    assert "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL" in resp.json()["detail"], (
        "the guard's sentence did not survive the hop, so the operator is told "
        f"something failed and not what to do: {resp.json()['detail']!r}"
    )


@pytest.mark.asyncio
async def test_a_resolver_outage_is_ours_and_says_so() -> None:
    """The discriminating case.

    If both mapped to 412 the operator would be sent to edit a correct URL — the
    precise failure this whole change exists to stop, reappearing one hop further
    along.
    """
    app = _app(GRPCError(GRPCStatus.UNAVAILABLE, _UNRESOLVED))
    async with _client(app) as client:
        resp = await client.post(_URL)

    assert resp.status_code == 503, (
        f"a temporary resolver outage answered {resp.status_code}; 412 would "
        "tell the caller their configuration is wrong when it is not"
    )
    detail = resp.json()["detail"]
    assert "TEMPORARY" in detail and "redmine.example.net" in detail


@pytest.mark.asyncio
async def test_a_healthy_probe_is_untouched() -> None:
    """The control: the status vocabulary still passes straight through.

    Without it, "map every GRPCError to something" could not be told apart from a
    route that had started failing on the happy path.
    """
    status_message = MagicMock()
    status_message.status = "OK"
    status_message.operational = True
    status_message.message = "Council can reach your Redmine"
    app = _app(MagicMock(status=status_message))

    async with _client(app) as client:
        resp = await client.post(_URL)

    assert resp.status_code == 200
    assert resp.json() == {
        "status": "OK",
        "operational": True,
        "message": "Council can reach your Redmine",
    }
