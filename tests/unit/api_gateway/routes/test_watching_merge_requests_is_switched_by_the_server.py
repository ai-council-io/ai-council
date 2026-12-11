"""The hop that makes merge-request watching REACHABLE, and its two traps.

Step 6 built the state — a column, a proto field, a repository write, a servicer
handler — and until this route existed the capability was written rather than
shipped: the flag was there and nobody could turn it on. That is the shape this
project's own rule names as forbidden ("a capability must be reachable on the
configuration the product ships"), so the route and these tests are part of the
same piece of work as the column.

## The two things that are easy to get wrong here, and both are asserted

**1. The answer must come from the SERVER's stamp, not the request.** The moment
watching began IS the sweep's watermark — only merge requests opened after it are
considered — so a gateway that echoed `body.enabled` would report a window
defined by nobody. The discriminating input is a server that says "updated, but
the stamp is 0" while the request said `enabled=true`: an echo answers `true`,
a read answers `false`, and every other input scores them identically.

**2. The gate must actually run.** A route that forgot it would pass every
payload assertion below — the same shape that let a workspace card answer 200
and do nothing. So one test drives a gate that refuses and asserts the RPC was
never made: 403 alone would not distinguish a route that called state-service
first and threw the answer away.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_proto.ai_council.state.v1 import (
    SetProjectMrWatchResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import projects as projects_module
from api_gateway.routes.projects import router as projects_router
from fastapi import FastAPI, HTTPException, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

#: A real UUID: `enforce_uuid_path_params` runs app-wide and refuses anything
#: else before the handler is reached.
_PROJECT = "22222222-2222-2222-2222-222222222222"
_URL = f"/api/v1/projects/{_PROJECT}/mr-watch"

#: 2026-09-02T09:14:07+00:00 — a real instant, so the ISO rendering below is
#: checked against a value rather than against itself.
_STAMP = 1788340447


class _State:
    """A state-service stub. Answers with a real proto, or raises."""

    def __init__(self, answer: SetProjectMrWatchResponse | Exception) -> None:
        self._answer = answer
        self.requests: list[Any] = []

    async def set_project_mr_watch(self, request: Any) -> SetProjectMrWatchResponse:  # noqa: ANN401
        self.requests.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


class _Gate:
    """Stands in for the permission gate, recording which grant it was asked for.

    Records rather than merely allows: a gate asked to authorise the wrong thing is
    invisible to a test that only checks it was called. Since ADR-120 the grant is
    `review:edit` — configuring code review — where it used to be `settings:edit`.
    """

    def __init__(self, *, refuse: HTTPException | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self._refuse = refuse

    async def __call__(
        self, _request: Any, project_id: str, *, feature: str, action: str, **_: Any,  # noqa: ANN401
    ) -> ProtoProject:
        self.calls.append((project_id, feature, action))
        if self._refuse is not None:
            raise self._refuse
        return ProtoProject(id=project_id, name="watched")


def _app(state: _State, gate: _Gate, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """The router under the app-level dependencies production actually applies.

    `GLOBAL_DEPENDENCIES` rather than a bare `FastAPI()`: a bare test app once
    kept 829 gateway tests green while every WebSocket handshake in production
    failed, and it also lets a test drive requests the edge would have refused.
    """
    monkeypatch.setattr(projects_module, "enforce_project_permission", gate)
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.state = state
    app.state.grpc_pool = pool
    app.include_router(projects_router)
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://gw",
    )


# --- the capability itself ---------------------------------------------------


@pytest.mark.asyncio
async def test_switching_it_on_returns_the_moment_the_server_stamped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _State(SetProjectMrWatchResponse(updated=True, enabled_at=_STAMP))
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["enabled"] is True
    assert body["enabled_at"] == datetime.fromtimestamp(_STAMP, tz=UTC).isoformat()
    assert body["enabled_at"] != "", (
        "the stamp crossed as an empty string — the sweep's window would be "
        "unreadable by whoever asked for it"
    )
    (request,) = state.requests
    assert request.project_id == _PROJECT
    assert request.enabled is True


@pytest.mark.asyncio
async def test_switching_it_off_reports_no_moment_rather_than_the_epoch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`None`, never 1970. An epoch is a MOMENT, and a sweep reading it as its
    watermark would consider every merge request ever opened."""
    state = _State(SetProjectMrWatchResponse(updated=True, enabled_at=0))
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": False})

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["enabled"] is False
    assert body["enabled_at"] is None
    assert state.requests[0].enabled is False


