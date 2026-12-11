"""A query parameter no route declares must be refused, not ignored.

## The defect

FastAPI ignores undeclared query parameters — a framework DEFAULT, so it is written at no
call site and no sweep over the routes can see it. Measured live 2026-09-10 by a peer session
against `GET /api/v1/projects/{id}/knowledge`:

    ?word=run-id           -> total 1384   the WHOLE base
    ?search=run-id         -> total 1384
    ?content_match=run-id  -> total 1384
    ?name_match=run-id     -> 0            <- the real parameter, and the control

Three invented names, three full result sets. The caller cannot tell "my filter matched
everything" from "my filter does not exist and was dropped" — and the second reads like a
successful broad query. That peer took three attempts before the coincidence of 1384 with the
unfiltered total gave it away, and they were deliberately hunting for defects at the time.

## Why a global dependency rather than a middleware

Routing has already happened by the time dependencies run, so `conn.scope["route"]` names the
matched route and its declared parameters can be read off it. A middleware runs BEFORE routing
and would have to re-implement matching — and `app.routes` loses three quarters of the
population behind `_IncludedRouter` wrappers, measured in
`knowledge/note/b33bfaf94cd941d5a00dbc26f23c69c1`.

`enforce_uuid_path_params` is the precedent: same shape, same list, same reason.
"""
from __future__ import annotations

from typing import Annotated

from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.strict_query import (
    allow_unknown_query_params,
    reject_unknown_query_params,
)
from fastapi import Depends, FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel


def _app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(reject_unknown_query_params)])

    @app.get("/things")
    async def things(name_match: str = "", limit: int = 20) -> dict[str, object]:
        return {"name_match": name_match, "limit": limit}

    @app.get("/plain")
    async def plain() -> dict[str, str]:
        return {"ok": "yes"}

    return app


class TestItRefusesWhatNobodyDeclared:
    def test_an_invented_filter_is_named_in_the_refusal(self) -> None:
        client = TestClient(_app())
        answer = client.get("/things", params={"word": "run-id"})
        assert answer.status_code == 400
        assert "word" in answer.text, (
            "the refusal must NAME the parameter — a caller who mistyped a filter learns "
            "nothing from a bare 400, which is the same silence one step louder"
        )

    def test_a_route_declaring_none_still_refuses(self) -> None:
        client = TestClient(_app())
        assert client.get("/plain", params={"anything": "1"}).status_code == 400

    def test_several_unknown_names_are_all_named(self) -> None:
        client = TestClient(_app())
        answer = client.get("/things", params={"word": "a", "search": "b"})
        assert answer.status_code == 400
        assert "word" in answer.text
        assert "search" in answer.text


class TestItLetsRealCallsThrough:
    """The controls. Without them a dependency that refused everything would pass above."""

    def test_a_declared_parameter_is_accepted(self) -> None:
        client = TestClient(_app())
        answer = client.get("/things", params={"name_match": "budget", "limit": "5"})
        assert answer.status_code == 200
        assert answer.json() == {"name_match": "budget", "limit": 5}

    def test_no_parameters_at_all_is_accepted(self) -> None:
        client = TestClient(_app())
        assert client.get("/things").status_code == 200
        assert client.get("/plain").status_code == 200


def test_the_real_gateway_installs_it() -> None:
    """Read off the app's own dependency list rather than restated here.

    A mechanism that works in this file's toy app and is not wired into the product is the
    third honest shape of the reachability convention — "not built" — wearing a green suite.
    """
    installed = [
        getattr(dep, "dependency", None) for dep in GLOBAL_DEPENDENCIES
    ]
    assert reject_unknown_query_params in installed, (
        "the guard is not among the gateway's global dependencies, so no real route is "
        "protected by it"
    )


