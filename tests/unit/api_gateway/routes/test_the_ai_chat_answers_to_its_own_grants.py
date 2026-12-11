"""The AI Chat's REST surface is gated by `chat:view` (read) and `chat:edit` (write) — ADR-120.

WHAT THIS DOES NOT COVER. The turn itself runs in claude-bridge, not here: a member who may not
write is refused THERE (`tests/unit/test_claude_bridge/test_chat_access.py`). And the public
snapshot view (`GET /shared/{token}`) is deliberately ungated — a link someone shared is readable
by whoever holds it, which is what a link is for.

Before this, every route below asked only "does the caller own this conversation": `chat:view`
and `chat:edit` could be ticked or not in the role matrix and nothing changed. Each route is
driven through the real router, with the real permission lattice behind a stub that grants only
what a case declares, and four answers are pinned per route:

  no grant                      -> 403, and the route's own storage call never happens
  the grant on this project     -> allowed
  the grant on another project  -> 403
  the OTHER chat action only    -> 403   (read and write are independent grants)

The project is the conversation's own, read from the stored row — never from the request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.authz_resolution import Grant
from api_gateway.routes.conversations import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

CALLER = "caller-1"
COMPANY = "co-1"
PROJECT = "p1"


@dataclass
class _Ts:
    seconds: int = 1
    nanos: int = 0


@dataclass
class _Conv:
    id: str = "c1"
    user_id: str = CALLER
    project_id: str = PROJECT
    title: str = "chat"
    is_snapshot: bool = False
    public_token: str = ""
    forked_from_conversation_id: str = ""
    forked_from_user_id: str = ""
    created_at: _Ts = field(default_factory=_Ts)
    updated_at: _Ts = field(default_factory=_Ts)


@dataclass
class _Msg:
    id: int = 1  # an integer on the wire: ConversationMessageOut.id
    conversation_id: str = "c1"
    user_id: str = CALLER
    project_id: str = PROJECT
    prompt_request_id: str = ""
    role: str = "user"
    kind: str = "user_message"
    content: str = "hi"
    payload_json: str = ""
    attachments_json: str = ""
    seq: int = 1
    turn_seq: int = 0
    created_at: _Ts = field(default_factory=_Ts)


@dataclass
class _Artifact:
    id: str = "a1"
    conversation_id: str = "c1"
    filename: str = "notes.txt"
    mime_type: str = "text/plain"
    size_bytes: int = 1
    sha256: str = ""
    message_seq: int = 0
    content: bytes = b"x"
    created_at: _Ts = field(default_factory=_Ts)


def _state(*, owner_id: str) -> MagicMock:
    state = MagicMock()
    state.get_project = AsyncMock(return_value=SimpleNamespace(project=SimpleNamespace(
        id=PROJECT, owner_id=owner_id, company_id=COMPANY,
    )))
    state.get_conversation = AsyncMock(return_value=SimpleNamespace(conversation=_Conv()))
    state.list_conversations = AsyncMock(return_value=SimpleNamespace(conversations=[_Conv()]))
    state.create_conversation = AsyncMock(return_value=SimpleNamespace(conversation=_Conv()))
    state.update_conversation = AsyncMock(return_value=SimpleNamespace(conversation=_Conv()))
    state.delete_conversation = AsyncMock(return_value=SimpleNamespace(deleted=True))
    # The window shape the servicer actually answers with (not just the rows):
    # the route reads four counters off it, and a stub without them would be a
    # different component than the one in production.
    state.list_conversation_messages = AsyncMock(return_value=SimpleNamespace(
        messages=[_Msg()], has_more_before=False, oldest_seq=1, latest_seq=1,
        total_count=1,
    ))
    state.append_conversation_message = AsyncMock(return_value=SimpleNamespace(message=_Msg()))
    state.append_conversation_messages = AsyncMock(return_value=SimpleNamespace(messages=[_Msg()]))
    state.create_conversation_artifact = AsyncMock(return_value=SimpleNamespace(artifact=_Artifact()))
    state.list_conversation_artifacts = AsyncMock(return_value=SimpleNamespace(artifacts=[_Artifact()]))
    state.get_conversation_artifact = AsyncMock(return_value=SimpleNamespace(artifact=_Artifact()))
    state.get_user_by_email = AsyncMock(return_value=SimpleNamespace(
        found=True, user=SimpleNamespace(id="someone-else"),
    ))
    state.fork_conversation = AsyncMock(return_value=SimpleNamespace(
        conversation=_Conv(id="fork", public_token="tok-2"),
    ))
    state.get_conversation_by_public_token = AsyncMock(return_value=SimpleNamespace(
        conversation=_Conv(id="snap", user_id="sharer", is_snapshot=True, public_token="tok"),
    ))
    state.batch_get_users = AsyncMock(return_value=SimpleNamespace(users=[]))
    return state


def _app(*, owner_id: str = "owner-x") -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.state = _state(owner_id=owner_id)
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = CALLER
        request.state.user_role = "user"
        request.state.company_id = COMPANY
        return await call_next(request)

    app.include_router(router)
    return app, pool


@dataclass(frozen=True)
class _Route:
    name: str
    method: str
    path: str
    body: dict[str, Any] | None
    action: str
    # The storage call the route exists to make; a refusal must come before it. None when
    # the route's only storage call is the conversation read that finds its project.
    rpc: str | None


ROUTES = [
    _Route("list", "GET", f"/api/v1/conversations?project_id={PROJECT}", None, "view", "list_conversations"),
    _Route("get", "GET", "/api/v1/conversations/c1", None, "view", None),
    _Route("messages", "GET", "/api/v1/conversations/c1/messages", None, "view", "list_conversation_messages"),
    _Route("artifacts", "GET", "/api/v1/conversations/c1/artifacts", None, "view", "list_conversation_artifacts"),
    _Route(
        "download", "GET", "/api/v1/conversations/c1/artifacts/a1/download", None, "view",
        "get_conversation_artifact",
    ),
    _Route("create", "POST", "/api/v1/conversations", {"project_id": PROJECT}, "edit", "create_conversation"),
    _Route("rename", "PATCH", "/api/v1/conversations/c1", {"title": "renamed"}, "edit", "update_conversation"),
    _Route("delete", "DELETE", "/api/v1/conversations/c1", None, "edit", "delete_conversation"),
    _Route(
        "append", "POST", "/api/v1/conversations/c1/messages",
        {"role": "user", "kind": "user_message", "content": "hi"}, "edit", "append_conversation_message",
    ),
    _Route(
        "append_batch", "POST", "/api/v1/conversations/c1/messages/batch",
        {"messages": [{"role": "user", "kind": "user_message"}]}, "edit", "append_conversation_messages",
    ),
    _Route(
        "artifact", "POST", "/api/v1/conversations/c1/artifacts",
        {"filename": "notes.txt", "content_b64": "eA=="}, "edit", "create_conversation_artifact",
    ),
    _Route(
        "share_email", "POST", "/api/v1/conversations/c1/share/email", {"email": "b@example.com"}, "edit",
        "fork_conversation",
    ),
    _Route("share_link", "POST", "/api/v1/conversations/c1/share/link", None, "edit", "fork_conversation"),
    _Route("import", "POST", "/api/v1/shared/tok/import", None, "edit", "fork_conversation"),
]


def _grant(action: str, scope: str = PROJECT) -> Grant:
    return Grant(resource_type="project_feature", scope_id=scope, feature="chat", action=action, effect=1)


async def _call(app: FastAPI, route: _Route) -> int:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.request(route.method, route.path, json=route.body)
    return response.status_code


def _other(action: str) -> str:
    return "edit" if action == "view" else "view"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.name)
class TestEveryChatRouteAsksForItsGrant:
    async def test_no_grant_is_refused_before_the_route_does_its_work(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=())
        app, pool = _app()
        assert await _call(app, route) == 403
        if route.rpc is not None:
            getattr(pool.state, route.rpc).assert_not_awaited()

    async def test_the_grant_on_this_project_is_enough(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=(_grant(route.action),))
        app, pool = _app()
        assert await _call(app, route) < 400
        if route.rpc is not None:
            getattr(pool.state, route.rpc).assert_awaited()

    async def test_the_grant_on_another_project_is_not(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=(_grant(route.action, scope="p2"),))
        app, _pool = _app()
        assert await _call(app, route) == 403

    async def test_the_other_chat_action_is_not(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=(_grant(_other(route.action)),))
        app, _pool = _app()
        assert await _call(app, route) == 403

    async def test_the_project_owner_needs_no_grant(
        self, route: _Route, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, grants=())
        app, _pool = _app(owner_id=CALLER)
        assert await _call(app, route) < 400


@pytest.mark.asyncio
async def test_the_project_is_the_conversations_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """A grant on the project a request NAMES does not open a conversation of another project."""
    stub_permissions(monkeypatch, grants=(_grant("view", scope="p2"),))
    app, pool = _app()
    pool.state.get_conversation.return_value = SimpleNamespace(conversation=_Conv(project_id=PROJECT))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/conversations/c1/messages?project_id=p2")
    assert response.status_code == 403
    pool.state.list_conversation_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_public_snapshot_stays_readable_without_a_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: the one route that must NOT ask — a shared link is read by whoever holds it."""
    stub_permissions(monkeypatch, grants=())
    app, _pool = _app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/shared/tok")
    assert response.status_code == 200


