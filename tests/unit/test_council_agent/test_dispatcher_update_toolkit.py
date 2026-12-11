"""Dispatcher routing test for ``update_toolkit`` (T-VMU)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CouncilMessage,
    RpcRequest,
    UpdateToolkitRequest,
)
from council_agent.dispatcher import RpcDispatcher
from council_agent.toolkit_update import REQUEST_FILENAME


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherUpdateToolkitRouting:
    async def test_routes_to_handler_and_drops_request_file(
        self, tmp_path: Path,
    ) -> None:
        disp = RpcDispatcher(
            work_dir=tmp_path / "dev",
            update_dir=tmp_path / "update",
            bundle_id="bcur000",
        )
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-upd",
                    update_toolkit=UpdateToolkitRequest(target_bundle_id="bnew999"),
                ),
            ),
            sender,
        )

        # The dispatcher sends the terminal RpcResponse back through send.
        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.request_id == "req-upd"
        assert resp.error == ""
        assert resp.update_toolkit is not None
        assert resp.update_toolkit.scheduled is True
        assert resp.update_toolkit.current_bundle_id == "bcur000"

        # The request file landed in the agent-writable update dir.
        data = json.loads((tmp_path / "update" / REQUEST_FILENAME).read_text())
        assert data["target_bundle_id"] == "bnew999"