class TestTheOptOut:
    """A route whose query string is written by a server we do not control.

    The guard is a global dependency, so it reaches routes whose callers are not ours: the
    OAuth callbacks are landing points for a redirect Google and the forge compose. Both send
    parameters neither handler declares, and both handlers promise that EVERY exit is a 302
    into the UI — so a 400 there would break the connect flow twice over.
    """

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI(dependencies=[Depends(reject_unknown_query_params)])

        @app.get("/callback", dependencies=[Depends(allow_unknown_query_params)])
        async def callback(code: str = "") -> dict[str, str]:
            return {"code": code}

        @app.get("/not-a-callback")
        async def not_a_callback(code: str = "") -> dict[str, str]:
            return {"code": code}

        return app

    def test_a_marked_route_accepts_what_the_provider_added(self) -> None:
        client = TestClient(self._app())
        answer = client.get(
            "/callback", params={"code": "abc", "scope": "drive", "authuser": "0"},
        )
        assert answer.status_code == 200
        assert answer.json() == {"code": "abc"}

    def test_the_control_without_the_marker_still_refuses(self) -> None:
        """Same request, same parameters, one route. The marker is what differs."""
        client = TestClient(self._app())
        answer = client.get(
            "/not-a-callback", params={"code": "abc", "scope": "drive", "authuser": "0"},
        )
        assert answer.status_code == 400
        assert "scope" in answer.text
        assert "authuser" in answer.text


def exempt_paths(app: FastAPI) -> list[str]:
    """The paths of ``app`` that carry the opt-out, walked through every included router.

    `_api_routes` is borrowed from `response_fidelity` rather than re-walked here: since
    FastAPI 0.141 an included router hides behind a `_IncludedRouter`, so a naive pass over
    `app.routes` finds the docs endpoints and nothing else — and would report an empty exempt
    set, which reads exactly like "nothing is exempt".
    """
    from api_gateway.response_fidelity import _api_routes
    from api_gateway.strict_query import _exempt

    routes = list(_api_routes(app))
    assert len(routes) > 150, (
        f"only {len(routes)} routes discovered — the walk lost the included routers, so an "
        "empty exempt set would prove nothing"
    )
    return sorted({route.path for route in routes if _exempt(route.dependant)})


def assert_the_exemption_is_load_bearing(app: FastAPI, path: str, query: bytes, would_refuse: list[str]) -> None:
    """Drive the guard against the REAL route ``path`` with the query string its provider sends.

    The first assertion is the proof that the exemption is needed: the provider sends
    ``would_refuse``, which the route does not declare. The guard's call is the fix: the
    exemption is what keeps it from raising. If the list comes back empty the exemption has
    stopped being load-bearing and this check no longer discriminates.

    The app is not driven through `TestClient` for this: an extension's middleware runs before
    routing (a license gate answered 503 to every path, measured), so the request might never
    reach a dependency. Calling the dependency against the route's own dependant is the same
    code on the same data, one hop closer in.
    """
    from api_gateway.response_fidelity import _api_routes
    from api_gateway.strict_query import _declared
    from starlette.requests import HTTPConnection

    route = {route.path: route for route in _api_routes(app)}[path]
    conn = HTTPConnection({"type": "http", "route": route, "query_string": query, "headers": []})
    undeclared = sorted(set(conn.query_params) - _declared(route.dependant))
    assert undeclared == would_refuse, (
        f"{path}: the provider parameters this route does not declare changed to {undeclared}"
    )
    reject_unknown_query_params(conn)


def test_exactly_one_real_route_of_the_open_gateway_is_exempt() -> None:
    """Derived from the built app, not restated — a second exemption fails the build.

    The opt-out silences the only instrument that reports an undeclared parameter, so the set
    of routes carrying it is a decision the project makes once, not a list that grows quietly.
    Its member is a redirect landing point whose query string a provider writes; anything else
    appearing here is an internal caller being silenced, which is the defect the guard exists
    to surface. Measured 2026-09-10: 270 routes reached through the walk, of which 2 were
    exempt; the Google callback left the open gateway with the document sources (OC-5.5) and
    is held by the paid gateway's own test.
    """
    from api_gateway.main import create_app

    assert exempt_paths(create_app()) == ["/api/v1/auth/forge/{provider}/callback"]


