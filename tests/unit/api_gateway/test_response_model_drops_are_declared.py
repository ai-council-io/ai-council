"""A key `response_model` removes is said out loud (audit AF-117).

The class this guards has eaten four fields here — `deleted_at`, `deleted`,
`branches`, `has_more` — and every one of them was invisible: pydantic drops an
undeclared key with no error and no failing test.

Two static sweeps of the population reported "no losses" and were blind in the
same place: **96 of 127 routes do not build their result as a dict literal**, so
no reader of the source can say what keys come out of them. That is why this is a
runtime declaration and not another static gate — the value knows what it
contains, and the source does not.

What is asserted here, in order of what actually fails first:

1. the walk finds the routes at all (it silently found NONE once, see below);
2. a route that drops a key logs it, naming the key;
3. a route that drops nothing stays quiet — otherwise every request would warn
   and the signal would be turned off within a week;
4. the wrapping does not change any response, including the parameters a route
   takes: the first version replaced the handler without carrying its signature
   across, and FastAPI then read `*args, **kwargs` as two required query params
   and 422'd every request.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

import pytest
from api_gateway.response_fidelity import _api_routes, declare_response_model_drops
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel


class _Narrow(BaseModel):
    total: int


def _app() -> FastAPI:
    router = APIRouter(prefix="/probe")

    @router.get("/drops", response_model=_Narrow)
    async def drops(limit: int = 5) -> dict[str, Any]:
        return {"total": 6, "has_more": True, "offset": 0, "limit": limit}

    @router.get("/clean", response_model=_Narrow)
    async def clean() -> dict[str, Any]:
        return {"total": 6}

    @router.get("/unmodelled")
    async def unmodelled() -> dict[str, Any]:
        return {"anything": 1}

    app = FastAPI()
    app.include_router(router)
    return app


class TestTheDeclarationItself:
    def test_a_dropped_key_is_named_in_the_log(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        app = _app()
        declare_response_model_drops(app)
        with caplog.at_level(logging.WARNING):
            TestClient(app).get("/probe/drops")
        warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("/probe/drops" in w for w in warnings), warnings
        assert any("has_more" in w and "offset" in w for w in warnings), warnings

    def test_a_route_that_drops_nothing_says_nothing(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The control. A diagnostic that fires on every request is turned off."""
        app = _app()
        declare_response_model_drops(app)
        with caplog.at_level(logging.WARNING):
            TestClient(app).get("/probe/clean")
        assert not [r for r in caplog.records if "response_model" in r.getMessage()]

    def test_the_response_is_unchanged(self) -> None:
        """Filtering is untouched: this reports the loss, it does not prevent it.

        `response_model` is also what keeps internal fields off the wire, so
        turning the filter off wholesale would trade a silent loss for a silent
        leak. The decision about a given key stays a person's.
        """
        app = _app()
        declare_response_model_drops(app)
        client = TestClient(app)
        assert client.get("/probe/drops").json() == {"total": 6}
        assert client.get("/probe/clean").json() == {"total": 6}
        assert client.get("/probe/unmodelled").json() == {"anything": 1}

    def test_the_route_still_takes_its_own_parameters(self) -> None:
        """FastAPI reads a route's parameters off its endpoint's SIGNATURE.

        A wrapper declaring `*args, **kwargs` without carrying the original
        signature across is read as two REQUIRED QUERY PARAMETERS, and every
        request to the route comes back 422. `functools.wraps` is what prevents
        it — `inspect.signature` follows the `__wrapped__` it sets — so that
        decorator is load-bearing, and this test is what says so.

        It did not always say so. An explicit `__signature__` assignment stood
        beside `wraps`, and mutation testing showed the two CONCEALED EACH OTHER:
        removing either alone left all seven tests green, so whichever a later
        reader deleted as redundant would have looked safe, and the one after
        that would have shipped 422s. The duplicate is gone; removing `wraps` now
        turns this red.
        """
        app = _app()
        declare_response_model_drops(app)
        response = TestClient(app).get("/probe/drops", params={"limit": 9})
        assert response.status_code == 200, response.json()

    def test_wrapping_twice_reports_once(self, caplog: pytest.LogCaptureFixture) -> None:
        """The router objects are module-level and shared with every test app."""
        app = _app()
        first = declare_response_model_drops(app)
        second = declare_response_model_drops(app)
        assert first > 0
        # The return is the WATCHED total, not the work this call did, so the
        # second pass reports the same number rather than 0 (2026-09-01: a 0
        # there rendered as "the detector is not installed" for any second app
        # in a process). Equality is the stronger statement of the same
        # idempotence — it says the population did not move — and the log
        # assertion below is what proves nothing was wrapped twice.
        assert second == first
        with caplog.at_level(logging.WARNING):
            TestClient(app).get("/probe/drops")
        named = [r for r in caplog.records if "/probe/drops" in r.getMessage()]
        assert len(named) == 1, [r.getMessage() for r in named]


