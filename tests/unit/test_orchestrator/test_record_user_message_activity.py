"""Tests for the orchestrator's user_message persistence activity.

The question row used to be written by the two api-gateway submit handlers
(WS + REST) and by NOTHING else — so any submission path that bypassed them
(direct gRPC, a future route, a scheduled prompt) produced a transcript with
the answer but not the question, observed live 2026-08-06. Ownership moved to
the orchestrator: ``submit_user_prompt`` is the single choke point every path
funnels through, and this activity is its pen.

The row must be byte-identical to what the gateway wrote, because the UI and
the idempotency dedup in state-service ((task_id, prompt_request_id, kind,
turn_seq)) both read exactly these fields.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    AppendChatMessageResponse,
    ChatMessage,
)
from orchestrator_service.activities.record_user_message import (
    record_user_message,
)

from tests.unit.grpc_stub_seam import fake_create_stub

pytestmark = pytest.mark.asyncio


def _patch_stub(response: object):  # noqa: ANN202
    """Patch the state-service stub; return (context, stub, channel)."""
    stub = MagicMock()
    stub.append_chat_message = AsyncMock(return_value=response)
    channel = MagicMock()
    ctx = patch.multiple(
        "orchestrator_service.activities.record_user_message",
        create_stub=fake_create_stub(StateServiceStub=stub, channel=channel),
        close_channel_safely=AsyncMock(),
    )
    return ctx, stub, channel


class TestGuards:
    async def test_task_id_required(self) -> None:
        with pytest.raises(ValueError, match="task_id"):
            await record_user_message("", "user-1", "p-1", "hi")

    async def test_prompt_request_id_required(self) -> None:
        with pytest.raises(ValueError, match="prompt_request_id"):
            await record_user_message("task-1", "user-1", "", "hi")


class TestWrite:
    async def test_writes_one_user_message_row_in_the_gateway_s_shape(
        self,
    ) -> None:
        ctx, stub, _channel = _patch_stub(
            AppendChatMessageResponse(message=ChatMessage(id=7)),
        )
        with ctx:
            persisted = await record_user_message(
                "task-1",
                "user-1",
                "p-1",
                "fix the login bug",
                '["/a.txt"]',
            )

        assert persisted is True
        sent = stub.append_chat_message.await_args.args[0].message
        assert sent.task_id == "task-1"
        assert sent.user_id == "user-1"
        assert sent.prompt_request_id == "p-1"
        assert sent.role == "user"
        assert sent.kind == "user_message"
        assert sent.content == "fix the login bug"
        assert sent.attachments_json == '["/a.txt"]'
        # user_message is always the first row of its turn.
        assert sent.turn_seq == 0

    async def test_attachments_default_to_empty_string(self) -> None:
        ctx, stub, _channel = _patch_stub(
            AppendChatMessageResponse(message=ChatMessage(id=7)),
        )
        with ctx:
            await record_user_message("task-1", "user-1", "p-1", "hi")

        sent = stub.append_chat_message.await_args.args[0].message
        assert sent.attachments_json == ""

    async def test_a_skipped_write_is_not_an_error(self) -> None:
        """state-service returns an empty row when the task is gone or the
        owner mismatches — both benign for a history row; the turn itself
        has its own fate."""
        ctx, _stub, _channel = _patch_stub(AppendChatMessageResponse())
        with ctx:
            assert await record_user_message("t", "u", "p", "m") is False

    async def test_channel_closed_even_when_state_service_fails(self) -> None:
        stub = MagicMock()
        stub.append_chat_message = AsyncMock(side_effect=RuntimeError("down"))
        closer = AsyncMock()
        with (
            patch.multiple(
                "orchestrator_service.activities.record_user_message",
                create_stub=fake_create_stub(StateServiceStub=stub),
                close_channel_safely=closer,
            ),
            pytest.raises(RuntimeError),
        ):
            await record_user_message("t", "u", "p", "m")
        closer.assert_awaited_once()
