"""A caller-fixable gRPC status must reach the client as itself, not as a blanket 500.

The structural gate (``test_no_route_buries_a_grpc_status_in_a_blanket_500``) proves the
SHAPE of every route's handlers. Shape is not behaviour: a branch can exist and map to
the wrong thing. These tests drive real routers over a real ``GRPCError`` and read the
status the caller actually receives.

The inputs are chosen so the broken version answers differently. Before this change:

* ``usages`` — every status fell to ``500 Internal server error``;
* ``conversations`` — a hand-written table named four statuses and sent the rest to 500,
  so ``ALREADY_EXISTS`` and ``PERMISSION_DENIED`` (both caller-fixable) were reported as
  "the server is broken", inviting a retry that cannot succeed.

Each test therefore carries its own positive control: a non-gRPC failure must STILL be a
500. Without it, a route that mapped everything to 4xx would pass, and the 500 branch —
which exists for genuinely unexpected faults — would be silently dead.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.routes.companies import router as companies_router
from api_gateway.routes.usages import router as usages_router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


def _make_app(router: object, grpc_pool: object, *, role: str = "admin") -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)  # type: ignore[arg-type]
    return app


@pytest.mark.parametrize(
    ("grpc_status", "expected_http", "expected_code"),
    [
        (GRPCStatus.NOT_FOUND, 404, "not_found"),
        (GRPCStatus.INVALID_ARGUMENT, 400, "bad_request"),
        (GRPCStatus.PERMISSION_DENIED, 403, "permission_denied"),
        (GRPCStatus.ALREADY_EXISTS, 409, "already_exists"),
        (GRPCStatus.FAILED_PRECONDITION, 409, "failed_precondition"),
        (GRPCStatus.RESOURCE_EXHAUSTED, 429, "rate_limited"),
        (GRPCStatus.DEADLINE_EXCEEDED, 504, "upstream_timeout"),
        (GRPCStatus.UNAVAILABLE, 503, "upstream_unavailable"),
    ],
)
@pytest.mark.asyncio
async def test_a_rolled_out_route_reports_the_upstream_status(
    grpc_status: GRPCStatus, expected_http: int, expected_code: str,
) -> None:
    """``usages`` was one of the 24 modules that buried every status in a 500."""
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.find_usages = AsyncMock(
        side_effect=GRPCError(grpc_status, "the server's own sentence"),
    )
    app = _make_app(usages_router, pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.get("/api/v1/projects/p1/usages/some.fqn")

    assert resp.status_code == expected_http
    body = resp.json()["detail"]
    assert body["error"] == expected_code
    # The domain wrote a sentence for a human; the boundary must not discard it.
    assert body["message"] == "the server's own sentence"


@pytest.mark.asyncio
async def test_a_non_grpc_fault_is_still_a_500() -> None:
    """Positive control, and it is load-bearing.

    The 500 branch exists for faults nobody anticipated. If mapping had swallowed it
    too, every test above would still pass while the gateway lost its only signal that
    a mapping is missing.
    """
    pool = MagicMock()
    pool.graph = AsyncMock()
    pool.graph.find_usages = AsyncMock(side_effect=TypeError("a genuine bug"))
    app = _make_app(usages_router, pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://t",
    ) as client:
        resp = await client.get("/api/v1/projects/p1/usages/some.fqn")

    assert resp.status_code == 500
    assert resp.json()["detail"] == "Internal server error"


@pytest.mark.parametrize(
    ("grpc_status", "expected_http"),
    [
        # The four the deleted table already knew.
        (GRPCStatus.INVALID_ARGUMENT, 400),
        (GRPCStatus.NOT_FOUND, 404),
        (GRPCStatus.FAILED_PRECONDITION, 409),
        (GRPCStatus.UNAVAILABLE, 503),
        # The two it did not — each was a 500 before consolidation.
        (GRPCStatus.ALREADY_EXISTS, 409),
        (GRPCStatus.PERMISSION_DENIED, 403),
    ],
)
def test_conversations_uses_the_one_table(
    grpc_status: GRPCStatus, expected_http: int,
) -> None:
    """The second status table is gone; the remaining shim maps via the shared one."""
    from api_gateway.routes.conversations import _translate_grpc_error

    exc = _translate_grpc_error(GRPCError(grpc_status, "collision explained here"))
    assert exc.status_code == expected_http


def test_conversations_detail_stays_a_plain_string() -> None:
    """``ShareDialog.tsx`` renders ``resp.data.detail`` verbatim in a toast.

    Handing it the structured ``{"error", "message"}`` body would print
    ``[object Object]`` to the user, so the detail SHAPE is a contract even though the
    status table is now shared. This is the assertion that stops a future tidy-up from
    collapsing the two renderings into one.
    """
    from api_gateway.routes.conversations import _translate_grpc_error

    exc = _translate_grpc_error(
        GRPCError(GRPCStatus.FAILED_PRECONDITION, "Wait for the AI response to finish."),
    )
    assert isinstance(exc.detail, str)
    assert exc.detail == "Wait for the AI response to finish."


@pytest.mark.parametrize(
    ("translator", "grpc_status", "expected_http"),
    [
        # Settings and credentials: FAILED_PRECONDITION keeps its 412 ("configure it first")…
        ("system_config:_map_grpc_to_http", GRPCStatus.FAILED_PRECONDITION, 412),
        ("ticket_credentials:_map_grpc_to_http", GRPCStatus.FAILED_PRECONDITION, 412),
        # …and the statuses the private tables did not name no longer fall to 500.
        ("system_config:_map_grpc_to_http", GRPCStatus.PERMISSION_DENIED, 403),
        ("forge_credentials:_map_grpc_to_http", GRPCStatus.NOT_FOUND, 404),
        ("forge_oauth:_translate_grpc_error", GRPCStatus.FAILED_PRECONDITION, 412),
        ("forge_oauth:_translate_grpc_error", GRPCStatus.PERMISSION_DENIED, 403),
        # Administration: the policy refusals keep their 403 / 402 (LICENCE_AND_POLICY_STATUSES).
        ("admin_roles:_http", GRPCStatus.FAILED_PRECONDITION, 403),
        ("admin_roles:_http", GRPCStatus.RESOURCE_EXHAUSTED, 402),
        ("admin_companies:_http", GRPCStatus.PERMISSION_DENIED, 403),
        # Tasks: the dev-server race stays a 409; a refusal is a 403, not a 500.
        ("tasks:_translate_grpc_error", GRPCStatus.FAILED_PRECONDITION, 409),
        ("tasks:_translate_grpc_error", GRPCStatus.PERMISSION_DENIED, 403),
    ],
)
def test_every_route_family_answers_from_the_one_table(
    translator: str, grpc_status: GRPCStatus, expected_http: int,
) -> None:
    """ADR-122: ten private tables became delegates to one, each naming only what a status
    means on ITS routes. Before, each sent every status it did not name to 500."""
    import importlib

    module_name, fn_name = translator.split(":")
    translate = getattr(importlib.import_module(f"api_gateway.routes.{module_name}"), fn_name)
    answer = translate(GRPCError(grpc_status, "the server's own sentence"))
    assert answer.status_code == expected_http
    assert answer.detail == "the server's own sentence"


def test_a_forge_reauth_marker_is_still_the_routes_own_409() -> None:
    """The one decision the forge routes keep: a dead refresh token is a structured 409 the
    UI turns into a "reconnect" button, not the table's FAILED_PRECONDITION."""
    from api_gateway.routes.forge_oauth import _translate_grpc_error

    answer = _translate_grpc_error(
        GRPCError(GRPCStatus.FAILED_PRECONDITION, "forge_reauth_required:gitlab:token expired"),
    )
    assert answer.status_code == 409
    assert answer.detail == {
        "error_code": "forge_reauth_required", "provider": "gitlab", "message": "token expired",
    }


