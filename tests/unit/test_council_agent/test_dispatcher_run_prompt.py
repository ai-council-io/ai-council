"""Dispatcher routing tests for ``run_prompt`` + ``cancel_turn`` +
``answer_permission`` + ``answer_question`` (P6.5, T6.10.b)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    AnswerPermissionResponse,
    AnswerQuestionResponse,
    CancelTurnResponse,
    CouncilMessage,
    PromptEvent,
    RpcRequest,
    RunPromptRequest,
    RunPromptResponse,
    TextDeltaEvent,
)
from ai_council_proto.ai_council.agent.v1 import (
    AnswerPermissionRequest as AnswerPermissionRequestProto,
)
from ai_council_proto.ai_council.agent.v1 import (
    AnswerQuestionRequest as AnswerQuestionRequestProto,
)
from ai_council_proto.ai_council.agent.v1 import (
    CancelTurnRequest as CancelTurnRequestProto,
)
from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher

from tests.unit.task_identity_council import Council


def _council() -> AgentRpcDispatcher:
    """Council vouching for every task's owner: a turn starts only for a task it vouched for (RN-3.1)."""
    return Council().dispatcher


async def _no_container(task_id: str) -> None:  # noqa: ARG001
    return None


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherRunPromptRouting:
    async def test_dispatcher_threads_send_request_id_registry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.turn.context import RunPromptOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: RunPromptRequest,
            *,
            work_dir: Path,
            send,  # noqa: ANN001
            request_id: str,
            runner_registry,  # noqa: ANN001
            # Everything else the dispatcher threads through is accepted
            # blindly ON PURPOSE. Enumerating it made this stub a hand-copy of
            # a signature, and it broke three times on changes that had nothing
            # to do with what these tests assert.
            **_rest: object,
        ) -> RunPromptOutcome:
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            captured["request_id"] = request_id
            # Receives the dispatcher's runner_registry — same instance,
            # not a copy.  Mutate to verify the dispatcher exposes its own.
            runner_registry["sentinel"] = "marker"  # type: ignore[assignment]
            # Stream a prompt_event mid-flight via send.
            await send(
                AgentMessage(
                    prompt_event=PromptEvent(
                        request_id=request_id,
                        text_delta=TextDeltaEvent(text="hi"),
                    ),
                ),
            )
            return RunPromptOutcome(
                RunPromptResponse(session_id="sess"),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.run_prompt_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path, agent_rpc_dispatcher_provider=_council)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="prompt-1",
                    run_prompt=RunPromptRequest(
                        task_id="t",
                        message="hi",
                        provider="claude-code",
                    ),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "t"
        assert captured["request_id"] == "prompt-1"
        # 2 outbound: streamed prompt_event + terminal RpcResponse.run_prompt.
        assert len(sender.sent) == 2
        evt = sender.sent[0].prompt_event
        assert evt is not None
        assert evt.text_delta is not None
        assert evt.text_delta.text == "hi"
        assert sender.sent[1].rpc_response is not None
        terminal = sender.sent[1].rpc_response
        assert terminal.request_id == "prompt-1"
        assert terminal.error == ""
        assert terminal.run_prompt is not None
        assert terminal.run_prompt.session_id == "sess"
        # Sanity check that the dispatcher exposes the same registry.
        assert disp.runner_registry == {"sentinel": "marker"}

    async def test_dispatcher_overrides_mcp_config_path_with_agent_owned(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import RunPromptResponse
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.turn.context import RunPromptOutcome

        captured: dict[str, Any] = {}

        async def _fake(
            request: RunPromptRequest, *, request_id, send, work_dir,  # noqa: ANN001, ARG001
            runner_registry,  # noqa: ANN001
            **_rest: object,  # see above — accepted blindly on purpose
        ) -> RunPromptOutcome:
            captured["mcp"] = request.mcp_config_path
            return RunPromptOutcome(RunPromptResponse())

        monkeypatch.setattr("council_agent.dispatcher.run_prompt_handler", _fake)

        agent_mcp = tmp_path / "agent-mcp.json"
        agent_mcp.write_text("{}", encoding="utf-8")

        async def _dispatch(disp: RpcDispatcher) -> None:
            await disp.handle(
                CouncilMessage(rpc_request=RpcRequest(
                    request_id="p1",
                    run_prompt=RunPromptRequest(
                        task_id="t", message="hi", provider="claude-code",
                        mcp_config_path="/orchestrator/wrong/mcp.json",
                    ),
                )),
                _Sender(),
            )

        def _disp(**kwargs: Any) -> RpcDispatcher:  # noqa: ANN401
            return RpcDispatcher(work_dir=tmp_path / "dev", agent_rpc_dispatcher_provider=_council, **kwargs)

        # Agent owns a real path → on the host the turn reads the TASK's copy of it, rendered
        # beside it with the task owner's token (RN-3.1), never the agent's own file.
        await _dispatch(_disp(mcp_config_path=str(agent_mcp)))
        assert Path(captured["mcp"]).parent == tmp_path / "task-mcp"

        # In a task container the turn reads the agent's path, over which the container mounts
        # the task's own copy.
        sysbox = _disp(mcp_config_path=str(agent_mcp), workspace_container_mode="sysbox")
        sysbox.ensure_container_for_turn = _no_container  # type: ignore[method-assign]
        await _dispatch(sysbox)
        assert captured["mcp"] == str(agent_mcp)

        # Agent path missing on disk → fall back to the orchestrator's value.
        await _dispatch(_disp(mcp_config_path=str(tmp_path / "nope.json")))
        assert captured["mcp"] == "/orchestrator/wrong/mcp.json"

        # No agent path configured → orchestrator's value preserved.
        await _dispatch(_disp())
        assert captured["mcp"] == "/orchestrator/wrong/mcp.json"

    async def test_dispatcher_propagates_run_prompt_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.turn.context import RunPromptOutcome

        async def _failing(
            request: RunPromptRequest, *, work_dir, send, request_id,  # noqa: ANN001, ARG001
            runner_registry,  # noqa: ANN001
            **_rest: object,  # see above — accepted blindly on purpose
        ) -> RunPromptOutcome:
            return RunPromptOutcome(
                RunPromptResponse(),
                error="provider is required",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.run_prompt_handler",
            _failing,
        )

        disp = RpcDispatcher(work_dir=tmp_path, agent_rpc_dispatcher_provider=_council)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="bad",
                    run_prompt=RunPromptRequest(task_id="t", message="hi"),
                ),
            ),
            sender,
        )

        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.error == "provider is required"
        assert resp.run_prompt is not None


