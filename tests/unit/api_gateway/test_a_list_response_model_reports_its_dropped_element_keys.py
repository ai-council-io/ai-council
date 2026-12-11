"""A `list[Item]` response_model filters keys on EVERY element, and used to do it unseen.

`_declared_names` reads `model_fields`; a `list[Item]` has none, so such a route was
skipped before it was ever wrapped. The detector therefore reported a clean sheet for
two live routes (`/projects/{id}/patterns`, `/projects/{id}/fitness`) that can eat a
producer's field exactly like the scalar case.

**What this does NOT close.** A `list[dict[str, Any]]` still declares no fields, so
nothing filters and there is nothing to lose — it stays outside the remit BY
CONSTRUCTION, not by omission, and the control below pins that so closing the hole
did not quietly widen the population into routes that cannot drop anything.
"""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel


class _Item(BaseModel):
    kept: str


def _app_returning(payload: object, *, model: object) -> FastAPI:
    router = APIRouter()

    @router.get("/rows", response_model=model)  # type: ignore[arg-type]
    async def rows() -> Any:  # noqa: ANN401 — the route's own shape is the subject
        return payload

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    return app


def _report(app: FastAPI) -> dict[str, Any]:
    from api_gateway.response_fidelity import (
        declare_response_model_drops,
        fidelity_observations,
        reset_fidelity_observations,
    )
    reset_fidelity_observations()
    declare_response_model_drops(app)
    with TestClient(app) as client:
        client.get("/api/v1/rows")
    # `route.path` is the ROUTER-relative path: FastAPI 0.141 does not flatten an
    # included router, so the mount prefix is not on the route. The app under test
    # has exactly one route, so aggregating over all rows is unambiguous.
    rows = list(fidelity_observations())
    keys: set[str] = set()
    for row in rows:
        keys |= row.dropped_keys
    return {
        "responses_observed": sum(r.observed for r in rows),
        "responses_dropped": sum(r.dropped_responses for r in rows),
        "dropped_keys": sorted(keys),
    }


def test_a_key_dropped_from_a_list_element_is_named() -> None:
    """The discriminating input: the element model declares one field, the handler
    returns two. Before the fix nothing was recorded at all — not a clean report,
    an ABSENT one, which the panel renders as `unmeasured`."""
    report = _report(_app_returning(
        [{"kept": "a", "eaten": "b"}], model=list[_Item],
    ))
    assert report["dropped_keys"] == ["eaten"], (
        "a field filtered out of every list element was not reported"
    )
    assert report["responses_dropped"] == 1


def test_a_clean_list_route_moves_the_denominator() -> None:
    """Control in the other direction. A detector that recorded ONLY on a drop would
    satisfy the test above and leave the panel unable to tell 'nothing lost' from
    'nobody called it' — the exact defect this module was rebuilt to remove."""
    report = _report(_app_returning([{"kept": "a"}], model=list[_Item]))
    assert report["responses_observed"] == 1
    assert report["dropped_keys"] == []
    assert report["responses_dropped"] == 0


def test_a_list_of_bare_dicts_is_still_outside_the_remit() -> None:
    """`list[dict[str, Any]]` declares no fields, so nothing filters and nothing can
    be lost. It must stay UNWATCHED: counting it would put rows into the denominator
    that can never contribute, which is the inversion the panel exists to expose."""
    report = _report(_app_returning(
        [{"anything": 1}], model=list[dict[str, Any]],
    ))
    assert report["responses_observed"] == 0, (
        "a list of bare dicts was watched; it cannot drop a key and must not be counted"
    )


@pytest.mark.parametrize("payload", [[], [{"kept": "a"}, {"kept": "b", "eaten": "c"}]])
def test_the_response_body_is_never_changed(payload: list[dict[str, Any]]) -> None:
    """A diagnostic that alters what it observes is not a diagnostic."""
    app = _app_returning(payload, model=list[_Item])
    from api_gateway.response_fidelity import declare_response_model_drops
    declare_response_model_drops(app)
    with TestClient(app) as client:
        body = client.get("/api/v1/rows").json()
    assert body == [{"kept": row["kept"]} for row in payload]


def test_an_empty_list_is_not_counted_as_a_clean_response() -> None:
    """The guard that mutation M3 walked straight through, added because of it.

    An empty list carries no evidence: there is no element whose keys could be
    compared. Recording it as `observed` with zero drops would put a response that
    proved nothing into the DENOMINATOR — the same inversion `observable_route_count`
    exists to prevent one level up, and it would read on the panel as a clean route.

    The cost of the guard is named rather than hidden: a route that only ever returns
    `[]` stays `unmeasured` forever. That is the honest state, not a defect.
    """
    report = _report(_app_returning([], model=list[_Item]))
    assert report["responses_observed"] == 0, (
        "an empty list was recorded as a clean observation; nothing was compared"
    )
