"""Editing a convention's text leaves its on/off switch where it was.

`UpdateConventionRequest.enabled` was a plain proto3 `bool`, which cannot say "not sent". The
gateway therefore filled it with `True` whenever the caller left it out, and graph-service wrote
whatever arrived. A description-only PUT switched a DELETED or RETIRED rule back into delivery —
and the conventions page offers Edit on a deleted rule, so saving a typo fix silently restored a
rule its owner had taken out. Restore is meant to be its own act ("restore stays human",
`knowledge/decision/4a7844d39cb3426b8d16ab8311d68be6`), and the re-sync of defaults was already
fenced from reviving an operator's deletion (`_RESYNC_EXCLUDED_PROPS`); this path was not.

The chain is driven whole: the gateway route builds the request, the request crosses the wire as
bytes, and the real servicer and the real domain turn it into Cypher. Only Neo4j is a double.

What this does NOT cover: the UI, which sends `enabled` only from its Restore button
(`ConventionsPage.handleRestore`), and the MCP `create_convention` upsert, which is a different
RPC with its own `enabled` semantics.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, UpdateConventionRequest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

PID = "p1"
FQN = f"{PID}::convention/a-rule-someone-deleted"

#: What `_READ_CONVENTION_BODY_CYPHER` returns for the stored rule.
_STORED = {
    "name": "A rule someone deleted",
    "description": "The body before the edit.",
    "severity": "must",
    "category": "architecture",
    "scope": "project",
    "binding_conditions": "",
    "author_ids": json.dumps(["u-0"]),
    "path_globs": "",
}


class _Neo4j:
    """Answers every query with the stored rule and remembers what it was asked."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if " SET " in cypher:
            self.writes.append((cypher, params))
            return [{"fqn": FQN}]
        return [dict(_STORED)]


def _gateway(sent: list[UpdateConventionRequest]) -> FastAPI:
    from api_gateway.routes import conventions as routes

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    async def _update(request: UpdateConventionRequest, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        sent.append(request)
        return DomainJsonResponse(json_payload=json.dumps({"fqn": request.fqn}))

    class _Graph:
        update_convention = staticmethod(_update)

    class _Pool:
        graph = _Graph()

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app


async def _edit(body: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> _Neo4j:
    """PUT ``body`` through the gateway, then hand the bytes it sent to the real servicer."""
    from graph_service.domain import conventions as domain
    from graph_service.servicer import GraphServiceImpl

    sent: list[UpdateConventionRequest] = []
    async with AsyncClient(transport=ASGITransport(app=_gateway(sent)), base_url="http://t") as c:
        response = await c.put(f"/api/v1/projects/{PID}/conventions/{FQN}", json=body)
    assert response.status_code == 200, response.text
    [request] = sent

    async def _read_back(*_a: Any, **_k: Any) -> dict[str, Any]:  # noqa: ANN401
        return {"fqn": FQN}

    monkeypatch.setattr(domain, "get_convention", _read_back)
    neo4j = _Neo4j()
    over_the_wire = UpdateConventionRequest().parse(bytes(request))
    await GraphServiceImpl(repository=neo4j).update_convention(over_the_wire)  # type: ignore[arg-type]
    assert len(neo4j.writes) == 1, "the edit reached no write, so nothing here was tested"
    return neo4j


async def test_a_text_edit_does_not_touch_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    neo4j = await _edit({"description": "The body after a typo fix."}, monkeypatch)
    [(cypher, params)] = neo4j.writes
    assert params.get("desc") == "The body after a typo fix.", "the edit itself did not land"
    assert "c.enabled" not in cypher, (
        "a description-only edit wrote the on/off switch — a deleted rule comes back into "
        "delivery the moment someone fixes its wording"
    )
    assert "enabled" not in params


async def test_restore_still_switches_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # The UI's Restore button sends exactly this (`ConventionsPage.handleRestore`).
    neo4j = await _edit({"enabled": True}, monkeypatch)
    [(cypher, params)] = neo4j.writes
    assert "c.enabled = $enabled" in cypher
    assert params["enabled"] == "true"


async def test_an_explicit_off_still_switches_it_off(monkeypatch: pytest.MonkeyPatch) -> None:
    # `false` is proto3's default: without field presence it is not even sent, and the
    # receiver cannot tell "switch it off" from "I did not say".
    neo4j = await _edit({"enabled": False}, monkeypatch)
    [(_cypher, params)] = neo4j.writes
    assert params["enabled"] == "false"


def test_the_wire_can_say_not_sent() -> None:
    assert UpdateConventionRequest().enabled is None
    for value in (True, False):
        wire = UpdateConventionRequest().parse(bytes(UpdateConventionRequest(enabled=value)))
        assert wire.enabled is value, f"enabled={value} did not survive the wire"
