"""Dispatcher routing test specific to ``exec`` (T4.5).

Pins the routing-side contract: dispatcher invokes the real handler
with its constructor-injected ``work_dir``, threads through the
``send`` callback so the handler can stream log frames mid-flight,
and forwards the handler's outcome (success or error) into a
properly-shaped terminal ``RpcResponse``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CouncilMessage,
    ExecLogLine,
    ExecRequest,
    ExecResponse,
    LogStream,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherExecRouting:
    async def test_dispatcher_passes_send_and_request_id_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.exec import ExecOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: ExecRequest,
            *,
            work_dir: Path,
            send,  # noqa: ANN001 — SendCallback
            request_id: str,
            extra_whitelist=(),
        ) -> ExecOutcome:
            _ = extra_whitelist
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            captured["request_id"] = request_id
            # Prove the handler can stream a log line via send.
            await send(
                AgentMessage(
                    exec_log=ExecLogLine(
                        request_id=request_id,
                        stream=LogStream.STDOUT,
                        line="probe",
                        at_unix_nanos=42,
                    ),
                ),
            )
            return ExecOutcome(
                ExecResponse(exit_code=0, signalled=False, duration_nanos=1),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.exec_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-exec",
                    exec=ExecRequest(task_id="abc", command="git status"),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "abc"
        assert captured["request_id"] == "req-exec"
        # Two outbound: the streamed log line, then the terminal response.
        assert len(sender.sent) == 2
        assert sender.sent[0].exec_log is not None
        assert sender.sent[0].exec_log.line == "probe"
        assert sender.sent[1].rpc_response is not None
        terminal = sender.sent[1].rpc_response
        assert terminal.request_id == "req-exec"
        assert terminal.error == ""
        assert terminal.exec is not None
        assert terminal.exec.exit_code == 0

    async def test_dispatcher_propagates_handler_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.exec import ExecOutcome

        async def _failing_handler(
            request, *, work_dir, send, request_id, extra_whitelist=(),  # noqa: ANN001, ANN002
        ) -> ExecOutcome:
            _ = request, work_dir, send, request_id, extra_whitelist
            return ExecOutcome(
                ExecResponse(),
                error="command not allowed by agent whitelist: 'rm -rf /'",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.exec_handler",
            _failing_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-bad",
                    exec=ExecRequest(task_id="abc", command="rm -rf /"),
                ),
            ),
            sender,
        )

        # No streamed log frames — handler returned before spawning.
        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.request_id == "req-bad"
        assert "not allowed" in resp.error.lower()
        assert resp.exec is not None