class TestItReachesTheRealGateway:
    """The walk is the part that fails silently, so it is measured on the real app.

    FastAPI 0.141 stopped flattening `include_router`; an included router is a
    `_IncludedRouter` holding the original under `original_router`. A walk reading
    `app.routes` alone finds the docs endpoints and NOTHING else, reports "0
    routes watched", and looks like a healthy install of a mechanism that is doing
    nothing at all.
    """

    def test_the_walk_reaches_most_of_the_gateway(self) -> None:
        from api_gateway.main import create_app

        app = create_app()
        routes = list(_api_routes(app))
        modelled = [r for r in routes if r.response_model is not None]
        # A floor catches zero and is blind to a half, so the SHARE is asserted
        # too: routes carrying a response model are the large majority here, and
        # a walk that lost a whole router would move this well below the bar.
        assert len(routes) >= 150, f"the walk found only {len(routes)} routes"
        assert len(modelled) / len(routes) >= 0.7, (
            f"only {len(modelled)} of {len(routes)} routes carry a response model — "
            f"either the walk is finding the wrong objects or the gateway changed shape"
        )

    def test_every_watchable_route_was_wrapped(self) -> None:
        """Derived from the walk, not from a count written here.

        This used to read `declare_response_model_drops(app) == 0` — "a second
        pass finds nothing left". That was true and weak: 0 is also what an
        installer returns when the walk finds NO routes at all, which is the
        precise failure this class exists to catch and which its own docstring
        describes. The property is now derived instead — every route the
        installer considers watchable carries the marker — and a floor stands
        beside it so an empty walk cannot satisfy the emptiness.
        """
        from api_gateway.main import create_app
        from api_gateway.response_fidelity import (
            _MARKER,
            _declared_names,
            _element_declared_names,
        )

        app = create_app()
        watched = declare_response_model_drops(app)

        def watchable(route: object) -> bool:
            model = getattr(route, "response_model", None)
            if model is None:
                return False
            if _declared_names(model) is not None:
                return True
            return _element_declared_names(model) is not None

        unwrapped = [
            r.path
            for r in _api_routes(app)
            if watchable(r)
            and inspect.iscoroutinefunction(r.dependant.call)
            and not getattr(r, _MARKER, False)
        ]

        assert unwrapped == [], unwrapped
        assert watched > 100, (
            f"only {watched} routes are watched — the walk collapsed, and an "
            "empty walk would make the emptiness above vacuous"
        )


