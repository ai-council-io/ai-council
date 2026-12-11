"""The fidelity report must never present "unmeasured" as "clean".

The route exists because the field-loss detector had no reader. The one way to
make that worse is a panel that answers "no keys are being dropped" when nothing
has been inspected — so the empty-denominator branch is the load-bearing test
here, not the happy path.

The last test is the field-loss check applied to this surface itself, which is
not a joke: a report ABOUT keys dropped by a `response_model` would be a poor
place to drop one.
"""
from __future__ import annotations

from typing import Any

import pytest
from api_gateway.response_fidelity import (
    RouteFidelity,
    reset_fidelity_observations,
)
from api_gateway.routes import response_fidelity as route_module
from api_gateway.schemas.response_fidelity import ResponseFidelityReport
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _clean_registry() -> Any:
    reset_fidelity_observations()
    yield
    reset_fidelity_observations()


def _app(*, watched: int = 0, observable: int | None = None) -> FastAPI:
    app = FastAPI()
    app.state.response_fidelity_routes = watched
    app.state.response_fidelity_observable = watched if observable is None else observable
    # The router carries `require_platform_admin`; the gate itself is covered by
    # the dependency's own tests, so it is overridden here to keep these focused
    # on what the report SAYS.
    from api_gateway.dependencies import require_platform_admin

    app.dependency_overrides[require_platform_admin] = lambda: None
    app.include_router(route_module.router)
    return app


def test_nothing_observed_reports_zero_responses_not_a_clean_bill() -> None:
    """The empty denominator, stated as such.

    `routes_with_drops == 0` here is TRUE and says nothing. What makes it
    readable is `responses_observed == 0` beside it: the page renders an em dash
    on that, never a reassuring zero.
    """
    with TestClient(_app(watched=127)) as client:
        body = client.get("/api/v1/admin/response-fidelity").json()

    assert body["routes_watched"] == 127
    assert body["routes_observed"] == 0
    assert body["responses_observed"] == 0
    assert body["routes_with_drops"] == 0
    assert body["routes"] == []


