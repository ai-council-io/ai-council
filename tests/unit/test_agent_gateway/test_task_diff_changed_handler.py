"""Tests for ``task_diff_changed`` agent-initiated op handler (T-WD-010)."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from agent_gateway.handlers.task_diff_changed import (
    DIFF_CHANGED_SUBJECT,
    make_task_diff_changed_handler,
)
from ai_council_proto.ai_council.agent.v1 import (
    TaskDiffChangedRequest,
    TaskDiffChangedResponse,
)


@pytest.mark.asyncio()
class TestTaskDiffChangedHandler:
    async def test_publishes_to_nats_with_full_payload(self) -> None:
        nats_conn = AsyncMock()
        handler = make_task_diff_changed_handler(nats_conn=nats_conn)
        resp = await handler(
            TaskDiffChangedRequest(
                task_id="task-uuid",
                head_sha="abc1234",
                working_tree_hash="wt5678",
                at_unix_nanos=1700000000000000000,
            ),
            "vm-uuid",
        )
        assert isinstance(resp, TaskDiffChangedResponse)
        nats_conn.publish.assert_awaited_once()
        subject = nats_conn.publish.await_args.args[0]
        body_bytes = nats_conn.publish.await_args.args[1]
        assert subject == DIFF_CHANGED_SUBJECT
        body = json.loads(body_bytes.decode("utf-8"))
        assert body == {
            "task_id": "task-uuid",
            "head_sha": "abc1234",
            "working_tree_hash": "wt5678",
            "at_unix_nanos": 1700000000000000000,
            "vm_id": "vm-uuid",
        }

    async def test_empty_vm_id_raises(self) -> None:
        nats_conn = AsyncMock()
        handler = make_task_diff_changed_handler(nats_conn=nats_conn)
        with pytest.raises(ValueError, match="vm_id"):
            await handler(
                TaskDiffChangedRequest(task_id="t-1", head_sha="x"),
                "",
            )
        nats_conn.publish.assert_not_awaited()

    async def test_empty_task_id_raises(self) -> None:
        nats_conn = AsyncMock()
        handler = make_task_diff_changed_handler(nats_conn=nats_conn)
        with pytest.raises(ValueError, match="task_id"):
            await handler(
                TaskDiffChangedRequest(task_id="", head_sha="x"),
                "vm-1",
            )
        nats_conn.publish.assert_not_awaited()

    async def test_publish_failure_does_not_raise(self) -> None:
        # Best-effort intent — agent should not see retry storms when
        # NATS is degraded.  Handler swallows + logs + still acks.
        nats_conn = AsyncMock()
        nats_conn.publish.side_effect = RuntimeError("nats down")
        handler = make_task_diff_changed_handler(nats_conn=nats_conn)
        resp = await handler(
            TaskDiffChangedRequest(task_id="t-1", head_sha="x"),
            "vm-1",
        )
        assert isinstance(resp, TaskDiffChangedResponse)
