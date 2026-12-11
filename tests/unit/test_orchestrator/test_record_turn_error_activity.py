"""Tests for the orchestrator's turn-terminalization activity.

agent-gateway guarantees a terminal row for every turn it managed to ARM. This
activity covers the other side of that boundary — a dispatch that never reached
the agent at all (nobody connected, agent-gateway unreachable, duplicate id).
Nothing on the gateway side can speak for such a turn, so without this the
user's message sits in the chat with no reply and no reason, forever.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import RecordPromptEventsResponse
from orchestrator_service.activities.record_turn_error import record_turn_error

from tests.unit.grpc_stub_seam import fake_create_stub

pytestmark = pytest.mark.asyncio


def _patch_stub(response: object):  # noqa: ANN202
    """Patch the state-service stub; return (context, stub, channel)."""
    stub = MagicMock()
    stub.record_prompt_events = AsyncMock(return_value=response)
    channel = MagicMock()
    ctx = patch.multiple(
        "orchestrator_service.activities.record_turn_error",
        create_stub=fake_create_stub(StateServiceStub=stub, channel=channel),
        close_channel_safely=AsyncMock(),
    )
    return ctx, stub, channel


async def _drain(stub) -> list:  # noqa: ANN001
    envelopes = []
    async for env in stub.record_prompt_events.await_args.args[0]:
        envelopes.append(env)
    return envelopes


class TestGuards:
    async def test_task_id_required(self) -> None:
        with pytest.raises(ValueError, match="task_id"):
            await record_turn_error("", "turn-1", "dispatch_failed", "boom")

    async def test_prompt_request_id_required(self) -> None:
        with pytest.raises(ValueError, match="prompt_request_id"):
            await record_turn_error("task-1", "", "dispatch_failed", "boom")


class TestWrite:
    async def test_writes_one_terminal_error_envelope(self) -> None:
        ctx, stub, _channel = _patch_stub(
            RecordPromptEventsResponse(rows_persisted=1),
        )
        with ctx:
            persisted = await record_turn_error(
                "task-1", "turn-1", "dispatch_failed", "agent unreachable",
            )

        assert persisted is True
        envelopes = await _drain(stub)
        assert len(envelopes) == 1
        env = envelopes[0]
        assert env.task_id == "task-1"
        assert env.prompt_request_id == "turn-1"
        # ``error`` is what state-service treats as a turn terminal.
        assert env.event_kind == "error"
        # user_id is derived from the task server-side, never guessed here.
        assert env.user_id == ""

        import json

        payload = json.loads(env.payload_json)
        assert payload["message"] == "agent unreachable"
        assert payload["code"] == "dispatch_failed"

    @pytest.mark.parametrize(("code", "tokens"), [
        # Nothing ran: a measured zero, so the budget does not count the turn among those it could not measure.
        ("dispatch_failed", {"reported": True, "models": []}),
        ("not_run", {"reported": True, "models": []}),
        # The turn may have run: what it spent is unknown, and a zero would be a claim.
        ("dispatch_lost", None),
    ])
    async def test_a_turn_that_never_ran_says_it_spent_nothing(self, code: str, tokens: object) -> None:
        import json

        from ai_council_proto.ai_council.agent.v1 import TokenUsage
        from ai_council_shared.prompt_events import tokens_payload

        ctx, stub, _channel = _patch_stub(RecordPromptEventsResponse(rows_persisted=1))
        with ctx:
            await record_turn_error("task-1", "turn-1", code, "words")
        (env,) = await _drain(stub)
        assert json.loads(env.payload_json).get("tokens") == tokens
        if tokens is not None:
            assert tokens == tokens_payload(TokenUsage(reported=True)), "the shape every row carries"

    async def test_dedup_by_state_service_is_not_an_error(self) -> None:
        """agent-gateway may have terminalized the same turn already."""
        ctx, _stub, _channel = _patch_stub(
            RecordPromptEventsResponse(rows_persisted=0),
        )
        with ctx:
            assert await record_turn_error("t", "turn-1", "c", "m") is False

    async def test_channel_closed_even_when_state_service_fails(self) -> None:
        stub = MagicMock()
        stub.record_prompt_events = AsyncMock(side_effect=RuntimeError("down"))
        closer = AsyncMock()
        with (
            patch.multiple(
                "orchestrator_service.activities.record_turn_error",
                create_stub=fake_create_stub(StateServiceStub=stub),
                close_channel_safely=closer,
            ),
            pytest.raises(RuntimeError),
        ):
            await record_turn_error("t", "turn-1", "c", "m")
        closer.assert_awaited_once()
