"""The reader's base crosses the gateway untouched (ADR-233, BR-3.3).

The hook measures ``git merge-base HEAD <default branch>`` in the reader's tree and sends it as ``base``;
graph-service cuts the default line at it. The gateway's only duty is the hop: forward the value as sent,
and forward nothing when nothing was sent — an empty base is "the reader measured none", which reads the
default line by its stored fork, as before.

Asked over HTTP through the real router, so the query names the hooks send (``branch``, ``repo_id``,
``base``) are what is pinned, not the route function's signature.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from api_gateway.routes import conventions, entity_context, tickets
from api_gateway.routes.conventions import router
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient

PROJECT = "a1000000-0000-4000-8000-000000000001"
BASE = "0123456789abcdef0123456789abcdef01234567"
REPO = "b2000000-0000-4000-8000-000000000002"


class _FakeState:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


async def _forwarded(query: str) -> Any:  # noqa: ANN401
    asked: list[Any] = []

    async def _context(req: object) -> _FakeState:
        asked.append(req)
        return _FakeState(json_payload=json.dumps({}))

    async def _record(_req: object) -> None:
        return None

    app = FastAPI()
    app.state.grpc_pool = _FakeState(
        telemetry=_FakeState(record_client_hook_event=_record),
        graph=_FakeState(get_context_for_path=_context),
    )

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        return await call_next(request)

    # The route's permission gate is its own subject elsewhere; here only the parameters are.
    app.dependency_overrides[conventions._view.dependency] = lambda: None  # noqa: SLF001
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/projects/{PROJECT}/context-for-path?path=a.py&{query}")
    assert response.status_code == 200, response.text
    assert len(asked) == 1
    return asked[0]


@pytest.mark.asyncio
async def test_the_base_the_reader_sends_is_forwarded() -> None:
    forwarded = await _forwarded(f"branch=feat/x&repo_id={REPO}&base={BASE}&session_id=s1")

    assert forwarded.base == BASE
    assert (forwarded.branch, forwarded.repo_id) == ("feat/x", REPO), "control: the coordinates beside it"


@pytest.mark.asyncio
async def test_no_base_forwards_none() -> None:
    """The control, and every hook installed before the parameter existed."""
    forwarded = await _forwarded("branch=feat/x&session_id=s1")

    assert forwarded.base == ""
    assert forwarded.branch == "feat/x"


async def _listing_forwarded(query: str, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401
    """The knowledge listing, the MCP reader's road: what `ListKnowledgeRequest` the query became."""
    from api_gateway.routes.knowledge import router as knowledge_router

    from tests.unit.api_gateway.authz_stubs import stub_permissions

    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    asked: list[Any] = []

    async def _list(req: object) -> _FakeState:
        asked.append(req)
        return _FakeState(json_payload=json.dumps({"entries": [], "total": 0, "has_more": False}))

    app = FastAPI()
    async def _project(_req: object) -> _FakeState:
        return _FakeState(project=_FakeState(id=PROJECT, owner_id="o", company_id="co-1"))

    app.state.grpc_pool = _FakeState(
        graph=_FakeState(list_knowledge=_list), state=_FakeState(get_project=_project),
    )

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(knowledge_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/projects/{PROJECT}/knowledge?{query}")
    assert response.status_code == 200, response.text
    assert len(asked) == 1
    return asked[0]


@pytest.mark.asyncio
async def test_the_listing_forwards_the_base_beside_the_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    forwarded = await _listing_forwarded(f"branch=feat/x&repo_id={REPO}&task_id=t-7&base={BASE}", monkeypatch)

    assert forwarded.base == BASE
    assert (forwarded.branch, forwarded.repo_id, forwarded.task_id) == ("feat/x", REPO, "t-7"), (
        "control: the coordinates beside it"
    )


@pytest.mark.asyncio
async def test_a_listing_without_a_base_forwards_none(monkeypatch: pytest.MonkeyPatch) -> None:
    forwarded = await _listing_forwarded("branch=feat/x", monkeypatch)

    assert (forwarded.base, forwarded.branch) == ("", "feat/x")


async def _entry_forwarded(query: str, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401
    """One entry by address, the road `get_knowledge` takes: what `ProjectEntityRequest` the query became."""
    from api_gateway.routes.knowledge import router as knowledge_router

    from tests.unit.api_gateway.authz_stubs import stub_permissions

    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    asked: list[Any] = []

    async def _get(req: object) -> _FakeState:
        asked.append(req)
        return _FakeState(json_payload=json.dumps({"fqn": "k", "title": "t", "author_ids": []}))

    async def _project(_req: object) -> _FakeState:
        return _FakeState(project=_FakeState(id=PROJECT, owner_id="o", company_id="co-1"))

    async def _no_users(_req: object) -> _FakeState:
        return _FakeState(users=[])

    app = FastAPI()
    app.state.grpc_pool = _FakeState(
        graph=_FakeState(get_knowledge=_get),
        state=_FakeState(get_project=_project, get_users_by_ids=_no_users),
    )

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(knowledge_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/projects/{PROJECT}/knowledge/{PROJECT}::knowledge/note/n?{query}")
    assert response.status_code == 200, response.text
    assert len(asked) == 1
    return asked[0]


@pytest.mark.asyncio
async def test_one_entry_is_read_with_the_base_beside_the_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    forwarded = await _entry_forwarded(f"branch=feat/x&repo_id={REPO}&base={BASE}", monkeypatch)

    assert forwarded.base == BASE
    assert (forwarded.branch, forwarded.repo_id) == ("feat/x", REPO), "control: the coordinates beside it"


@pytest.mark.asyncio
async def test_one_entry_without_a_base_forwards_none(monkeypatch: pytest.MonkeyPatch) -> None:
    forwarded = await _entry_forwarded("branch=feat/x", monkeypatch)

    assert (forwarded.base, forwarded.branch) == ("", "feat/x")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "path", "rpc", "payload"),
    [(entity_context.router, "entity-context/file/a.py", "get_entity_context", "{}"),
     (tickets.router, "tickets/42", "get_ticket_detail", '{"ticket": {"external_id": "42"}}')],
)
@pytest.mark.parametrize("line", [("", "", ""), ("feat/x", REPO, BASE)])
async def test_context_and_ticket_forward_the_reader_line(
    route: APIRouter, path: str, rpc: str, payload: str, line: tuple[str, str, str],
) -> None:
    answer = AsyncMock(return_value=_FakeState(json_payload=payload))
    app = FastAPI()
    app.include_router(route)
    app.state.grpc_pool = _FakeState(
        graph=_FakeState(**{rpc: answer}),
        state=_FakeState(get_project=AsyncMock(return_value=_FakeState(project=_FakeState(path="")))),
    )

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        return await call_next(request)

    branch, repo_id, base = line
    params: dict[str, str] = {"branch": branch, "repo_id": repo_id, "base": base} if branch else {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/v1/projects/{PROJECT}/{path}", params=params)
    assert response.status_code == 200, response.text
    answer.assert_awaited_once()
    sent = answer.await_args
    assert sent is not None
    request = sent.args[0]
    decoded = type(request)().parse(bytes(request))
    assert decoded.caller_user_id == "u1"
    assert (decoded.branch, decoded.repo_id, decoded.base) == line


async def _rag_forwarded(path: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """The brief and the rule check go to rag-service: what request the body became there."""
    from ai_council_proto.ai_council.rag.v1 import BriefMeOnResponse, CheckConventionsResponse
    from api_gateway.routes.enforcement import router as enforcement_router

    asked: list[Any] = []

    async def _brief(req: object) -> BriefMeOnResponse:
        asked.append(req)
        return BriefMeOnResponse()

    async def _check(req: object) -> CheckConventionsResponse:
        asked.append(req)
        return CheckConventionsResponse()

    async def _project(_req: object) -> _FakeState:
        return _FakeState(project=_FakeState(id=PROJECT, owner_id="o", company_id="co-1"))

    app = FastAPI()
    app.state.grpc_pool = _FakeState(
        rag=_FakeState(brief_me_on=_brief, check_conventions_before_editing=_check),
        state=_FakeState(get_project=_project),
    )

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]
        # A platform admin passes the body-supplied project gate; the gate is its own subject elsewhere.
        request.state.user_id = "u1"
        request.state.user_role = "admin"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(enforcement_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(path, json={"project_id": PROJECT, **body})
    assert response.status_code == 200, response.text
    assert len(asked) == 1
    return asked[0]


@pytest.mark.asyncio
async def test_the_brief_forwards_the_base_beside_the_branch() -> None:
    forwarded = await _rag_forwarded(
        "/api/v1/brief-me-on", {"target": "a.py", "branch": "feat/x", "repo": REPO, "base": BASE},
    )

    assert forwarded.base == BASE
    assert (forwarded.branch, forwarded.repo_id) == ("feat/x", REPO), "control: the coordinates beside it"


@pytest.mark.asyncio
async def test_the_rule_check_forwards_the_base_beside_the_branch() -> None:
    forwarded = await _rag_forwarded(
        "/api/v1/check-conventions", {"paths": ["a.py"], "branch": "feat/x", "repo": REPO, "base": BASE},
    )

    assert forwarded.base == BASE
    assert (forwarded.branch, forwarded.repo_id) == ("feat/x", REPO), "control: the coordinates beside it"


@pytest.mark.asyncio
async def test_a_brief_without_a_base_forwards_none() -> None:
    forwarded = await _rag_forwarded("/api/v1/brief-me-on", {"target": "a.py", "branch": "feat/x"})

    assert (forwarded.base, forwarded.branch) == ("", "feat/x")
