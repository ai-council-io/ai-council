"""A read of a knowledge entry or a rule that is not there reaches the caller as NOT_FOUND.

`get_knowledge` and `get_convention` answered an absent address with status OK and
`{"error": "... not found", "fqn": ...}`, and `graph_json_read` hands a payload back as an HTTP 200.
Measured 2026-10-14 on the stand, through the gateway: both routes answered 200 for an address
nobody holds. Who paid for it:

- the host worker's ground check (R-KR-16) read the 200 as an entry with an empty body and told
  the reviewer a verbatim quote from a rule was "not in the entry word for word" — a correct
  verdict ended `failed` with a false cause;
- `stage_knowledge_review_evidence` already branches on NOT_FOUND ("the entry is no longer in the
  knowledge base") and never saw one, so a vanished entry was staged as an empty body;
- an agent sweeping projects by status read "200 in all thirteen" as a cross-tenant leak
  (`knowledge/note/5fb386782f7649fe8b45ee4b8bc2a1d0`).

The two reads are twins, so both are pinned. Driven in two halves, as its delete sibling is
(`test_a_delete_that_deleted_nothing_says_so.py`): the real servicer over the real domain (only Neo4j
is a double) produces the status, and the real gateway route renders it.

Not covered: the write twins of `knowledge` (delete, provenance) still answer a missing entry as
data — named in the follow-up, not here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, ProjectEntityRequest
from fastapi import FastAPI, Request
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from httpx import ASGITransport, AsyncClient

PID = "p1"
ENTRY = f"{PID}::knowledge/note/nobody-wrote-this"
RULE = f"{PID}::convention/a-rule-nobody-has"
USER = "u-1"


class _Graph:
    """A graph that holds nothing, or one entry, and answers every other read with no rows."""

    def __init__(self, entry: dict[str, Any] | None = None) -> None:
        self.entry = entry

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        from graph_service.domain.knowledge.queries import GET_KNOWLEDGE_CYPHER

        if self.entry is not None and cypher == GET_KNOWLEDGE_CYPHER:
            return [self.entry]
        return []


def _servicer(graph: _Graph) -> Any:  # noqa: ANN401 — the servicer's type is the module's
    from graph_service.servicer import GraphServiceImpl

    return GraphServiceImpl(repository=graph)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_an_absent_entry_is_answered_not_found() -> None:
    with pytest.raises(GRPCError) as caught:
        await _servicer(_Graph()).get_knowledge(ProjectEntityRequest(project_id=PID, fqn=ENTRY))

    assert caught.value.status is Status.NOT_FOUND, (
        "a read of an entry nobody holds answered OK, and the gateway turns that into a 200"
    )
    assert ENTRY in str(caught.value.message), "the refusal does not name what was not found"


@pytest.mark.asyncio
async def test_the_short_address_every_surface_prints_is_named_in_full() -> None:
    with pytest.raises(GRPCError) as caught:
        await _servicer(_Graph()).get_knowledge(
            ProjectEntityRequest(project_id=PID, fqn=ENTRY.removeprefix(f"{PID}::")),
        )

    assert caught.value.status is Status.NOT_FOUND
    assert ENTRY in str(caught.value.message), (
        "the refusal must name the address the lookup used, so a reader can tell a wrong project "
        "from a wrong entry"
    )


@pytest.mark.asyncio
async def test_a_present_entry_is_still_read() -> None:
    """The control: the read that finds its entry keeps its payload."""
    answer = await _servicer(_Graph({"fqn": ENTRY, "type": "note", "title": "Cache"})).get_knowledge(
        ProjectEntityRequest(project_id=PID, fqn=ENTRY),
    )

    entry = json.loads(answer.json_payload)
    assert entry["fqn"] == ENTRY
    assert entry["title"] == "Cache"
    assert "error" not in entry


@pytest.mark.asyncio
async def test_an_absent_rule_is_answered_not_found() -> None:
    with pytest.raises(GRPCError) as caught:
        await _servicer(_Graph()).get_convention(ProjectEntityRequest(project_id=PID, fqn=RULE))

    assert caught.value.status is Status.NOT_FOUND, (
        "the read twin of delete_convention still answered a missing rule with status OK"
    )
    assert RULE in str(caught.value.message)


def _gateway(name: str, error: GRPCError | None, payload: dict[str, Any]) -> FastAPI:
    """The real routes, over a pool whose read refuses the way graph-service now does."""
    from api_gateway.routes import conventions as rule_routes
    from api_gateway.routes import knowledge as entry_routes

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        return await call_next(request)

    async def _read(_request: ProjectEntityRequest, **_: Any) -> DomainJsonResponse:
        if error is not None:
            raise error
        return DomainJsonResponse(json_payload=json.dumps(payload))

    class _GraphStub:
        pass

    setattr(_GraphStub, name, staticmethod(_read))

    class _Pool:
        graph = _GraphStub()

    app.state.grpc_pool = _Pool()
    for routes in (entry_routes, rule_routes):
        app.dependency_overrides[routes._view.dependency] = lambda: None  # noqa: SLF001
        app.include_router(routes.router)
    return app


@pytest.mark.parametrize(
    ("rpc", "path", "sentence"),
    [
        ("get_knowledge", f"knowledge/{ENTRY}", f"Knowledge entry not found: {ENTRY}"),
        ("get_convention", f"conventions/{RULE}", f"Convention not found: {RULE}"),
    ],
    ids=["entry", "rule"],
)
@pytest.mark.asyncio
async def test_the_gateway_answers_an_absent_address_with_404(
    rpc: str, path: str, sentence: str,
) -> None:
    app = _gateway(rpc, GRPCError(Status.NOT_FOUND, sentence), {})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.get(f"/api/v1/projects/{PID}/{path}")

    assert response.status_code == 404, (
        f"a read of an absent address answered {response.status_code}; every reader that "
        "branches on status took it for a found entry"
    )
    assert sentence in response.text, "the server's own sentence did not reach the caller"


@pytest.mark.asyncio
async def test_the_gateway_still_answers_a_found_entry_with_two_hundred() -> None:
    app = _gateway("get_knowledge", None, {"fqn": ENTRY, "title": "Cache", "author_ids": []})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.get(f"/api/v1/projects/{PID}/knowledge/{ENTRY}")

    assert response.status_code == 200, response.text
    assert response.json()["title"] == "Cache"
