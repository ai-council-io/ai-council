"""The AI Chat answers to `chat:view` (open it) and `chat:edit` (run a turn) — ADR-120.

WHAT THIS DOES NOT COVER. The chat's REST surface (listing, reading, renaming, sharing
conversations) is gated in api-gateway and pinned there
(`tests/unit/api_gateway/routes/test_the_ai_chat_answers_to_its_own_grants.py`). This module is
the bridge's half: the socket a person opens and the turn it asks for. A turn is the one action
the gateway cannot refuse — it runs `claude` on the host, and its rows reach the gateway later,
through a durable outbox the turn does not wait for — so the refusal has to happen HERE, before
anything runs or is persisted.

Before this, the bridge asked the gateway one question — may this person have the operator
profile — and nothing about whether they may use the chat at all. Every check here reads the
caller's own grants through the same lattice the gateway uses (`is_allowed`), with the same
bypass order: platform admin, company manager, project owner.
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from claude_bridge.chat_policy import ANALYST, OPERATOR
from claude_bridge.permissions_client import ChatAccess
from claude_bridge.project_resolver import ResolvedProject

from tests.unit.test_claude_bridge.test_chat_turn_e2e import (
    _ANSWER_TURN,
    _FakeConversations,
    _FakeRunner,
    _FakeWs,
    _run,
    _server,
    _session,
)
from tests.unit.test_claude_bridge.test_chat_turn_e2e import _allow_region as _allow_region

_PROJECT = "p1"


class _Permissions:
    """The bridge's permissions client, answering what a case declares."""

    def __init__(self, access: ChatAccess | None) -> None:
        self._access = access
        self.asked: list[tuple[str, str, bool]] = []

    async def chat_access(
        self, user_token: str, user_id: str, project_id: str, *, is_owner: bool,
    ) -> ChatAccess | None:
        self.asked.append((user_id, project_id, is_owner))
        return self._access

    async def aclose(self) -> None:
        return None


# --------------------------------------------------------------------------- #
# A turn needs chat:edit                                                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_reader_without_edit_is_refused_the_turn_before_anything_runs() -> None:
    convos = _FakeConversations()
    server = _server(convos)
    server._permissions = _Permissions(ChatAccess(view=True, edit=False, profile=ANALYST))  # type: ignore[assignment]  # noqa: SLF001
    runner = _FakeRunner(list(_ANSWER_TURN))
    ws = _FakeWs()

    await _run(server, ws, _session(runner))

    assert ws.codes() == ["forbidden"]
    assert "AI Chat · Edit" in ws.frames()[0]["message"]
    assert convos.rows == [], "a refused turn persists nothing — not even the user's message"
    assert runner.is_running is False


@pytest.mark.asyncio
async def test_a_writer_runs_the_turn() -> None:
    """Control: the same turn with the grant runs and persists."""
    convos = _FakeConversations()
    server = _server(convos)
    server._permissions = _Permissions(ChatAccess(view=True, edit=True, profile=ANALYST))  # type: ignore[assignment]  # noqa: SLF001
    ws = _FakeWs()

    await _run(server, ws, _session(_FakeRunner(list(_ANSWER_TURN))))

    assert "forbidden" not in ws.codes()
    assert convos.assistant_text() == "4"


@pytest.mark.asyncio
async def test_an_unanswerable_permission_question_refuses_the_turn_and_says_why() -> None:
    """The gateway could not be asked: nothing is known, so nothing runs — and the person is
    told it is a hiccup to retry, not that they lack a grant they may well hold."""
    convos = _FakeConversations()
    server = _server(convos)
    server._permissions = _Permissions(None)  # type: ignore[assignment]  # noqa: SLF001
    ws = _FakeWs()

    await _run(server, ws, _session(_FakeRunner(list(_ANSWER_TURN))))

    assert ws.codes() == ["permissions_unavailable"]
    assert convos.rows == []


@pytest.mark.asyncio
async def test_the_turn_asks_about_the_sessions_own_project_and_its_owner() -> None:
    server = _server(_FakeConversations())
    permissions = _Permissions(ChatAccess(view=True, edit=True, profile=ANALYST))
    server._permissions = permissions  # type: ignore[assignment]  # noqa: SLF001
    session = _session(_FakeRunner(list(_ANSWER_TURN)))
    session.project = ResolvedProject(
        project_id=_PROJECT, project_name="proj", project_path="/tmp/proj", owner_id="u1",
    )

    await _run(server, _FakeWs(), session)

    assert permissions.asked == [("u1", _PROJECT, True)]


# --------------------------------------------------------------------------- #
# Opening the chat needs chat:view                                              #
# --------------------------------------------------------------------------- #


class _SocketOpening:
    """A socket that sends its auth frame and records what the bridge answers."""

    def __init__(self, token: str) -> None:
        self.remote_address = ("10.0.0.7", 50000)
        self.request = None
        self._auth = json.dumps({"type": "auth", "token": token, "project_id": _PROJECT})
        self.sent: list[dict[str, Any]] = []

    async def recv(self) -> str:
        return self._auth

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    def __aiter__(self) -> _SocketOpening:
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration


class _Resolver:
    def __init__(self, owner_id: str = "someone-else") -> None:
        self._owner_id = owner_id

    async def resolve(self, project_id: str, user_token: str = "") -> ResolvedProject:
        return ResolvedProject(
            project_id=project_id, project_name="proj", project_path="/tmp/proj",
            owner_id=self._owner_id,
        )


class _NoFriends:
    async def resolve(self, _project_id: str, _token: str) -> tuple[()]:
        return ()


async def _open(access: ChatAccess | None, *, owner_id: str = "someone-else") -> tuple[list[dict[str, Any]], list[Any]]:
    """Open a chat and return (frames sent, profiles the session was registered with)."""
    server = _server(_FakeConversations())
    server._resolver = _Resolver(owner_id)  # type: ignore[assignment]  # noqa: SLF001
    server._friends = _NoFriends()  # type: ignore[assignment]  # noqa: SLF001
    server._permissions = _Permissions(access)  # type: ignore[assignment]  # noqa: SLF001
    registered: list[Any] = []

    async def _register(*_args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        # Reaching registration IS the answer "the chat may open"; stop there.
        registered.append(kwargs["profile"])
        raise RuntimeError("stop here")

    server._session_manager.register = _register  # type: ignore[method-assign]  # noqa: SLF001
    socket = _SocketOpening(server._mint_persistence_token("u1", company_id="co-1", role="user"))  # noqa: SLF001
    await server.handler(cast("Any", socket))
    return socket.sent, registered


@pytest.mark.asyncio
async def test_no_view_no_chat() -> None:
    frames, registered = await _open(ChatAccess(view=False, edit=False, profile=ANALYST))
    assert [f.get("code") for f in frames] == ["forbidden"]
    assert "AI Chat · View" in frames[0]["message"]
    assert registered == []


@pytest.mark.asyncio
async def test_view_opens_the_chat_with_the_profile_the_grants_give() -> None:
    _frames, registered = await _open(ChatAccess(view=True, edit=False, profile=OPERATOR))
    assert registered == [OPERATOR]


@pytest.mark.asyncio
async def test_an_unanswerable_permission_question_does_not_open_the_chat() -> None:
    frames, registered = await _open(None)
    assert [f.get("code") for f in frames] == ["permissions_unavailable"]
    assert registered == []
