"""The bridge writes and asks AS the person it validated at connect — tenant and role included.

ADR-120 put the AI Chat behind grants read in the caller's company. The bridge re-mints a token
for every write ("rock-solid tokens"), and it minted ``sub`` alone, so the gateway read every such
token as a member of NO company and every tenant-scoped gate refused it. Measured live 2026-09-21
on a member of the default company: the turn ran and answered, and all three of its rows were
dropped terminally ("gateway 404: Project not found") — the member's chat kept no history at all.
The per-turn permission question rode the same token, so once its 60 s cache entry aged out it
read no grants and refused every turn — the admin's included, whose role the token did not carry.

WHAT THIS DOES NOT COVER. A row queued by a bridge older than the tenant columns carries no tenant
and is delivered with none — the upgrade window is the seconds a queue takes to drain.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.auth import AuthInfo, validate_jwt
from claude_bridge.chat_policy import ANALYST
from claude_bridge.permissions_client import ChatAccess

from tests.unit.test_claude_bridge.test_chat_turn_e2e import (
    _ANSWER_TURN,
    _drain,
    _FakeConversations,
    _FakeRunner,
    _FakeWs,
    _run,
    _server,
    _session,
)
from tests.unit.test_claude_bridge.test_chat_turn_e2e import _allow_region as _allow_region

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"
_ME = AuthInfo(user_id="u1", email="u@e.test", role="user", company_id="co-1")


class _Recording(_FakeConversations):
    """The conversation API, remembering the token each call carried."""

    def __init__(self) -> None:
        super().__init__()
        self.tokens: list[str] = []

    async def list_messages(self, cid: str, tok: str) -> list[dict[str, Any]]:
        self.tokens.append(tok)
        return await super().list_messages(cid, tok)

    async def append_message(self, cid: str, tok: str, **row: Any) -> None:  # noqa: ANN401
        self.tokens.append(tok)
        await super().append_message(cid, tok, **row)


class _AskedAs:
    """The permissions client, remembering the token each question carried."""

    def __init__(self) -> None:
        self.tokens: list[str] = []

    async def chat_access(
        self, user_token: str, _user_id: str, _project_id: str, *, is_owner: bool,  # noqa: ARG002
    ) -> ChatAccess:
        self.tokens.append(user_token)
        return ChatAccess(view=True, edit=True, profile=ANALYST)

    async def aclose(self) -> None:
        return None


def _as_who(token: str) -> tuple[str, str, str]:
    auth = validate_jwt(token, _SECRET)
    return auth.user_id, auth.company_id, auth.role


def _my_session(runner: _FakeRunner) -> Any:  # noqa: ANN401
    session = _session(runner)
    session.auth = _ME
    return session


@pytest.mark.asyncio
async def test_every_row_of_a_turn_is_written_as_the_session() -> None:
    convos = _Recording()
    server = _server(convos)
    await _run(server, _FakeWs(), _my_session(_FakeRunner(list(_ANSWER_TURN))))

    assert convos.appended, "the turn persisted nothing — the test would pass vacuously"
    assert {_as_who(t) for t in convos.tokens} == {("u1", "co-1", "user")}


@pytest.mark.asyncio
async def test_the_permission_question_of_a_turn_is_asked_as_the_session() -> None:
    server = _server(_Recording())
    asked = _AskedAs()
    server._permissions = asked  # type: ignore[assignment]  # noqa: SLF001
    await _run(server, _FakeWs(), _my_session(_FakeRunner(list(_ANSWER_TURN))))

    assert asked.tokens, "the turn never asked — the test would pass vacuously"
    assert {_as_who(t) for t in asked.tokens} == {("u1", "co-1", "user")}


@pytest.mark.asyncio
async def test_a_platform_admin_is_written_as_one() -> None:
    """The role travels too: without it an admin's writes read as a plain member of no company."""
    convos = _Recording()
    server = _server(convos)
    session = _my_session(_FakeRunner(list(_ANSWER_TURN)))
    session.auth = AuthInfo(user_id="u9", email="a@e.test", role="admin", company_id="")
    await _run(server, _FakeWs(), session)

    assert {_as_who(t) for t in convos.tokens} == {("u9", "", "admin")}


@pytest.mark.asyncio
async def test_the_transcript_is_read_as_the_session() -> None:
    convos = _Recording()
    server = _server(convos)
    await server._load_transcript(_my_session(_FakeRunner([])), "c1")  # noqa: SLF001

    assert [_as_who(t) for t in convos.tokens] == [("u1", "co-1", "user")]


@pytest.mark.asyncio
async def test_a_queued_row_is_delivered_as_the_writer_it_was_queued_for() -> None:
    """The outbox outlives the session: the tenant and role are stored with the row, not read
    from a session that may be gone by the time the row is delivered."""
    convos = _Recording()
    server = _server(convos)
    await server._outbox.enqueue(  # noqa: SLF001
        conversation_id="c1", user_id="u7", company_id="co-7", writer_role="admin",
        role="assistant", kind="assistant_text", content="x", prompt_request_id="r", turn_seq=1,
    )
    await _drain(server)

    assert [_as_who(t) for t in convos.tokens] == [("u7", "co-7", "admin")]
