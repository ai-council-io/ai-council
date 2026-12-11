"""A refused convention delete reaches the caller as a STATUS, not as a receipt.

Reported with its sibling on 2026-10-13. `delete_convention` answered a rule nobody could find
with `{"deleted": false, "already_deleted": false, "restorable": true}` and no `error` key, and
`graph_json_write` hands a payload back as an HTTP 200. So:

- the UI's mutation (`useDeleteConvention`) resolved, `onSuccess` ran, and the page toasted
  "Convention deleted" for a rule it had not deleted;
- the MCP tool had to guess not-found from a falsy flag, and said "not found" for every other
  reason a delete can fail;
- a refused draft delete ("Cannot delete another user's draft") travelled the same way, so a
  403 arrived as a success too.

`update_convention` has answered NOT_FOUND since ADR-148, with a comment saying exactly why; its
sibling was the unfixed twin. Both refusals are now statuses: NOT_FOUND and PERMISSION_DENIED,
which the gateway's one table (`api_gateway/grpc_errors.py`) renders as 404 and 403 carrying the
server's own sentence.

Driven in two halves, because no single layer can answer for both: the real servicer over a
real domain (only Neo4j is a double) produces the status, and the real gateway route renders it.

Not covered here: the MCP tool's rendering of those statuses
(`tests/unit/test_mcp_server/test_a_refused_convention_delete_is_explained.py`) and the UI's
toast, which reads `extractApiError` on the mutation's error path.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import DeleteConventionRequest, DomainJsonResponse
from fastapi import FastAPI, Request
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from httpx import ASGITransport, AsyncClient

PID = "p1"
FQN = f"{PID}::convention/a-rule-nobody-has"
USER = "u-1"
OWNER = "u-owner"


class _Graph:
    """A graph that holds one rule, or none, and remembers what it was asked."""

    def __init__(self, node: dict[str, Any] | None) -> None:
        self.node = node
        self.asked: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.asked.append(cypher)
        if self.node is None:
            return []
        if "RETURN c.is_draft AS is_draft" in cypher:
            return [self.node]
        if "SET c.enabled = 'false'" in cypher:
            return [{"deleted": 1, "was_enabled": "true", "deleted_at": "2026-10-13"}]
        return [{"fqn": FQN, "name": "A rule", "scope": "project", "enabled": "true"}]


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def emit(self, **row: Any) -> None:  # noqa: ANN401
        self.rows.append(row)


async def _delete(graph: _Graph, audit: _Audit, *, caller: str) -> DomainJsonResponse:
    from graph_service.servicer import GraphServiceImpl

    return await GraphServiceImpl(
        repository=graph,  # type: ignore[arg-type]
        audit=audit,  # type: ignore[arg-type]
    ).delete_convention(
        DeleteConventionRequest(project_id=PID, fqn=FQN, caller_user_id=caller),
    )


@pytest.mark.asyncio
async def test_a_rule_that_is_not_there_is_answered_not_found() -> None:
    graph, audit = _Graph(None), _Audit()

    with pytest.raises(GRPCError) as caught:
        await _delete(graph, audit, caller=USER)

    assert caught.value.status is Status.NOT_FOUND, (
        "a delete of a rule nobody found answered OK, and the gateway turns that into a 200"
    )
    assert FQN in str(caught.value.message), "the refusal does not name what was not found"
    assert audit.rows == [], "a delete that deleted nothing was filed in the audit trail"


@pytest.mark.asyncio
async def test_another_persons_draft_is_answered_permission_denied() -> None:
    graph, audit = _Graph({"is_draft": "true", "draft_owner_id": OWNER}), _Audit()

    with pytest.raises(GRPCError) as caught:
        await _delete(graph, audit, caller=USER)

    assert caught.value.status is Status.PERMISSION_DENIED
    assert "draft" in str(caught.value.message), (
        "the status carries no sentence, so the caller cannot tell whose draft it was"
    )
    assert audit.rows == []


@pytest.mark.asyncio
async def test_a_live_rule_is_still_deleted_and_filed() -> None:
    """The control: the success path keeps its 200 and its audit row."""
    graph, audit = _Graph({"is_draft": None, "draft_owner_id": None}), _Audit()

    answer = await _delete(graph, audit, caller=USER)

    result = json.loads(answer.json_payload)
    assert result["deleted"] is True
    assert result["restorable"] is True
    assert [row["action"] for row in audit.rows] == ["delete"]


def _gateway(error: GRPCError | None) -> FastAPI:
    """The real route, over a pool whose delete refuses the way graph-service now does."""
    from api_gateway.routes import conventions as routes

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        return await call_next(request)

    async def _call(_request: DeleteConventionRequest, **_: Any) -> DomainJsonResponse:
        if error is not None:
            raise error
        return DomainJsonResponse(json_payload=json.dumps({"fqn": FQN, "deleted": True}))

    class _GraphStub:
        delete_convention = staticmethod(_call)

    class _Pool:
        graph = _GraphStub()

    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app


@pytest.mark.parametrize(
    ("status", "sentence", "expected"),
    [
        (Status.NOT_FOUND, f"Convention not found: {FQN}", 404),
        (Status.PERMISSION_DENIED, "Cannot delete another user's draft", 403),
    ],
    ids=["not-found", "another-persons-draft"],
)
@pytest.mark.asyncio
async def test_the_gateway_renders_the_refusal_as_its_own_status(
    status: Status, sentence: str, expected: int,
) -> None:
    app = _gateway(GRPCError(status, sentence))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.delete(f"/api/v1/projects/{PID}/conventions/{FQN}")

    assert response.status_code == expected, (
        f"a refused delete answered {response.status_code}; the UI reads the status and "
        "toasts a success on anything below 400"
    )
    assert sentence in response.text, "the server's own sentence did not reach the caller"


@pytest.mark.asyncio
async def test_the_gateway_still_answers_a_real_delete_with_two_hundred() -> None:
    app = _gateway(None)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.delete(f"/api/v1/projects/{PID}/conventions/{FQN}")

    assert response.status_code == 200, response.text
    assert response.json()["deleted"] is True
