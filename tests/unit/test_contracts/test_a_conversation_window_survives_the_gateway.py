"""The window's counters reach the reader, or the window lies about itself.

``response_model`` is a filter, not documentation: a key the servicer returns
and ``ConversationMessagesResponse`` does not declare is dropped between the
two services with nothing failing. These counters are the whole reason the AI
chat can tell "this is the start of the conversation" from "this is where the
window ends" — the distinction production did not have on 2026-10-21, when a
transcript past 1 000 rows simply lost its head
(``knowledge/note/6c4971f1192541d3b1beaa61bc21805e``).

Two questions, two instruments, because one does not answer the other
(``knowledge/decision/6b26d93655c64f02a20e302f0b29bd58``):

* **declared** — the expected set is COMPUTED by running the real servicer and
  reading what it emitted, never by listing field names here;
* **carried** — a round trip through the real route, asserting the VALUES
  arrive. A mapper that declares a field and always sends a default passes the
  first question and fails the reader.

The scenario matters as much as the shape: the counters are only non-default
on a window that HIDES something, so the producer is asked on a transcript
longer than the window. Asked on a short one, every counter is a default,
``to_dict`` omits it, and the subtraction has nothing to compare.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import betterproto
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ListConversationMessagesRequest,
)
from api_gateway.routes.conversations import router
from api_gateway.schemas.conversations import ConversationMessagesResponse
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from state_service.conversation_message_storage import ConversationTranscriptPage
from state_service.models import ConversationMessage
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

from tests.unit.api_gateway.authz_stubs import stub_permissions

CONVERSATION = "conv-1"
#: A conversation longer than the window it is read through — the only state
#: in which the counters carry anything.
TOTAL_ROWS = 1_086
WINDOW = 200


@dataclass
class _Row:
    """One persisted row, as the ORM hands it to the servicer's mapper."""

    seq: int
    id: int = 1
    conversation_id: str = CONVERSATION
    user_id: str = "user-1"
    project_id: str = "project-1"
    prompt_request_id: str = "turn-9"
    role: str = "assistant"
    kind: str = "assistant_text"
    content: str = "the answer"
    payload: dict[str, Any] | None = None
    attachments: list[Any] | None = None
    turn_seq: int = 1
    created_at: datetime = field(
        default_factory=lambda: datetime(2026, 10, 21, 8, 12, tzinfo=UTC),
    )


class _RepoWithALongConversation:
    """A repository whose conversation does not fit the window it is read through."""

    async def list_conversation_messages(
        self, *, conversation_id: str, user_id: str | None = None,
        limit: int = 1000, before_seq: int = 0, since_seq: int = 0,
    ) -> ConversationTranscriptPage:
        oldest = TOTAL_ROWS - limit + 1
        rows = [_Row(seq=s, id=s) for s in range(oldest, TOTAL_ROWS + 1)]
        return ConversationTranscriptPage(
            # The servicer's mapper reads these fields off an ORM row; the
            # stand-in carries exactly them.
            messages=cast("list[ConversationMessage]", rows),
            has_more_before=True,
            oldest_seq=oldest,
            latest_seq=TOTAL_ROWS,
            total_count=TOTAL_ROWS,
        )


async def _servicer_answer(limit: int = WINDOW) -> Any:
    servicer = StateServiceImpl(cast("StateRepository", _RepoWithALongConversation()))
    return await servicer.list_conversation_messages(
        ListConversationMessagesRequest(
            conversation_id=CONVERSATION, user_id="user-1", limit=limit,
        ),
    )


@pytest.mark.asyncio
async def test_every_key_the_servicer_emits_is_declared_at_the_gateway() -> None:
    answer = await _servicer_answer()
    emitted = set(answer.to_dict(casing=betterproto.Casing.SNAKE).keys())  # type: ignore[call-arg]

    # The window must actually hide something, or the producer emits nothing
    # to compare and this test cannot answer wrongly.
    assert "has_more_before" in emitted, "the scenario stopped exercising the counters"

    dropped = emitted - set(ConversationMessagesResponse.model_fields)
    assert dropped == set(), (
        f"the conversation window's {sorted(dropped)} is dropped at the gateway"
    )


def _make_app() -> FastAPI:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_conversation = AsyncMock(return_value=SimpleNamespace(
        conversation=SimpleNamespace(
            id=CONVERSATION, user_id="user-1", project_id="project-1",
        ),
    ))
    state.get_project = AsyncMock(return_value=SimpleNamespace(project=SimpleNamespace(
        id="project-1", owner_id="user-1", company_id="co-1",
    )))

    async def _list(req: ListConversationMessagesRequest) -> Any:
        return await StateServiceImpl(
            cast("StateRepository", _RepoWithALongConversation()),
        ).list_conversation_messages(req)

    state.list_conversation_messages = AsyncMock(side_effect=_list)
    pool.state = state
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        request.state.user_role = "user"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app


@pytest.mark.asyncio
async def test_the_reader_is_told_how_much_sits_above_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "chat")])
    app = _make_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get(
            f"/api/v1/conversations/{CONVERSATION}/messages", params={"limit": WINDOW},
        )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["messages"]) == WINDOW
    # The values, not merely the keys: a mapper that always sends defaults
    # satisfies the declaration test and still leaves the reader blind.
    assert body["has_more_before"] is True
    assert body["oldest_seq"] == TOTAL_ROWS - WINDOW + 1
    assert body["latest_seq"] == TOTAL_ROWS
    assert body["total_count"] == TOTAL_ROWS


@pytest.mark.asyncio
async def test_the_cursors_reach_the_servicer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch, allow=[("project_feature", "chat")])
    app = _make_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        await client.get(
            f"/api/v1/conversations/{CONVERSATION}/messages",
            params={"before_seq": 500, "limit": WINDOW},
        )
        await client.get(
            f"/api/v1/conversations/{CONVERSATION}/messages", params={"since_seq": 1_000},
        )

    pool = app.state.grpc_pool
    sent = [call.args[0] for call in pool.state.list_conversation_messages.call_args_list]
    # A cursor the route accepts and does not forward reads as a tail — the
    # page-back button would then hand back the same window forever.
    assert [(r.before_seq, r.since_seq) for r in sent] == [(500, 0), (0, 1_000)]