def test_a_drop_reaches_the_reader_with_its_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key name is the actionable part — a count alone cannot be decided on."""
    monkeypatch.setattr(
        route_module,
        "fidelity_observations",
        lambda: [
            RouteFidelity(
                path="/api/v1/knowledge",
                declared_fields=4,
                observed=9,
                dropped_responses=3,
                dropped_keys={"has_more"},
            ),
            RouteFidelity(
                path="/api/v1/projects",
                declared_fields=6,
                observed=12,
                dropped_responses=0,
            ),
        ],
    )
    with TestClient(_app(watched=127)) as client:
        body = client.get("/api/v1/admin/response-fidelity").json()

    assert body["routes_observed"] == 2
    assert body["routes_with_drops"] == 1
    assert body["responses_observed"] == 21
    dropping = body["routes"][0]
    assert dropping["path"] == "/api/v1/knowledge"
    assert dropping["dropped_keys"] == ["has_more"]
    assert dropping["observed"] == 9, "the denominator must survive the hop"


def test_watched_and_observed_are_reported_separately() -> None:
    """A clean report over 2 of 127 routes is not a clean bill, and must not read as one."""
    from api_gateway.response_fidelity import _record

    _record("/api/v1/one", {"a"}, [])
    _record("/api/v1/two", {"a"}, [])

    with TestClient(_app(watched=127)) as client:
        body = client.get("/api/v1/admin/response-fidelity").json()

    assert body["routes_watched"] == 127
    assert body["routes_observed"] == 2
    assert body["routes_watched"] != body["routes_observed"], (
        "collapsing these two into one number is exactly how a young process "
        "would be presented as a healthy one"
    )


def test_watched_is_not_offered_as_the_coverage_denominator() -> None:
    """A route that can never report must not inflate the population.

    Measured on the real app 2026-09-01: 127 wrapped, but only 67 return a dict.
    The other 60 are watched and mute — the wrapper compares KEYS, which needs a
    dict, so a handler returning a pydantic model records nothing however much
    traffic it takes. Quoting `routes_watched` as coverage would put 60 rows that
    cannot answer into the denominator, which is the defect this panel exists to
    expose, one layer up.
    """
    from api_gateway.response_fidelity import _record

    _record("/api/v1/one", {"a"}, [])

    with TestClient(_app(watched=127, observable=67)) as client:
        body = client.get("/api/v1/admin/response-fidelity").json()

    assert body["routes_watched"] == 127
    assert body["routes_observable"] == 67
    assert body["routes_observable"] < body["routes_watched"], (
        "the two must be reportable separately; collapsing them hides a population "
        "that is structurally unable to answer"
    )
    assert body["routes_observed"] == 1


def test_the_observable_count_is_measured_from_the_real_app() -> None:
    """Derived from the app, not from a constant somebody maintains.

    The floor matters: an empty walk would make `observable` 0 and the panel would
    report "nothing can report", which is both alarming and false. The strict
    inequality is what pins the finding — if every watched route were observable,
    the split this test exists for would be pointless.
    """
    import inspect

    from api_gateway.main import create_app
    from api_gateway.response_fidelity import (
        _api_routes,
        _declared_names,
        observable_route_count,
    )

    app = create_app()
    # NOT `declare_response_model_drops(app)`: it is idempotent by design (the
    # module-level routers are shared with every other test app, so a route
    # already wrapped is skipped) and returns 0 on the second call in a process.
    # Counting the population directly is what this test actually means.
    watched = sum(
        1
        for route in _api_routes(app)
        if _declared_names(route.response_model) is not None
        and route.dependant.call is not None
        and inspect.iscoroutinefunction(route.dependant.call)
    )
    observable = observable_route_count(app)

    assert watched > 100, f"the route walk collapsed: {watched} wrapped"
    assert observable > 0, "no route can report — the annotation read is broken"
    assert observable < watched, (
        "every watched route looks observable; either the model-returning routes "
        "vanished or the dict check is matching everything"
    )


def test_a_list_response_model_is_watched_element_by_element() -> None:
    """`list[Item]` routes ARE watched now, and a bare-dict list still is not.

    **This test previously asserted the opposite**, and could not have caught the
    change that closed the hole: it classified routes by their MODEL — "does the
    element declare fields" — and never asked whether the detector watches them.
    Both halves stayed true when the wrapping changed underneath, so it was green
    across the fix. A neighbouring question, answered correctly, about nothing.

    It now reads the one fact that moves: the marker the wrapper sets. A
    `list[Item]` filters keys on EVERY element and can eat a producer's field
    exactly like the scalar case; a `list[dict[str, Any]]` declares no fields, so
    nothing filters and it must stay OUT of the denominator.
    """
    import typing

    from api_gateway.main import create_app
    from api_gateway.response_fidelity import (
        _MARKER,
        _api_routes,
        _declared_names,
        _element_declared_names,
    )

    app = create_app()
    watched_lists, harmless = [], []
    for route in _api_routes(app):
        model = route.response_model
        if _declared_names(model) is not None:
            continue
        if typing.get_origin(model) not in (list, tuple, set, frozenset):
            continue
        if _element_declared_names(model) is None:
            harmless.append(route.path)
        else:
            watched_lists.append((route.path, bool(getattr(route, _MARKER, False))))

    assert watched_lists, (
        "no list[Item] route was found at all — the walk or the app changed, and "
        "every assertion below would pass over an empty set"
    )
    unwatched = sorted(path for path, marked in watched_lists if not marked)
    assert unwatched == [], (
        f"these list[Item] routes are not watched, so a field filtered out of every "
        f"element would be lost unseen: {unwatched}"
    )
    assert sorted(p for p, _ in watched_lists) == [
        "/api/v1/projects/{project_id}/fitness",
        "/api/v1/projects/{project_id}/patterns",
    ]
    # The control, and the reason this is not a hand-listed set: a list whose element
    # declares nothing must stay OUTSIDE the remit. Counting it would put a row in the
    # denominator that can never contribute — the inversion the panel exists to expose.
    assert harmless == ["/api/v1/projects/{project_id}/conventions/project-scope"]
    for route in _api_routes(app):
        if route.path in harmless:
            assert not getattr(route, _MARKER, False), (
                "a list of bare dicts was wrapped; it cannot drop a key"
            )

def test_the_report_declares_every_key_the_route_returns() -> None:
    """The field-loss MUST, applied to the field-loss report.

    Derived from the PRODUCER — the schema is built from the route's own return
    value — rather than from a hand-written list of expected keys, because a list
    is written by whoever forgot a key and forgets the same one.
    """
    from api_gateway.response_fidelity import _record

    _record("/api/v1/one", {"a"}, ["b"])

    with TestClient(_app(watched=3)) as client:
        body = client.get("/api/v1/admin/response-fidelity").json()

    declared = set(ResponseFidelityReport.model_fields)
    assert set(body) <= declared, f"undeclared key(s): {sorted(set(body) - declared)}"
    # And the reverse: every declared field actually arrives, so a field cannot be
    # declared-but-never-filled (the AM-7.2 shape, where `corrected` existed on the
    # message and no route ever set it).
    assert set(body) == declared, f"declared but absent: {sorted(declared - set(body))}"
