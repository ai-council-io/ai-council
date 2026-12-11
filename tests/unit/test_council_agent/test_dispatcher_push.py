"""Dispatcher routing test specific to ``push`` (T8.3.2).

Pins the routing-side contract: dispatcher invokes the real handler
with its constructor-injected ``work_dir`` AND the AgentRpcDispatcher
resolved through the lazy provider closure, then forwards the
handler's outcome (success or error) into a properly-shaped terminal
``RpcResponse``.

The lazy-provider design (vs ctor-time capture) matters because
``StreamClient`` rebuilds its ``AgentRpcDispatcher`` on each reconnect;
a stale capture at RpcDispatcher-construction time would silently break
push-after-reconnect.  These tests prove the closure is invoked once
per dispatch, not once per RpcDispatcher construction.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CouncilMessage,
    PushRequest,
    PushResponse,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherPushRouting:
    async def test_dispatcher_passes_work_dir_and_agent_dispatcher_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.push import PushOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: PushRequest,
            *,
            work_dir: Path,
            agent_rpc_dispatcher: Any,  # noqa: ANN401 — test fake, narrow type-irrelevant here
        ) -> PushOutcome:
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            captured["remote"] = request.remote
            captured["branch"] = request.branch
            captured["provider"] = request.provider
            captured["provider_repo_id"] = request.provider_repo_id
            captured["dispatcher_obj"] = agent_rpc_dispatcher
            return PushOutcome(
                PushResponse(
                    pushed_sha="a" * 40,
                    remote_ref="refs/heads/main",
                ),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.push_handler",
            _fake_handler,
        )

        provider_calls = 0
        sentinel = object()

        def _provider() -> Any:  # noqa: ANN401 — sentinel is opaque
            nonlocal provider_calls
            provider_calls += 1
            return sentinel

        disp = RpcDispatcher(
            work_dir=tmp_path,
            agent_rpc_dispatcher_provider=_provider,
        )
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-push",
                    push=PushRequest(
                        task_id="abc",
                        remote="origin",
                        branch="main",
                        provider="github",
                        provider_repo_id="acme/alpha",
                    ),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "abc"
        assert captured["remote"] == "origin"
        assert captured["branch"] == "main"
        assert captured["provider"] == "github"
        assert captured["provider_repo_id"] == "acme/alpha"
        # Provider closure invoked exactly once per dispatch — proves
        # late-binding works; no stale capture.
        assert provider_calls == 1
        # The handler received whatever the provider returned.
        assert captured["dispatcher_obj"] is sentinel

        # One outbound: the terminal response.
        assert len(sender.sent) == 1
        terminal = sender.sent[0].rpc_response
        assert terminal is not None
        assert terminal.request_id == "req-push"
        assert terminal.error == ""
        assert terminal.push is not None
        assert terminal.push.pushed_sha == "a" * 40
        assert terminal.push.remote_ref == "refs/heads/main"

    async def test_dispatcher_propagates_handler_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.push import PushOutcome

        async def _failing_handler(
            request: PushRequest,
            *,
            work_dir: Path,
            agent_rpc_dispatcher: Any,  # noqa: ANN401 — test fake
        ) -> PushOutcome:
            _ = request, work_dir, agent_rpc_dispatcher
            return PushOutcome(
                PushResponse(),
                error="git push failed (exit 128): repository not found",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.push_handler",
            _failing_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-bad",
                    push=PushRequest(
                        task_id="abc",
                        remote="origin",
                        branch="main",
                        provider="github",
                        provider_repo_id="ghost/repo",
                    ),
                ),
            ),
            sender,
        )

        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.request_id == "req-bad"
        assert "git push failed" in resp.error
        assert resp.push is not None

    async def test_no_provider_set_passes_none_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When ``RpcDispatcher`` is constructed without a provider
        (e.g. tests that don't care about the credential path), the
        handler MUST receive ``agent_rpc_dispatcher=None`` so its
        own NoActiveStreamError surfacing kicks in.  No silent fallback,
        no hidden state."""
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.push import PushOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: PushRequest,
            *,
            work_dir: Path,
            agent_rpc_dispatcher: Any,  # noqa: ANN401 — test fake
        ) -> PushOutcome:
            _ = request, work_dir
            captured["dispatcher_obj"] = agent_rpc_dispatcher
            return PushOutcome(PushResponse(), error="probe")

        monkeypatch.setattr(
            "council_agent.dispatcher.push_handler",
            _fake_handler,
        )

        # No provider passed.
        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-x",
                    push=PushRequest(
                        task_id="abc", remote="origin", branch="main",
                        provider="github", provider_repo_id="x/y",
                    ),
                ),
            ),
            sender,
        )

        assert captured["dispatcher_obj"] is None