@pytest.mark.asyncio
class TestDispatcherCancelTurn:
    async def test_dispatcher_routes_cancel_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.cancel_turn import CancelTurnOutcome

        captured: dict[str, Any] = {}

        async def _fake(
            request: CancelTurnRequestProto, *, runner_registry,  # noqa: ANN001
        ) -> CancelTurnOutcome:
            captured["prompt_request_id"] = request.prompt_request_id
            captured["registry_id"] = id(runner_registry)
            return CancelTurnOutcome(CancelTurnResponse(was_running=True))

        monkeypatch.setattr(
            "council_agent.dispatcher.cancel_turn_handler",
            _fake,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="cancel-1",
                    cancel_turn=CancelTurnRequestProto(prompt_request_id="p1"),
                ),
            ),
            sender,
        )

        assert captured["prompt_request_id"] == "p1"
        assert captured["registry_id"] == id(disp.runner_registry)
        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.cancel_turn is not None
        assert resp.cancel_turn.was_running is True


@pytest.mark.asyncio
class TestDispatcherAnswerHandlers:
    async def test_dispatcher_routes_answer_permission(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.answer_permission import AnswerPermissionOutcome

        captured: dict[str, Any] = {}

        async def _fake(
            request: AnswerPermissionRequestProto, *, runner_registry,  # noqa: ANN001, ARG001
        ) -> AnswerPermissionOutcome:
            captured["decision"] = request.decision
            return AnswerPermissionOutcome(AnswerPermissionResponse(delivered=True))

        monkeypatch.setattr(
            "council_agent.dispatcher.answer_permission_handler",
            _fake,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="ap-1",
                    answer_permission=AnswerPermissionRequestProto(
                        prompt_request_id="p1",
                        request_id="perm-1",
                        decision="allow",
                    ),
                ),
            ),
            sender,
        )

        assert captured["decision"] == "allow"
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.answer_permission is not None
        assert resp.answer_permission.delivered is True

    async def test_dispatcher_routes_answer_question(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.answer_question import AnswerQuestionOutcome

        async def _fake(
            request: AnswerQuestionRequestProto, *, runner_registry,  # noqa: ANN001, ARG001
        ) -> AnswerQuestionOutcome:
            _ = request
            return AnswerQuestionOutcome(AnswerQuestionResponse(delivered=True))

        monkeypatch.setattr(
            "council_agent.dispatcher.answer_question_handler",
            _fake,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="aq-1",
                    answer_question=AnswerQuestionRequestProto(
                        prompt_request_id="p1",
                        question_id="q1",
                        answer="reply",
                    ),
                ),
            ),
            sender,
        )

        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.answer_question is not None
        assert resp.answer_question.delivered is True
