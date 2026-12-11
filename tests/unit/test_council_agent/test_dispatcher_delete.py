"""Dispatcher routing test specific to ``delete_task`` (T4.4).

The general dispatcher contract (``test_dispatcher.py``) excludes
``delete_task`` because the op is no longer a stub. This file pins
the routing-side contract: dispatcher invokes the real handler with
its constructor-injected ``work_dir`` and forwards the handler's
outcome (success or error) into a properly-shaped ``RpcResponse``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CouncilMessage,
    DeleteTaskRequest,
    DeleteTaskResponse,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherDeleteRouting:
    async def test_dispatcher_passes_work_dir_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.delete_task import DeleteTaskOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: DeleteTaskRequest, *, work_dir: Path,
        ) -> DeleteTaskOutcome:
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            return DeleteTaskOutcome(DeleteTaskResponse(existed=True))

        monkeypatch.setattr(
            "council_agent.dispatcher.delete_task_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-del",
                    delete_task=DeleteTaskRequest(task_id="abc"),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "abc"
        assert len(sender.sent) == 1
        out = sender.sent[0]
        assert out.rpc_response is not None
        assert out.rpc_response.request_id == "req-del"
        assert out.rpc_response.error == ""
        assert out.rpc_response.delete_task is not None
        assert out.rpc_response.delete_task.existed is True

    async def test_dispatcher_propagates_handler_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.delete_task import DeleteTaskOutcome

        async def _failing_handler(
            request: DeleteTaskRequest, *, work_dir: Path,
        ) -> DeleteTaskOutcome:
            _ = request, work_dir
            return DeleteTaskOutcome(
                DeleteTaskResponse(),
                error="failed to remove /var/lib/...: Permission denied",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.delete_task_handler",
            _failing_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-del-err",
                    delete_task=DeleteTaskRequest(task_id="locked"),
                ),
            ),
            sender,
        )

        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.request_id == "req-del-err"
        assert "permission denied" in resp.error.lower()
        # Even on error the response oneof branch is delete_task so Council
        # can dispatch by op type without separate request→response tracking.
        assert resp.delete_task is not None
