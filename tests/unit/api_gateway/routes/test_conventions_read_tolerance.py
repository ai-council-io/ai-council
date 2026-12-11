"""Listing conventions survives a row the write path would now reject.

Incident 2026-07-28. ``GET /projects/{id}/conventions`` returned 500 for one
project, 36 times over the life of the container. Not a gateway outage and not
graph-service: a ``ResponseValidationError``, i.e. the gateway could not
serialise data it had already fetched. One convention created 2026-07-21 held
``{"operator": "AND", "conditions": []}`` — the residue of the short-form bug
fixed three days later — and the guard added by that fix was on a model used in
BOTH directions. Reading it therefore failed, and because response validation
fails the whole payload, all 117 conventions of that project became
unreachable.

Pinned here: the stored shape reads back, the whole list survives it, the rule
is reported as binding nothing, and the write path is as strict as ever.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.dependencies import PROJECT_FEATURE
from api_gateway.routes import conventions
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

PROJECT_ID = "ad000000-0000-4000-8000-000000000000"

#: The row that took the endpoint down, verbatim.
INERT_CONVENTION: dict[str, Any] = {
    "fqn": f"{PROJECT_ID}::convention/extension-language",
    "name": "Extension language dictionary",
    "description": "Computed Extension language dictionary…",
    "severity": "should",
    "category": "architecture",
    "binding_conditions": {"operator": "AND", "conditions": []},
    "scope": "entity",
    "enabled": True,
    "bound_count": 0,
    "binds_nothing": True,
}

HEALTHY_CONVENTION: dict[str, Any] = {
    "fqn": f"{PROJECT_ID}::convention/thin-gateway",
    "name": "Gateway stays a thin proxy",
    "description": "No business logic in api-gateway",
    "severity": "must",
    "category": "architecture",
    "binding_conditions": {
        "operator": "OR",
        "conditions": [{"type": "fqn_match", "pattern": "api_gateway/routes/.*"}],
    },
    "scope": "entity",
    "enabled": True,
    "bound_count": 12,
    "binds_nothing": False,
}


@dataclass
class _Project:
    id: str = PROJECT_ID
    owner_id: str = "caller-1"
    company_id: str = "co-1"


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


@dataclass
class _JsonResp:
    json_payload: str = "{}"


def _make_app(payload: dict[str, Any]) -> FastAPI:
    app = FastAPI()
    pool = MagicMock()
    pool.state.get_project = AsyncMock(return_value=_GetProjectResp())
    pool.graph.get_conventions = AsyncMock(
        return_value=_JsonResp(json_payload=json.dumps(payload)),
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "caller-1"
        request.state.user_role = "admin"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(conventions.router)
    return app


@pytest.fixture(autouse=True)
def _grant_conventions_view(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grant exactly the gate this route declares, and nothing else.

    Author resolution is pinned in ``test_author_enrichment``; here it only
    stands between the payload and the response model.
    """
    async def _no_authors(_pool: object, _items: list[dict[str, Any]], **_kw: Any) -> None:
        return None

    stub_permissions(monkeypatch, allow=[(PROJECT_FEATURE, "conventions")])
    monkeypatch.setattr(conventions, "enrich_list_with_authors", _no_authors)


async def _list(payload: dict[str, Any]) -> Any:
    transport = ASGITransport(app=_make_app(payload))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.get(f"/api/v1/projects/{PROJECT_ID}/conventions")


@pytest.mark.asyncio
class TestListSurvivesAnInertRule:
    async def test_empty_condition_list_reads_back(self) -> None:
        response = await _list({"conventions": [INERT_CONVENTION], "total": 1})
        assert response.status_code == 200
        stored = response.json()["conventions"][0]["binding_conditions"]
        assert stored == {"operator": "AND", "conditions": []}

    async def test_one_inert_rule_does_not_hide_the_others(self) -> None:
        """The actual damage in production: 1 bad row, 117 conventions lost."""
        payload = {
            "conventions": [INERT_CONVENTION, HEALTHY_CONVENTION],
            "total": 2,
        }
        response = await _list(payload)
        assert response.status_code == 200
        assert len(response.json()["conventions"]) == 2

    async def test_inert_rule_is_flagged_not_silently_listed(self) -> None:
        response = await _list(
            {"conventions": [INERT_CONVENTION, HEALTHY_CONVENTION], "total": 2},
        )
        flags = {c["name"]: c["binds_nothing"] for c in response.json()["conventions"]}
        assert flags == {
            INERT_CONVENTION["name"]: True,
            HEALTHY_CONVENTION["name"]: False,
        }

    async def test_a_row_missing_every_property_still_serialises(self) -> None:
        """The residual hole, closed after the first fix: Cypher projects a
        column for every node, so a node that never had ``name`` (or ``scope``,
        or ``severity``) arrives as an explicit ``None``. A typed field rejects
        that even with a default — and response validation is not per-item, so
        one such row would repeat the incident exactly."""
        bare: dict[str, Any] = {
            "fqn": None, "name": None, "description": None, "severity": None,
            "category": None, "scope": None, "enabled": None,
            "bound_count": None, "binding_conditions": None,
        }
        response = await _list({"conventions": [bare, HEALTHY_CONVENTION], "total": 2})
        assert response.status_code == 200
        assert len(response.json()["conventions"]) == 2

    async def test_a_malformed_nested_item_does_not_fail_the_list(self) -> None:
        """Same rule one level down: a bound entity or author missing its id."""
        conv = {
            **HEALTHY_CONVENTION,
            "bound_entities": [{"fqn": None, "name": "Widget"}],
            "authors": [{"id": None, "email": "a@b"}],
        }
        response = await _list({"conventions": [conv], "total": 1})
        assert response.status_code == 200
        assert response.json()["conventions"][0]["bound_entities"][0]["name"] == "Widget"

    async def test_unknown_stored_keys_are_preserved(self) -> None:
        """An older or newer writer's field must not be dropped on the way out —
        silently reshaping stored data is the defect this whole fix is about."""
        conv = {
            **HEALTHY_CONVENTION,
            "binding_conditions": {
                "operator": "OR",
                "conditions": [{"type": "fqn_match", "pattern": "x", "future_key": 1}],
                "future_operator_hint": "XOR",
            },
        }
        response = await _list({"conventions": [conv], "total": 1})
        assert response.status_code == 200
        stored = response.json()["conventions"][0]["binding_conditions"]
        assert stored["future_operator_hint"] == "XOR"
        assert stored["conditions"][0]["future_key"] == 1
