"""Dispatcher routing test for ``copy_attachment`` (T6.10.h)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CopyAttachmentRequest,
    CopyAttachmentResponse,
    CouncilMessage,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherCopyAttachmentRouting:
    async def test_dispatcher_passes_work_dir_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.copy_attachment import (
            CopyAttachmentOutcome,
        )

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: CopyAttachmentRequest, *, work_dir: Path,
        ) -> CopyAttachmentOutcome:
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            captured["original_filename"] = request.original_filename
            captured["mime_type"] = request.mime_type
            captured["content"] = request.content
            return CopyAttachmentOutcome(
                CopyAttachmentResponse(
                    path="/var/lib/council-agent/dev/task-abc/.attachments/a-x.png",
                    stored_filename="a-x.png",
                    size_bytes=len(request.content),
                ),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.copy_attachment_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        payload = b"\x89PNG\r\nbody"
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-att",
                    copy_attachment=CopyAttachmentRequest(
                        task_id="abc",
                        original_filename="x.png",
                        mime_type="image/png",
                        content=payload,
                    ),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "abc"
        assert captured["original_filename"] == "x.png"
        assert captured["mime_type"] == "image/png"
        assert captured["content"] == payload

        assert len(sender.sent) == 1
        out = sender.sent[0].rpc_response
        assert out is not None
        assert out.request_id == "req-att"
        assert out.error == ""
        assert out.copy_attachment is not None
        assert out.copy_attachment.size_bytes == len(payload)
        assert out.copy_attachment.path.endswith("/a-x.png")

    async def test_handler_error_surfaces_in_rpc_response(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.copy_attachment import (
            CopyAttachmentOutcome,
        )

        async def _fake_handler(
            request: CopyAttachmentRequest, *, work_dir: Path,  # noqa: ARG001
        ) -> CopyAttachmentOutcome:
            return CopyAttachmentOutcome(
                CopyAttachmentResponse(),
                error="task directory does not exist: /nope",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.copy_attachment_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-att-err",
                    copy_attachment=CopyAttachmentRequest(
                        task_id="abc",
                        original_filename="x.png",
                        content=b"x",
                    ),
                ),
            ),
            sender,
        )

        assert len(sender.sent) == 1
        out = sender.sent[0].rpc_response
        assert out is not None
        assert out.request_id == "req-att-err"
        assert "task directory does not exist" in out.error
        # Response branch still populated (oneof contract — Council
        # switches on type even on error).
        assert out.copy_attachment is not None
        assert out.copy_attachment.path == ""
