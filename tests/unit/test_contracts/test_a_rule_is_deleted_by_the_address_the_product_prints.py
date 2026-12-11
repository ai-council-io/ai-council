"""A delete by the short fqn survives every hop between the agent and Neo4j.

The hook that delivers a rule prints its address as `(convention/<slug>)`, and the MCP tool
hands whatever the agent read straight on. Reported by a user on 2026-10-13: the delete found
nothing by that line and worked only with the project uuid in front, while other commands
understood the short form. The domain is where that was fixed (see
`tests/unit/test_graph_service/test_an_address_the_product_prints_reaches_its_rule.py`); this
test is about the hops, because the short form has a slash where the long one has none and the
path converter, the quoting and the request field each had to carry it.

The chain is driven whole: the gateway route takes the URL, the request crosses the wire as
bytes, and the real servicer and the real domain turn it into Cypher. Only Neo4j is a double.

What it also pins: the audit row names the rule by its RESOLVED address. A trail keyed by two
spellings of one rule is a trail with a hole in it — and `entity_id` is what the audit view
groups by.

Not covered here: nginx (`ui/nginx.conf` proxies `/api/`), and the MCP tool's own quoting,
which `mcp_server.gateway_client.delete_convention` performs with `quote(..., safe="/:")`.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import DeleteConventionRequest, DomainJsonResponse
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

PID = "p1"
SHORT = "convention/a-rule-the-hook-printed"
FULL = f"{PID}::{SHORT}"
USER = "u-1"


class _Neo4j:
    """Holds the rule under its canonical fqn and nowhere else."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.asked.append((cypher, params))
        if params.get("fqn") != FULL:
            return []
        if "RETURN c.is_draft AS is_draft" in cypher:
            return [{"is_draft": None, "draft_owner_id": None}]
        if "SET c.enabled = 'false'" in cypher:
            return [{"deleted": 1, "was_enabled": "true", "deleted_at": "2026-10-13"}]
        return [{
            "fqn": FULL,
            "name": "A rule the hook printed",
            "description": "Body.",
            "severity": "must",
            "category": "architecture",
            "scope": "project",
            "binding_conditions": "",
            "path_globs": "",
            "author_ids": json.dumps([USER]),
            "enabled": "true",
            "content_hash": "h0",
            "bound_count": 0,
            "bound_entities": [],
        }]


class _Audit:
    """Records what the servicer filed, so the trail's key can be asserted."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def emit(self, **row: Any) -> None:  # noqa: ANN401
        self.rows.append(row)


def _gateway(sent: list[DeleteConventionRequest]) -> FastAPI:
    from api_gateway.routes import conventions as routes

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        return await call_next(request)

    async def _delete(request: DeleteConventionRequest, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        sent.append(request)
        return DomainJsonResponse(json_payload=json.dumps({"fqn": request.fqn}))

    class _Graph:
        delete_convention = staticmethod(_delete)

    class _Pool:
        graph = _Graph()

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app


@pytest.mark.asyncio
async def test_the_short_address_survives_the_url_the_wire_and_the_servicer() -> None:
    from graph_service.servicer import GraphServiceImpl

    sent: list[DeleteConventionRequest] = []
    async with AsyncClient(transport=ASGITransport(app=_gateway(sent)), base_url="http://t") as c:
        response = await c.delete(f"/api/v1/projects/{PID}/conventions/{SHORT}")
    assert response.status_code == 200, response.text
    [request] = sent
    assert request.fqn == SHORT, "the path converter lost the address the agent pasted"

    neo4j = _Neo4j()
    audit = _Audit()
    over_the_wire = DeleteConventionRequest().parse(bytes(request))
    answer = await GraphServiceImpl(
        repository=neo4j,  # type: ignore[arg-type]
        audit=audit,  # type: ignore[arg-type]
    ).delete_convention(over_the_wire)

    result = json.loads(answer.json_payload)
    assert result.get("deleted") is True, (
        "a delete by the address the hook prints answered 'nothing to delete' for a live rule"
    )
    assert any("SET c.enabled = 'false'" in cypher for cypher, _ in neo4j.asked), (
        "nothing was switched off, so the answer above says nothing"
    )
    assert {str(p["fqn"]) for _, p in neo4j.asked if "fqn" in p} == {FULL}

    [row] = audit.rows
    assert row["entity_id"] == FULL, (
        "the audit filed the caller's spelling, so one rule now has two keys in the trail"
    )
