"""The defect register's route carries the reader's line and the ask for rows to graph-service, and hands
graph-service's counts and rows back whole (ADR-234, DF-7.7).

Through the real router in a FastAPI app, so the response model filters the answer the way it does in production: a
key the model did not declare would be dropped here, not in a test double. The answer sent back is the one
`defect_register.read_defect_register` builds, so the model is checked against its producer's shape.

WHAT TURNS THESE RED: a reader coordinate or `rows` left off the request; a count or a row field the response model
drops; rows sent back as an empty list when they were not asked for.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from api_gateway.routes import defects
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from graph_service.domain.knowledge import defect_tags

PID = "11111111-1111-1111-1111-111111111111"
_ROW = {
    "fqn": f"{PID}::knowledge/note/aaaaaaaa1111", "title": "Defect: the list is empty — ui",
    "tags": ["defect", "defect-status-open", "defect-severity-major", "defect-component-ui"],
    "created_at": "2026-12-07T10:00:00Z", "updated_at": "2026-12-07T11:30:00.000000000+00:00",
}


def _client(answer: dict[str, Any]) -> tuple[TestClient, AsyncMock]:
    app = FastAPI()

    @app.middleware("http")
    async def _user(request: Request, call_next: Any) -> Any:  # noqa: ANN401 — Starlette's handler
        request.state.user_id = "u-1"
        return await call_next(request)

    app.include_router(defects.router)
    rpc = AsyncMock(return_value=type("R", (), {"json_payload": json.dumps(answer)})())
    app.state.grpc_pool = MagicMock()
    app.state.grpc_pool.graph.get_defect_register = rpc
    return TestClient(app), rpc


def _sent(rpc: AsyncMock) -> Any:  # noqa: ANN401 — the request message the route built
    call = rpc.await_args
    assert call is not None, "the route never reached graph-service"
    return call.args[0]


def _answer(*, rows: bool) -> dict[str, Any]:
    """What graph-service's `read_defect_register` sends: its counts, and the rows only when asked."""
    out: dict[str, Any] = {"counts": defect_tags.register_counts([_ROW["tags"]])}
    if rows:
        out["rows"] = [_ROW]
    return out


def test_the_reader_s_line_and_the_ask_for_rows_travel() -> None:
    client, rpc = _client(_answer(rows=True))
    response = client.get(
        f"/api/v1/projects/{PID}/defects",
        params={"rows": "true", "branch": "feature/x", "repo_id": "r-1", "base": "abc123", "task_id": "t-1"},
    )
    assert response.status_code == 200
    sent = _sent(rpc)
    assert (sent.project_id, sent.caller_user_id, sent.branch, sent.repo_id, sent.base, sent.task_id, sent.rows) == (
        PID, "u-1", "feature/x", "r-1", "abc123", "t-1", True,
    )


def test_the_counts_and_rows_come_back_whole() -> None:
    answer = _answer(rows=True)
    client, _ = _client(answer)
    body = client.get(f"/api/v1/projects/{PID}/defects", params={"rows": "true"}).json()
    assert body == answer


def test_rows_not_asked_are_not_an_empty_list() -> None:
    client, rpc = _client(_answer(rows=False))
    body = client.get(f"/api/v1/projects/{PID}/defects").json()
    assert _sent(rpc).rows is False
    assert body["rows"] is None, "not asked reads as null, never as a register with no rows"
    assert body["counts"]["by_status"]["open"] == 1
