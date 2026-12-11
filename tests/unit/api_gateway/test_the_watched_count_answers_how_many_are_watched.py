"""`declare_response_model_drops` answered a neighbouring question, and the
answer was stored under the name of the one that was asked.

It returned *how many routes this call wrapped*. `main.py` stores that as
`app.state.response_fidelity_routes`, the route publishes it as
`routes_watched`, and the panel prints it as **watched** — which asks *how many
routes are being watched*. On the first app in a process the two coincide, so
nothing ever showed the difference.

They come apart because the `router` objects are module-level singletons: the
routes a second app is built from are the SAME objects, already carrying the
marker. The installer correctly skips them — its idempotence is deliberate and
documented — and therefore correctly reports that it wrapped nothing. Stored
under `routes_watched`, that truthful 0 becomes the false sentence "no route is
watched", which is indistinguishable from a detector that failed to install.

Found on 2026-09-01 by building a second app inside the running container to
check a neighbouring session's route, reading `watched: 0`, and briefly
believing the detector was broken. Production builds one app per process, so
this was never wrong on the live panel — but a zero that means "already done"
and renders as "nothing found" is the exact inversion this module exists to
report, one level up, in the module itself.
"""

from __future__ import annotations

from api_gateway.response_fidelity import declare_response_model_drops
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel


class _Item(BaseModel):
    a: str


def _shared_router() -> APIRouter:
    """A module-level router, which is what every real route lives on."""
    router = APIRouter(prefix="/api/v1")

    @router.get("/thing", response_model=_Item)
    async def thing() -> object:
        return {"a": "x", "dropped": "y"}

    return router


def test_a_second_app_built_from_the_same_router_still_reports_the_watched_count() -> None:
    """The load-bearing case, and the whole reason this file exists.

    The second app watches exactly what the first one does — the wrapper is on
    the shared route object. So the number it reports must be the same, not the
    count of work this particular call happened to do.
    """
    router = _shared_router()

    first = FastAPI()
    first.include_router(router)
    first_count = declare_response_model_drops(first)

    second = FastAPI()
    second.include_router(router)
    second_count = declare_response_model_drops(second)

    assert first_count == 1
    assert second_count == 1, (
        "the second app reported how many routes this CALL wrapped (0), not how "
        "many are watched — stored as routes_watched, that reads as 'the "
        "detector is not installed'"
    )


def test_the_wrapping_is_still_done_exactly_once() -> None:
    """The control that keeps the fix from being a lie in the other direction.

    Reporting the marked total instead of the newly-wrapped count must not turn
    into wrapping twice: a doubly-wrapped route would report every drop twice,
    which is the reason the idempotence exists. The endpoint object must be
    unchanged by the second install.
    """
    router = _shared_router()

    first = FastAPI()
    first.include_router(router)
    declare_response_model_drops(first)
    after_first = [r.endpoint for r in router.routes]  # type: ignore[attr-defined]

    second = FastAPI()
    second.include_router(router)
    declare_response_model_drops(second)
    after_second = [r.endpoint for r in router.routes]  # type: ignore[attr-defined]

    assert after_first == after_second, "the second install re-wrapped the route"


def test_a_router_with_nothing_to_watch_still_reports_zero() -> None:
    """The positive control for the zero.

    Both assertions above are about a number being non-zero, and a function that
    returned a constant would satisfy them. Here zero is the CORRECT answer —
    `dict[str, Any]` declares no fields, so nothing filters and nothing is
    watched — which is what separates "reports the real total" from "never
    reports zero any more".
    """
    router = APIRouter(prefix="/api/v1")

    @router.get("/opaque")
    async def opaque() -> dict[str, str]:
        return {"a": "x"}

    app = FastAPI()
    app.include_router(router)

    assert declare_response_model_drops(app) == 0