@pytest.mark.parametrize(
    ("grpc_status", "expected_http", "expected_detail"),
    [
        (GRPCStatus.NOT_FOUND, 404, "Project not found: p1"),
        (GRPCStatus.FAILED_PRECONDITION, 412, "the server's own sentence"),
        (GRPCStatus.PERMISSION_DENIED, 403, "the server's own sentence"),
    ],
)
def test_a_deployment_secret_refusal_is_no_longer_an_opaque_500(
    grpc_status: GRPCStatus, expected_http: int, expected_detail: str,
) -> None:
    from api_gateway.routes.projects import _deployment_grpc_error

    answer = _deployment_grpc_error(GRPCError(grpc_status, "the server's own sentence"), "p1")
    assert (answer.status_code, answer.detail) == (expected_http, expected_detail)


@pytest.mark.parametrize(
    ("failure", "expected_http", "expected_detail"),
    [
        # What the server decided reaches the caller as itself; both were 503 before.
        (GRPCError(GRPCStatus.PERMISSION_DENIED, "the server's own sentence"), 403, "the server's own sentence"),
        (GRPCError(GRPCStatus.NOT_FOUND, "the server's own sentence"), 404, "the server's own sentence"),
        # A call the breaker refused is still "not now", with the route's sentence.
        (UpstreamUnavailableError("authz", "ListCompaniesForUser"), 503, "Authorization service unavailable"),
    ],
)
@pytest.mark.asyncio
async def test_a_company_route_tells_a_refusal_from_an_outage(
    failure: Exception, expected_http: int, expected_detail: str,
) -> None:
    """``companies.py`` caught ``(RuntimeError, GRPCError)`` in one clause and answered 503 to
    both, so a refusal read as an outage and invited a retry that could not succeed. The two
    are separate clauses now (ADR-122): the status through the table, the breaker as before."""
    pool = MagicMock()
    pool.authz = AsyncMock()
    pool.authz.list_companies_for_user = AsyncMock(side_effect=failure)
    app = _make_app(companies_router, pool, role="user")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.get("/api/v1/companies")

    assert (resp.status_code, resp.json()["detail"]) == (expected_http, expected_detail)
