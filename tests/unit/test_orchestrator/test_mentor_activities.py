"""Unit tests for the orchestrator session-id activity.

After the live-mentor redesign the legacy turn-based mentor activities
(``build_mentor_prompts``, ``append_chat_row``, ``set_task_mentor_session_id``)
were removed. Only ``set_task_session_id`` (worker session persistence) remains.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from orchestrator_service.activities.mentor_activities import set_task_session_id

from tests.unit.grpc_stub_seam import fake_create_stub

_MOD = "orchestrator_service.activities.mentor_activities"


def _patch_state(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Patch the stub factory; return the fake stub."""
    fake_channel = MagicMock()
    fake_channel.close = MagicMock()
    fake_stub = MagicMock()
    fake_stub.set_task_session_id = AsyncMock()
    monkeypatch.setattr(
        f"{_MOD}.create_stub",
        fake_create_stub(StateServiceStub=fake_stub, channel=fake_channel),
    )
    return fake_stub


@pytest.mark.asyncio
class TestSetTaskSessionId:
    async def test_sends_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub = _patch_state(monkeypatch)
        await set_task_session_id("task-1", "worker-sess-xyz")
        stub.set_task_session_id.assert_awaited_once()
        req = stub.set_task_session_id.await_args.args[0]
        assert req.task_id == "task-1"
        assert req.session_id == "worker-sess-xyz"

    async def test_fail_open(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A state-service blip must not raise (best-effort persistence).
        fake_channel = MagicMock()
        fake_channel.close = MagicMock()
        fake_stub = MagicMock()
        fake_stub.set_task_session_id = AsyncMock(side_effect=RuntimeError("down"))
        monkeypatch.setattr(
            f"{_MOD}.create_stub",
            fake_create_stub(StateServiceStub=fake_stub, channel=fake_channel),
        )
        # Should NOT raise.
        await set_task_session_id("t", "s")
