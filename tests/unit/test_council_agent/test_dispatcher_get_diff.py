"""Dispatcher routing test specific to ``get_diff`` (T4.6)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CouncilMessage,
    GetDiffRequest,
    GetDiffResponse,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherGetDiffRouting:
    async def test_dispatcher_passes_work_dir_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.get_diff import GetDiffOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: GetDiffRequest, *, work_dir: Path,
        ) -> GetDiffOutcome:
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            captured["base_commit"] = request.base_commit
            captured["include_untracked"] = request.include_untracked
            return GetDiffOutcome(
                GetDiffResponse(
                    diff="diff blob",
                    files_changed=2,
                    lines_added=5,
                    lines_removed=1,
                ),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.get_diff_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-diff",
                    get_diff=GetDiffRequest(
                        task_id="abc",
                        include_untracked=True,
                        base_commit="deadbeef",
                    ),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "abc"
        assert captured["base_commit"] == "deadbeef"
        assert captured["include_untracked"] is True

        assert len(sender.sent) == 1
        out = sender.sent[0].rpc_response
        assert out is not None
        assert out.request_id == "req-diff"
        assert out.error == ""
        assert out.get_diff is not None
        assert out.get_diff.diff == "diff blob"
        assert out.get_diff.files_changed == 2
        assert out.get_diff.lines_added == 5
        assert out.get_diff.lines_removed == 1

    async def test_dispatcher_propagates_handler_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.get_diff import GetDiffOutcome

        async def _failing_handler(
            request: GetDiffRequest, *, work_dir: Path,
        ) -> GetDiffOutcome:
            _ = request, work_dir
            return GetDiffOutcome(
                GetDiffResponse(),
                error="task directory does not exist: /var/lib/...",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.get_diff_handler",
            _failing_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-diff-err",
                    get_diff=GetDiffRequest(task_id="ghost"),
                ),
            ),
            sender,
        )

        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.request_id == "req-diff-err"
        assert "does not exist" in resp.error
        assert resp.get_diff is not None
