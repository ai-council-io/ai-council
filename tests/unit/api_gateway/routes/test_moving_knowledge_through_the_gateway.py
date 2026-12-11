"""`POST /projects/{id}/knowledge/{fqn}/move` — the gateway's two jobs, driven (ADR-116).

The gateway decides nothing about knowledge. It does two things the domain cannot:

1. **The edit gate.** The route sits behind `knowledge:edit` like every other write. A caller
   without it is refused and graph-service is not asked at all.
2. **The admin half of "author or admin".** Whether the caller administers the project —
   platform admin, project owner, company manager — is a fact about roles, and roles live
   here. It travels as `caller_may_move_any`; the author half is graph-service's, because it
   owns `author_ids`.

Every test below runs the real router behind the real gate. The one flag a silent default
would invert is `caller_may_move_any`, so it is asserted in both directions for each of the
three ways to hold it.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, MoveKnowledgeRequest
from api_gateway.routes.knowledge import router as knowledge_router
from fastapi import FastAPI, Request
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import GRPCError

_PROJECT = "11111111-1111-1111-1111-111111111111"
_REPO = "22222222-2222-2222-2222-222222222222"
_FQN = "knowledge/note/misfiled"
_URL = f"/api/v1/projects/{_PROJECT}/knowledge/{_FQN}/move"
_BODY = {"anchors": [{"repo_id": _REPO, "branch": "PROJ-10831"}]}
_CALLER = "caller-1"


class _Graph:
    """Records every MoveKnowledge it is asked for, answers with what it was given."""

    def __init__(self, *, answer: dict[str, Any] | None = None,
                 refuse: GRPCError | None = None) -> None:
        self.requests: list[MoveKnowledgeRequest] = []
        self._answer = answer or {"fqn": _FQN, "moved": True,
                                  "anchored_before": ["PROJ-10853"],
                                  "anchored_branches": ["PROJ-10831"]}
        self._refuse = refuse

    async def move_knowledge(self, request: MoveKnowledgeRequest) -> DomainJsonResponse:
        self.requests.append(request)
        if self._refuse is not None:
            raise self._refuse
        return DomainJsonResponse(json_payload=json.dumps(self._answer))


def _app(
    graph: _Graph,
    monkeypatch: pytest.MonkeyPatch,
    *,
    allowed: bool = True,
    role: str = "user",
    owner: str = "someone-else",
    manager: bool = False,
) -> FastAPI:
    from api_gateway.authz_cache import permission_cache

    async def _decide(_pool: object, **_kwargs: Any) -> bool:  # noqa: ANN401
        return allowed

    async def _effective(_pool: object, user_id: str, company_id: str) -> Any:  # noqa: ANN401
        assert (user_id, company_id) == (_CALLER, "co-1")
        return MagicMock(is_company_manager=manager)

    monkeypatch.setattr(permission_cache, "check", _decide)
    monkeypatch.setattr(permission_cache, "get_effective", _effective)

    app = FastAPI()
    pool = MagicMock()
    pool.graph = graph
    project = MagicMock(id=_PROJECT, owner_id=owner, company_id="co-1")
    pool.state.get_project = AsyncMock(return_value=MagicMock(project=project))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = _CALLER
        request.state.user_role = role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(knowledge_router)
    return app


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


@pytest.mark.asyncio
async def test_without_the_edit_grant_nothing_is_moved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()
    app = _app(graph, monkeypatch, allowed=False)

    async with _client(app) as client:
        response = await client.post(_URL, json=_BODY)

    assert response.status_code == 403
    assert graph.requests == [], "a refused caller must not reach graph-service"


@pytest.mark.asyncio
async def test_the_measured_target_and_the_caller_reach_the_service_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The positive control for the refusal above, and the hop check: every field the
    domain decides by arrives, and an ordinary member is NOT marked as an admin."""
    graph = _Graph()
    app = _app(graph, monkeypatch)

    async with _client(app) as client:
        response = await client.post(_URL, json=_BODY)

    assert response.status_code == 200
    assert response.json()["anchored_branches"] == ["PROJ-10831"]
    [sent] = graph.requests
    assert sent.project_id == _PROJECT
    assert sent.fqn == _FQN
    assert sent.caller_user_id == _CALLER
    assert sent.caller_may_move_any is False
    assert [(a.repo_id, a.branch, a.commit_sha) for a in sent.anchors] == [
        (_REPO, "PROJ-10831", ""),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "owner", "manager"),
    [
        pytest.param("admin", "someone-else", False, id="platform-admin"),
        pytest.param("user", _CALLER, False, id="project-owner"),
        pytest.param("user", "someone-else", True, id="company-manager"),
    ],
)
async def test_each_kind_of_project_admin_may_move_any_entry(
    role: str, owner: str, manager: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()
    app = _app(graph, monkeypatch, role=role, owner=owner, manager=manager)

    async with _client(app) as client:
        response = await client.post(_URL, json=_BODY)

    assert response.status_code == 200
    assert graph.requests[0].caller_may_move_any is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "http"),
    [
        (GRPCStatus.PERMISSION_DENIED, 403),
        (GRPCStatus.FAILED_PRECONDITION, 409),
        (GRPCStatus.NOT_FOUND, 404),
        (GRPCStatus.INVALID_ARGUMENT, 400),
    ],
)
async def test_a_refusal_keeps_its_status_and_the_services_own_words(
    status: GRPCStatus, http: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph(refuse=GRPCError(status, "the domain's sentence"))
    app = _app(graph, monkeypatch)

    async with _client(app) as client:
        response = await client.post(_URL, json=_BODY)

    assert response.status_code == http
    assert "the domain's sentence" in response.text


@pytest.mark.asyncio
async def test_a_body_with_no_target_is_refused_before_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _Graph()
    app = _app(graph, monkeypatch)

    async with _client(app) as client:
        response = await client.post(_URL, json={"anchors": []})

    assert response.status_code == 422
    assert graph.requests == []


@pytest.mark.asyncio
async def test_an_admin_check_that_cannot_be_answered_is_not_an_admin(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Fails closed, and says why in the log: an authz outage must not turn every member
    into somebody allowed to move anybody's entry."""
    from api_gateway.authz_cache import permission_cache

    graph = _Graph()
    app = _app(graph, monkeypatch)

    async def _down(*_a: Any, **_k: Any) -> Any:  # noqa: ANN401
        raise RuntimeError("authz-service unreachable")

    monkeypatch.setattr(permission_cache, "get_effective", _down)

    async with _client(app) as client:
        response = await client.post(_URL, json=_BODY)

    assert response.status_code == 200
    assert graph.requests[0].caller_may_move_any is False
    assert "authz-service unreachable" in caplog.text