@pytest.mark.asyncio
async def test_the_answer_is_read_from_the_stamp_and_not_echoed_from_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one input where an echo and a read give different answers.

    Every other case above scores them identically, so without this one the two
    designs are indistinguishable and the test suite would pass on a gateway
    that reports a window the server never opened.
    """
    state = _State(SetProjectMrWatchResponse(updated=True, enabled_at=0))
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.json()["enabled"] is False, (
        "the request was echoed back: the caller asked to switch watching on, "
        "the server recorded no moment, and the gateway reported it as on — a "
        "watch nothing is watching"
    )


# --- the gate ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_refused_caller_never_reaches_state_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """403 alone does not prove the gate ran BEFORE the write.

    A route that called state-service first and discarded the answer would also
    answer 403, having already switched watching on for a caller with no right
    to ask.
    """
    state = _State(SetProjectMrWatchResponse(updated=True, enabled_at=_STAMP))
    gate = _Gate(refuse=HTTPException(status_code=403, detail="nope"))
    async with _client(_app(state, gate, monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert state.requests == [], (
        "the write went out before the caller was authorised — the refusal is "
        "then a report about work already done"
    )


@pytest.mark.asyncio
async def test_the_gate_is_asked_about_this_project_and_says_what_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The action reaches the audit and the 403 text; a wrong one is invisible
    to a test that only checks the gate was called at all."""
    gate = _Gate()
    state = _State(SetProjectMrWatchResponse(updated=True, enabled_at=_STAMP))
    async with _client(_app(state, gate, monkeypatch)) as client:
        await client.put(_URL, json={"enabled": True})

    assert gate.calls == [(_PROJECT, "review", "edit")]


# --- failures a caller can act on --------------------------------------------


@pytest.mark.asyncio
async def test_a_project_deleted_underneath_the_gate_is_404_not_a_quiet_200(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """state-service answers a missing row with `updated=false`, not NOT_FOUND.

    Passing that through as 200 would tell the caller watching is on for a
    project that no longer exists.
    """
    state = _State(SetProjectMrWatchResponse(updated=False, enabled_at=0))
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert _PROJECT in response.json()["detail"]


@pytest.mark.asyncio
async def test_an_invalid_argument_carries_the_server_s_own_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The domain service knows what it refused and phrased it for a human; a
    route-side string throws that away."""
    state = _State(
        GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required"),
    )
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == "project_id is required"


@pytest.mark.asyncio
async def test_a_not_found_from_the_servicer_does_not_fall_through_to_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not raised today, and that is exactly why the branch is asserted.

    A servicer that starts raising it would otherwise land in the 500 below,
    telling the caller our server broke when the truth is their project id —
    and a 500 reads as "retry", which is how two dead projects got created the
    last time this class shipped.
    """
    state = _State(GRPCError(GRPCStatus.NOT_FOUND, "no such project"))
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert response.json()["detail"] == "no such project"


@pytest.mark.asyncio
async def test_an_unreachable_state_service_is_503_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _State(RuntimeError("state-service channel is closed"))
    async with _client(_app(state, _Gate(), monkeypatch)) as client:
        response = await client.put(_URL, json={"enabled": True})

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "channel is closed" in response.json()["detail"]


# --- the read-back hop -------------------------------------------------------


def test_the_moment_crosses_the_project_read_as_a_readable_instant() -> None:
    """Without this the switch is write-only: a UI could turn watching on and
    never show that it is on."""
    proto = ProtoProject(id=_PROJECT, name="watched", mr_watch_enabled_at=_STAMP)

    body = projects_module._project_to_response(proto)  # noqa: SLF001

    assert body["mr_watch_enabled_at"] == (
        datetime.fromtimestamp(_STAMP, tz=UTC).isoformat()
    )


def test_a_project_nobody_watches_reads_as_absence_not_as_1970() -> None:
    """The control. Without it the mapper could answer the epoch to everything
    and the assertion above would still pass."""
    proto = ProtoProject(id=_PROJECT, name="unwatched")

    assert projects_module._project_to_response(proto)["mr_watch_enabled_at"] is None  # noqa: SLF001