# A turn is authorised ONCE, by the bridge, when it starts (`chat:edit`, per turn). What the
# turn writes after its opening row — the answer as it streams, a question and its answer, the
# terminal row — is that turn's continuation. Refusing it because a grant was withdrawn mid-turn
# would cut the turn's history short of its terminal row: a conversation left open forever
# (ADR-043 I3), which Share then refuses with a 409. The opening row is the person's own words,
# and writing those is what `chat:edit` is.
_CONTINUATION = ("assistant_text", "tool_use", "question", "question_answered", "turn_complete", "error")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _CONTINUATION)
async def test_a_turns_continuation_is_kept_after_its_grant_is_withdrawn(
    kind: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch, grants=())
    app, pool = _app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        one = await client.post(
            "/api/v1/conversations/c1/messages", json={"role": "assistant", "kind": kind},
        )
        many = await client.post(
            "/api/v1/conversations/c1/messages/batch",
            json={"messages": [{"role": "assistant", "kind": kind}]},
        )
    assert one.status_code == 201, one.text
    assert many.status_code == 201, many.text
    pool.state.append_conversation_message.assert_awaited_once()
    pool.state.append_conversation_messages.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_batch_that_opens_a_turn_still_needs_chat_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_permissions(monkeypatch, grants=())
    app, pool = _app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/conversations/c1/messages/batch",
            json={"messages": [
                {"role": "assistant", "kind": "assistant_text"},
                {"role": "user", "kind": "user_message"},
            ]},
        )
    assert response.status_code == 403
    pool.state.append_conversation_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_continuation_is_still_the_owners_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeping a turn's rows never opens someone else's conversation."""
    from grpclib import GRPCError
    from grpclib.const import Status

    stub_permissions(monkeypatch, grants=(_grant("edit"), _grant("view")))
    app, pool = _app()
    # state-service answers GetConversation(conversation_id, user_id) with NOT_FOUND for a
    # conversation that is not the caller's — ownership is decided there, not in the gateway.
    pool.state.get_conversation.side_effect = GRPCError(Status.NOT_FOUND, "conversation not found")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/conversations/c1/messages", json={"role": "assistant", "kind": "turn_complete"},
        )
    assert response.status_code == 404
    pool.state.append_conversation_message.assert_not_awaited()
