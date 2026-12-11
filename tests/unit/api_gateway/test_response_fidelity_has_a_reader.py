"""The field-loss detector's observations reach a reader, and a zero says which zero it is.

The detector (`api_gateway.response_fidelity`) has wrapped every route with a
`response_model` since 2026-08-25 and reported into a container log with no
consumer — measured 2026-09-01: three references in the whole tree, all its own.
A mechanism whose only output is a log nobody reads cannot tell "no route dropped
a key" from "nobody opened the log", which is the sentence its own docstring
warns about one level up.

What matters here is not that drops are counted — that already worked. It is that
INSPECTIONS are counted too, so the numerator has a denominator. These tests are
therefore written around the empty-denominator case: a route nobody called must
report `observed == 0` and must NOT be presentable as clean.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.response_fidelity import (
    declare_response_model_drops,
    fidelity_observations,
    reset_fidelity_observations,
)
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel


class _Narrow(BaseModel):
    total: int


@pytest.fixture(autouse=True)
def _clean_registry() -> Any:
    """The registry is process-global; a leaked count would make these pass by luck."""
    reset_fidelity_observations()
    yield
    reset_fidelity_observations()


def _app() -> FastAPI:
    router = APIRouter(prefix="/probe")

    @router.get("/drops", response_model=_Narrow)
    async def drops() -> dict[str, Any]:
        # `has_more` is the real key this class of bug ate on list_knowledge.
        return {"total": 6, "has_more": True}

    @router.get("/clean", response_model=_Narrow)
    async def clean() -> dict[str, Any]:
        return {"total": 1}

    @router.get("/never-called", response_model=_Narrow)
    async def never_called() -> dict[str, Any]:  # pragma: no cover - deliberately unused
        return {"total": 0}

    app = FastAPI()
    app.include_router(router)
    declare_response_model_drops(app)
    return app


def test_an_inspection_is_counted_even_when_nothing_is_dropped() -> None:
    """The denominator is the point — counting only failures is what caused the gap."""
    with TestClient(_app()) as client:
        assert client.get("/probe/clean").status_code == 200
        assert client.get("/probe/clean").status_code == 200

    seen = {e.path: e for e in fidelity_observations()}
    clean = seen["/probe/clean"]
    assert clean.observed == 2, "a faithful response must still be counted"
    assert clean.dropped_responses == 0
    assert clean.dropped_keys == set()


def test_a_dropped_key_is_named_not_merely_counted() -> None:
    """A count says something is wrong; the key says what to decide about."""
    with TestClient(_app()) as client:
        client.get("/probe/drops")

    seen = {e.path: e for e in fidelity_observations()}
    dropped = seen["/probe/drops"]
    assert dropped.observed == 1
    assert dropped.dropped_responses == 1
    assert dropped.dropped_keys == {"has_more"}


def test_a_route_nobody_called_is_absent_rather_than_clean() -> None:
    """The empty-denominator case, and the whole reason the registry exists.

    A route that was never exercised must not appear as a zero next to genuinely
    clean routes. Zero drops over zero inspections is not a small number — it is
    not a number, and rendering it as `0` would make the least-known route the
    healthiest-looking row on the page.
    """
    with TestClient(_app()) as client:
        client.get("/probe/clean")

    paths = {e.path for e in fidelity_observations()}
    assert "/probe/clean" in paths
    assert "/probe/never-called" not in paths, (
        "an uncalled route must be absent from the observations, so the reader "
        "renders it as unmeasured rather than as clean"
    )


def test_observations_are_ordered_worst_first() -> None:
    """A reader scanning the top of the list must meet the drops there."""
    with TestClient(_app()) as client:
        client.get("/probe/clean")
        client.get("/probe/drops")

    assert [e.path for e in fidelity_observations()][0] == "/probe/drops"


def test_the_snapshot_cannot_mutate_the_registry() -> None:
    """`dropped_keys` is a mutable set; handing out the live one invites a silent edit."""
    with TestClient(_app()) as client:
        client.get("/probe/drops")

    snapshot = fidelity_observations()
    snapshot[0].dropped_keys.add("invented")
    assert fidelity_observations()[0].dropped_keys == {"has_more"}


def test_the_wrapper_still_does_not_change_the_response() -> None:
    """Counting must stay a diagnostic — the filtered body is unchanged.

    Positive control for the whole file: if the registry had altered what the
    route returns, every assertion above would still pass while the gateway
    served different bytes.
    """
    with TestClient(_app()) as client:
        body = client.get("/probe/drops").json()

    assert body == {"total": 6}, "response_model must still filter exactly as before"