class TestADropOnPurpose:
    """A key removed BY DECISION is separated from a key removed by oversight.

    The two are the same bytes to the detector — a handler returned it and the
    model did not declare it — and treating them the same costs in both
    directions. A permanent, correct omission logs a warning on every single
    request, and a signal that fires forever for something nobody will ever act
    on is a signal somebody turns off; meanwhile the panel prints the route as
    DROPPING beside the routes that really are losing a field, so the reader
    cannot tell which row is a defect.

    The convention this satisfies says a field that must not cross a hop is a
    DECISION and gets a comment saying so. `_DELIBERATE_DROPS` is where that
    comment lives, and this class is what stops it becoming a quieting device.
    """

    def test_a_declared_key_is_not_reported_while_its_neighbour_still_is(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The control is in the same response: one key declared, one not.

        Without the second key this would pass equally well on an implementation
        that stopped reporting the route altogether.
        """
        from api_gateway import response_fidelity

        app = _app()
        declare_response_model_drops(app)
        with (
            pytest.MonkeyPatch.context() as mp,
            caplog.at_level(logging.WARNING, logger="api_gateway.response_fidelity"),
        ):
            mp.setitem(response_fidelity._DELIBERATE_DROPS, "/probe/drops", frozenset({"offset"}))
            response_fidelity.reset_fidelity_observations()
            TestClient(app).get("/probe/drops")

        assert "offset" not in caplog.text, "a declared drop must not warn"
        assert "has_more" in caplog.text, "an undeclared drop must still warn"

    def test_the_decision_stays_visible_where_the_route_is_read(self) -> None:
        """Silencing a key and hiding it are different things.

        A route whose only drops are deliberate reports no DROPPING — and still
        names what it drops, so a reader can see the decision rather than an
        empty row, and can tell a stale entry (never seen) from a live one.
        """
        from api_gateway import response_fidelity

        app = _app()
        declare_response_model_drops(app)
        with pytest.MonkeyPatch.context() as mp:
            mp.setitem(
                response_fidelity._DELIBERATE_DROPS,
                "/probe/drops",
                frozenset({"offset", "has_more", "limit"}),
            )
            response_fidelity.reset_fidelity_observations()
            TestClient(app).get("/probe/drops")

        seen = {e.path: e for e in response_fidelity.fidelity_observations()}
        entry = seen["/probe/drops"]
        assert entry.dropped_responses == 0
        assert entry.deliberate_keys == {"offset", "has_more", "limit"}

    def test_a_key_the_model_declares_may_not_be_called_a_deliberate_drop(self) -> None:
        """Derived from the real schemas, because that is what makes an entry go stale.

        An entry stops being true the moment someone adds the field to the
        response model: nothing is dropped any more, and the entry now stands
        ready to silence a REAL drop of that name on the same path.
        """
        from api_gateway.main import create_app
        from api_gateway.response_fidelity import (
            _DELIBERATE_DROPS,
            _api_routes,
            _declared_names,
        )

        app = create_app()
        by_path = {r.path: r for r in _api_routes(app)}
        offenders: list[str] = []
        for path, keys in _DELIBERATE_DROPS.items():
            route = by_path.get(path)
            if route is None:
                offenders.append(f"{path} is not a route of this gateway")
                continue
            declared = _declared_names(route.response_model) or set()
            for key in sorted(keys & declared):
                offenders.append(f"{path} declares `{key}` — it is not dropped at all")

        assert not offenders, "\n".join(offenders)

    def test_the_entity_context_entry_names_the_keys_its_route_produces(self) -> None:
        """The one entry shipped, checked against the handler rather than memory.

        `entity-context` returns graph-service's payload whole, and that payload
        carries the anchor's location twice — once at the top level and once
        inside `entity`. The handler READS the top-level copy (it is the
        fallback the snippet reader uses), so the keys are genuinely produced;
        only the model declines to forward them.
        """
        import inspect as _inspect

        from api_gateway.response_fidelity import _DELIBERATE_DROPS
        from api_gateway.routes import entity_context

        path = "/api/v1/projects/{project_id}/entity-context/{fqn:path}"
        assert _DELIBERATE_DROPS[path] == frozenset({"file_path", "start_line", "end_line"})

        # The handler delegates loading; the loader reads the source with the top-level copy.
        source = _inspect.getsource(entity_context)
        assert "_load_context(" in _inspect.getsource(entity_context.get_entity_context)
        assert "_read_source(" in _inspect.getsource(entity_context._load_context)
        for key in ("file_path", "start_line", "end_line"):
            assert f'data.get("{key}")' in source, (
                f"the route no longer reads the top-level `{key}` — check whether "
                f"graph-service still produces it before keeping it in _DELIBERATE_DROPS"
            )


class TestThePanelDoesNotCommitTheDefectItReports:
    """Every field of the observation reaches the view, derived from the dataclass.

    This route returns a pydantic model, so the runtime detector cannot inspect
    it: the one surface that reports silently-dropped keys is the one surface
    that cannot report its own. `deliberate_keys` was added to `RouteFidelity`
    and had to be added to `RouteFidelityView` by hand — exactly the hop that has
    eaten four fields on this gateway already.

    Derived from the producer rather than listed here, so a field added next
    month is covered without its author knowing this test exists.
    """

    def test_every_observation_field_is_declared_by_the_view(self) -> None:
        import dataclasses

        from api_gateway.response_fidelity import RouteFidelity
        from api_gateway.schemas.response_fidelity import RouteFidelityView

        produced = {f.name for f in dataclasses.fields(RouteFidelity)}
        declared = set(RouteFidelityView.model_fields)

        assert not produced - declared, (
            f"RouteFidelityView drops {sorted(produced - declared)} — the panel that "
            f"reports dropped keys would be dropping one of its own"
        )
