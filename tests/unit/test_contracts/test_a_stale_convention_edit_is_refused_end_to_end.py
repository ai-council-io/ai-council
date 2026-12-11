"""A convention edit is judged against what the editor read, and against the rule it leaves behind.

ADR-148. Two things a `PUT /conventions/{fqn}` could not do before:

* **Refuse a stale edit.** `update_knowledge` had compare-and-set since AF-82; conventions had none,
  so two editors (an admin in the UI, an agent through MCP) composed over one body and the later
  save erased the earlier one with a success on both sides. `expected_content_hash` is the hash the
  editor read; a body that moved since is refused with 409 and nothing is written.
* **Judge the merged state.** The gateway sees only the fields a partial update sends. Moving an
  entity rule to `scope=path` without globs stored a rule that reaches no file, and its old
  APPLIES_TO edges kept delivering it to the entities its conditions had bound. graph-service,
  which holds the stored half, now refuses that with 400 and the sentence the create path uses.

The chain is driven whole, the way a request travels: the gateway route builds the request, the
request crosses the wire as bytes, the real servicer and the real domain turn it into Cypher, and a
refusal travels back through the gateway's status table to an HTTP status. Only Neo4j is a double.

What this does NOT cover: the MCP `update_convention` tool (its own tests), and the UI, which sends
no expectation yet — an edit without one is still accepted, which the last-but-one test pins.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import UpdateConventionRequest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

PID = "p1"
FQN = f"{PID}::convention/services-keep-their-own-store"

_ENTITY_RULE = {
    "name": "Services keep their own store",
    "description": "The body the editor read.",
    "severity": "must",
    "category": "architecture",
    "scope": "entity",
    "binding_conditions": json.dumps(
        {"operator": "AND", "conditions": [{"type": "fqn_match", "pattern": "services/.*"}]},
    ),
    "author_ids": json.dumps(["u-0"]),
    "path_globs": "",
    "content_hash": "h-read",
}


class _Neo4j:
    """The stored rule, as `_READ_CONVENTION_BODY_CYPHER` returns it; remembers every write."""

    def __init__(self, stored: dict[str, Any] | None) -> None:
        self.stored = stored
        self.writes: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if " SET " in cypher or cypher.lstrip().startswith("MATCH") and " DELETE " in cypher:
            self.writes.append((cypher, params))
            if self.stored is None:
                return []
            return [{"fqn": FQN, "deleted": 0}]
        return [dict(self.stored)] if self.stored is not None else []


def _stack(neo4j: _Neo4j, sent: list[UpdateConventionRequest]) -> FastAPI:
    """The gateway, with its graph client replaced by the real servicer behind a byte boundary."""
    from api_gateway.routes import conventions as routes
    from graph_service.servicer import GraphServiceImpl

    servicer = GraphServiceImpl(repository=neo4j)  # type: ignore[arg-type]

    async def _update(request: UpdateConventionRequest, **_: Any) -> Any:  # noqa: ANN401
        sent.append(request)
        return await servicer.update_convention(UpdateConventionRequest().parse(bytes(request)))

    class _Graph:
        update_convention = staticmethod(_update)

    class _Pool:
        graph = _Graph()

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "u-1"
        return await call_next(request)

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app


async def _put(
    body: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    stored: dict[str, Any] | None = _ENTITY_RULE,
) -> tuple[int, Any, _Neo4j, list[UpdateConventionRequest]]:
    from graph_service.domain import conventions as domain

    async def _read_back(*_a: Any, **_k: Any) -> dict[str, Any]:  # noqa: ANN401
        return {"fqn": FQN, "content_hash": "h-after"} if stored is not None else {
            "error": "Convention not found",
        }

    monkeypatch.setattr(domain, "get_convention", _read_back)
    neo4j = _Neo4j(dict(stored) if stored is not None else None)
    sent: list[UpdateConventionRequest] = []
    transport = ASGITransport(app=_stack(neo4j, sent))
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.put(f"/api/v1/projects/{PID}/conventions/{FQN}", json=body)
    return response.status_code, response.json(), neo4j, sent


def _sets(neo4j: _Neo4j) -> list[dict[str, Any]]:
    return [params for cypher, params in neo4j.writes if " SET " in cypher]


async def test_an_edit_over_the_body_that_was_read_lands(monkeypatch: pytest.MonkeyPatch) -> None:
    code, payload, neo4j, sent = await _put(
        {"description": "Fixed wording.", "expected_content_hash": "h-read"}, monkeypatch,
    )
    assert code == 200, payload
    assert sent[0].expected_content_hash == "h-read", "the gateway did not forward what was read"
    [params] = _sets(neo4j)
    assert params["desc"] == "Fixed wording."
    assert params["content_hash"] != "h-read", "the new body kept the old hash"


async def test_an_edit_over_a_body_that_moved_is_409_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moved = {**_ENTITY_RULE, "content_hash": "h-someone-else-saved"}
    code, payload, neo4j, _ = await _put(
        {"description": "My wording.", "expected_content_hash": "h-read"},
        monkeypatch, stored=moved,
    )
    assert code == 409, payload
    assert "changed since you read it" in json.dumps(payload), payload
    assert neo4j.writes == [], "a stale edit still wrote — the newer body is lost"


async def test_a_scope_move_that_leaves_no_globs_is_400_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, payload, neo4j, _ = await _put({"scope": "path"}, monkeypatch)
    assert code == 400, payload
    assert "path_globs" in json.dumps(payload), payload
    assert neo4j.writes == []


async def test_a_scope_move_with_globs_clears_conditions_and_drops_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, payload, neo4j, _ = await _put(
        {"scope": "path", "path_globs": ["services/*/src/**"]}, monkeypatch,
    )
    assert code == 200, payload
    [params] = _sets(neo4j)
    assert params["bc"] == "", "the conditions of a rule that left entity scope were kept"
    assert json.loads(params["path_globs"]) == ["services/*/src/**"]
    assert any("APPLIES_TO" in cypher and " DELETE " in cypher for cypher, _ in neo4j.writes), (
        "the rule's old entity edges survive — it keeps reaching the entities it no longer binds"
    )


async def test_an_edit_without_an_expectation_is_still_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every caller before ADR-148 sends none, the UI included; refusing them would break all.
    moved = {**_ENTITY_RULE, "content_hash": "h-anything"}
    code, payload, _, _ = await _put({"description": "Wording."}, monkeypatch, stored=moved)
    assert code == 200, payload


async def test_a_missing_rule_is_404_not_a_200_carrying_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, payload, _, _ = await _put({"description": "Wording."}, monkeypatch, stored=None)
    assert code == 404, payload


def test_the_wire_carries_the_expectation() -> None:
    wire = UpdateConventionRequest().parse(
        bytes(UpdateConventionRequest(fqn=FQN, expected_content_hash="h-read")),
    )
    assert wire.expected_content_hash == "h-read"
