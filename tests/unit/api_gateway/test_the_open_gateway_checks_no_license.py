"""The open gateway checks no license; what a paid build adds arrives through its extension (ADR-230).

`api_gateway.main.create_app` takes the extension the build ships —
`ai_council_shared.extensions.load_extension("api_gateway", GatewayExtension)` — and the contract's
own methods are the open gateway: no middleware, no route, no path open before sign-in, no refusal
of a company's work. These tests drive the real `create_app` and the real admission helper with
stand-in extensions, so each seam is seen to carry what an extension gives it.

What this does not cover: the paid extension itself (tested with it) and the
task socket, whose refusal is held in routes/test_task_ws.py.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway import main
from api_gateway.dependencies import admit_company_work
from api_gateway.extension import GatewayExtension
from api_gateway.middleware.auth import AuthMiddleware
from api_gateway.response_fidelity import _api_routes
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import Response

_PROBE = "/api/v1/extension-probe"


class _Marker(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        return await call_next(request)


class _Probe(GatewayExtension):
    """Adds a marker middleware and one route, and records the companies it is asked about."""

    def __init__(self, *, public: bool = False) -> None:
        self._public = public
        self.companies: list[str] = []

    def install(self, app: FastAPI) -> None:
        app.add_middleware(_Marker)

        @app.get(_PROBE)
        async def probe() -> dict[str, bool]:
            return {"probe": True}

    def public_paths(self) -> frozenset[str]:
        return frozenset({_PROBE}) if self._public else frozenset()

    async def admit_company_work(self, company_id: str) -> None:
        self.companies.append(company_id)


async def _get(app: FastAPI, path: str) -> int:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return (await client.get(path)).status_code


def test_the_gateway_takes_the_extension_the_build_ships(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped = _Probe()
    asked: list[tuple[str, type]] = []

    def _load(package: str, contract: type) -> Any:  # noqa: ANN401 — stands in for load_extension
        asked.append((package, contract))
        return shipped

    monkeypatch.setattr(main, "load_extension", _load)

    app = main.create_app()

    assert asked == [("api_gateway", GatewayExtension)]
    assert app.state.extension is shipped


def test_the_open_gateway_serves_no_license_route() -> None:
    paths = {route.path for route in _api_routes(main.create_app(GatewayExtension()))}

    assert "/api/v1/projects" in paths, "the walk found no API route — the check below would pass on nothing"
    assert not [path for path in paths if path.startswith("/api/v1/license")]


def test_the_extension_middleware_sits_inside_cors_and_outside_authentication() -> None:
    app = main.create_app(_Probe())

    order: list[object] = [entry.cls for entry in app.user_middleware]  # outermost first
    assert order.index(CORSMiddleware) < order.index(_Marker) < order.index(AuthMiddleware)


@pytest.mark.asyncio
async def test_a_path_the_extension_serves_before_sign_in_needs_no_token() -> None:
    assert await _get(main.create_app(_Probe(public=True)), _PROBE) == 200


@pytest.mark.asyncio
async def test_the_same_path_without_the_extension_naming_it_is_behind_authentication() -> None:
    """The control for the test above: the route alone does not make the path public."""
    assert await _get(main.create_app(_Probe(public=False)), _PROBE) != 200


def _request(extension: GatewayExtension, *, role: str = "user", company_id: str = "co-1") -> Any:  # noqa: ANN401
    state = SimpleNamespace(user_role=role, company_id=company_id, user_id="u-1")
    return SimpleNamespace(state=state, app=SimpleNamespace(state=SimpleNamespace(extension=extension)))


@pytest.mark.asyncio
async def test_the_extension_is_asked_about_the_callers_active_company() -> None:
    probe = _Probe()

    await admit_company_work(_request(probe))

    assert probe.companies == ["co-1"]


@pytest.mark.asyncio
async def test_a_platform_admin_and_a_caller_with_no_company_are_not_asked_about() -> None:
    probe = _Probe()

    await admit_company_work(_request(probe, role="admin"))
    await admit_company_work(_request(probe, company_id=""))

    assert probe.companies == []


@pytest.mark.asyncio
async def test_the_open_gateway_refuses_no_company_its_work() -> None:
    await admit_company_work(_request(GatewayExtension()))  # no raise