def test_the_exemption_is_load_bearing_on_the_real_callback() -> None:
    """The forge callback, with the query string a GitHub App's setup sends — measured 2026-09-10:
    the route would refuse ``setup_action``. A 400 there answers a browser-followed redirect with
    JSON, which the handler's docstring forbids outright; remove the marker and this goes red.
    """
    from api_gateway.main import create_app

    assert_the_exemption_is_load_bearing(
        create_app(),
        "/api/v1/auth/forge/{provider}/callback",
        b"state=x&code=y&installation_id=1&setup_action=install",
        ["setup_action"],
    )


class _Page(BaseModel):
    """At module level: FastAPI resolves the route's string annotation against the module's globals,
    and a model defined inside the app factory would stay an unresolved forward reference."""

    kind: str
    offset: int = 0


class TestAQueryModel:
    """A route may declare its query as ONE pydantic model (`Annotated[Model, Query()]`, FastAPI
    0.115+): FastAPI then reads the model's FIELDS from the query string, and `dependant.query_params`
    holds the model under the parameter's own name. Read off the top level only, the guard refused
    every real name the route reads — found 2026-11-17 on `GET /projects/{id}/problems-by-kind`
    (`unknown query parameter(s): branch, kind, limit, offset, repo`), a false rejection, which is
    worse than the silence the guard exists to fix: it breaks working callers."""

    @staticmethod
    def _app() -> FastAPI:
        app = FastAPI(dependencies=[Depends(reject_unknown_query_params)])

        @app.get("/page")
        async def page(query: Annotated[_Page, Query()]) -> dict[str, object]:
            return {"kind": query.kind, "offset": query.offset}

        return app

    def test_the_models_fields_are_accepted(self) -> None:
        answer = TestClient(self._app()).get("/page", params={"kind": "k", "offset": "5"})
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"kind": "k", "offset": 5}

    def test_a_name_the_model_does_not_declare_is_still_refused(self) -> None:
        """The control: reading the model must not open the guard to everything."""
        answer = TestClient(self._app()).get("/page", params={"kind": "k", "word": "x"})
        assert answer.status_code == 400
        assert "word" in answer.text


def _names_fastapi_reads(dependant: object) -> set[str]:
    """Every query name FastAPI itself reads for this route, its sub-dependencies included.

    Taken from FastAPI's own flattening (`_get_flat_fields_from_params` — the reader the request
    parser uses), so the guard is judged against the framework rather than against a copy of the
    guard's own rule.
    """
    from fastapi.dependencies.utils import _get_flat_fields_from_params

    names = {field.alias for field in _get_flat_fields_from_params(dependant.query_params)}  # type: ignore[attr-defined]
    for sub in dependant.dependencies:  # type: ignore[attr-defined]
        names |= _names_fastapi_reads(sub)
    return names


def test_every_name_a_real_route_reads_is_one_the_guard_declares() -> None:
    """Derived over the built app: whatever FastAPI reads from a route's query string, the guard
    lets through. A route shape the guard cannot read — a query model, or the next one — fails here
    by its path instead of answering 400 to every caller in production."""
    from api_gateway.main import create_app
    from api_gateway.response_fidelity import _api_routes
    from api_gateway.strict_query import _declared

    routes = list(_api_routes(create_app()))
    assert len(routes) > 150, f"only {len(routes)} routes discovered — the walk lost the routers"
    flattened = [
        route.path for route in routes
        if _names_fastapi_reads(route.dependant) != {p.alias for p in route.dependant.query_params}
    ]
    assert flattened, (
        "no real route declares its query as a model — the population this test exists for is empty, "
        "and a green result would say nothing about it"
    )
    missed = {
        route.path: names
        for route in routes
        if (names := sorted(_names_fastapi_reads(route.dependant) - _declared(route.dependant)))
    }
    assert not missed, f"the guard would refuse names these routes read: {missed}"
