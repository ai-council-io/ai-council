"""Unit tests for AgentGatewayServicer (T3.6.d).

The internal servicer lives on agent-gateway's cluster-private port.
It dispatches ``RpcRequest`` frames into an agent's reverse-connect
stream (terminated by ``CouncilAgentServicer`` on the public port)
and drains per-request log queues for long-running Exec ops.

We drive ``dispatch_to_agent`` and ``stream_exec_logs`` directly on
the servicer instance with a fresh ``InFlightRegistry``; no real
agent connection is needed — we pre-register a session and stub the
responses the agent would normally send back over the reverse stream.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    CloneRepoRequest,
    CloneRepoResponse,
    CouncilMessage,
    ExecLogLine,
    ExecRequest,
    ExecResponse,
    LogStream,
    RpcRequest,
    RpcResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    StreamExecLogsRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
    GetTaskRequest,
    GetTaskResponse,
    PromptChatEventEnvelope,
    RecordPromptEventsResponse,
    Task,
)


class _FakeStateClient:
    """Captures each ``RecordPromptEvents`` stream's drained envelopes."""

    def __init__(self) -> None:
        self.streams: list[list[PromptChatEventEnvelope]] = []

    async def record_prompt_events(
        self, request_iterator: AsyncIterator[PromptChatEventEnvelope],
    ) -> RecordPromptEventsResponse:
        captured: list[PromptChatEventEnvelope] = []
        async for env in request_iterator:
            captured.append(env)
        self.streams.append(captured)
        return RecordPromptEventsResponse(rows_persisted=len(captured))


def _attach_supervisor(session, state):  # noqa: ANN001, ANN202
    """Give a bare session the turn supervisor the real ControlChannel attaches."""
    from agent_gateway.prompt_persistence import PromptEventPersister
    from agent_gateway.turn_supervisor import TurnSupervisor

    return session.ensure_turn_supervisor(
        lambda s: TurnSupervisor(s, PromptEventPersister(state)),
    )


@pytest.fixture
def registry():  # noqa: ANN201 — pytest fixture
    from agent_gateway.registry import InFlightRegistry

    # No reconnect grace: these tests assert what happens the moment a session
    # is torn down, and the grace window is exercised in ``test_registry``.
    return InFlightRegistry(agent_grace_seconds=0)


class _OneOwner:
    """Every task and every machine belongs to one person: these tests drive the dispatch itself,
    and an agent without task identity may run its owner's task (RN-3.1c, ``toolkit_gate``)."""

    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse:
        return GetTaskResponse(task=Task(id=request.task_id, user_id="owner"))

    async def get_developer_vm(self, request: GetDeveloperVmRequest, /) -> GetDeveloperVmResponse:
        return GetDeveloperVmResponse(vm=DeveloperVm(id=request.vm_id, user_id="owner"))


@pytest.fixture
def servicer(registry):  # noqa: ANN001, ANN201
    from agent_gateway.internal_servicer import AgentGatewayServicer

    return AgentGatewayServicer(registry=registry, state_client=_OneOwner())


def _clone_req(request_id: str = "req-1") -> RpcRequest:
    return RpcRequest(
        request_id=request_id,
        clone_repo=CloneRepoRequest(task_id="task-1", canonical_url="u", branch="main"),
    )


def _exec_req(request_id: str = "req-exec") -> RpcRequest:
    return RpcRequest(
        request_id=request_id,
        exec=ExecRequest(task_id="task-1", command="make test"),
    )


# ---------------------------------------------------------------------------
# DispatchToAgent — guard clauses
# ---------------------------------------------------------------------------


class TestDispatchGuards:
    async def test_missing_vm_id_is_invalid_argument(self, servicer) -> None:  # noqa: ANN001
        req = DispatchToAgentRequest(vm_id="", rpc_request=_clone_req())
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.dispatch_to_agent(req)
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_request_id_is_invalid_argument(self, servicer) -> None:  # noqa: ANN001
        req = DispatchToAgentRequest(
            vm_id="vm-1",
            rpc_request=_clone_req(request_id=""),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.dispatch_to_agent(req)
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_vm_not_connected_is_failed_precondition(self, servicer) -> None:  # noqa: ANN001
        # No session registered — vm_id resolves to None.
        req = DispatchToAgentRequest(vm_id="vm-absent", rpc_request=_clone_req())
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.dispatch_to_agent(req)
        assert exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "vm-absent" in (exc_info.value.message or "")

    async def test_duplicate_request_id_is_already_exists(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        session = await registry.register("vm-1")
        # Pre-seed a pending future for the same request_id.
        session.register_pending("req-dup")

        req = DispatchToAgentRequest(
            vm_id="vm-1", rpc_request=_clone_req(request_id="req-dup"),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.dispatch_to_agent(req)
        assert exc_info.value.status == grpclib.const.Status.ALREADY_EXISTS


# ---------------------------------------------------------------------------
# DispatchToAgent — happy path + outbound framing
# ---------------------------------------------------------------------------


class TestDispatchHappyPath:
    async def test_returns_agent_response_when_future_resolved(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        session = await registry.register("vm-1")

        rpc_request = _clone_req(request_id="req-1")
        dispatch_task = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(vm_id="vm-1", rpc_request=rpc_request),
            ),
        )
        # Yield so dispatch registers the pending future + pushes
        # outbound before we inspect session state.
        await asyncio.sleep(0)

        # Simulate the CouncilAgentServicer-side writer by popping the
        # outbound message.
        outbound: CouncilMessage = await asyncio.wait_for(
            session.outbound.get(), timeout=1.0,
        )
        assert outbound.rpc_request is not None
        assert outbound.rpc_request.request_id == "req-1"
        assert outbound.rpc_request.clone_repo is not None

        # Simulate the agent's terminal reply.
        agent_response = RpcResponse(
            request_id="req-1",
            clone_repo=CloneRepoResponse(stand_path="/s", head_sha="abc"),
        )
        session.resolve_pending("req-1", agent_response)

        result = await asyncio.wait_for(dispatch_task, timeout=1.0)
        assert result.rpc_response is not None
        assert result.rpc_response.request_id == "req-1"
        assert result.rpc_response.clone_repo is not None
        assert result.rpc_response.clone_repo.stand_path == "/s"

    async def test_agent_error_field_is_not_translated_to_grpc_status(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Agent-side errors surface via ``RpcResponse.error`` — the
        Dispatch RPC still returns 0 so callers can distinguish
        transport vs op-level failures.
        """
        session = await registry.register("vm-1")

        dispatch_task = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(vm_id="vm-1", rpc_request=_clone_req()),
            ),
        )
        await asyncio.sleep(0)
        _ = await session.outbound.get()

        session.resolve_pending(
            "req-1",
            RpcResponse(
                request_id="req-1",
                error="subprocess spawn failed",
                clone_repo=CloneRepoResponse(),
            ),
        )

        result = await asyncio.wait_for(dispatch_task, timeout=1.0)
        assert result.rpc_response is not None
        assert result.rpc_response.error == "subprocess spawn failed"


# ---------------------------------------------------------------------------
# DispatchToAgent — timeout + session loss
# ---------------------------------------------------------------------------


class TestDispatchTimeoutAndCancellation:
    async def test_timeout_surfaces_as_deadline_exceeded(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        await registry.register("vm-1")

        req = DispatchToAgentRequest(
            vm_id="vm-1",
            rpc_request=_clone_req(),
            timeout_seconds=1,  # smallest positive value — will time out fast
        )
        # Drive real wait_for — but 1s is tolerable for CI.
        start = asyncio.get_event_loop().time()
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.dispatch_to_agent(req)
        elapsed = asyncio.get_event_loop().time() - start
        assert exc_info.value.status == grpclib.const.Status.DEADLINE_EXCEEDED
        assert elapsed < 2.0  # sanity — real timeout kicked in

    async def test_timeout_closes_log_queue_so_streamexeclogs_terminates(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Regression: on Dispatch timeout, a concurrent StreamExecLogs
        consumer for the same request_id must see EOF.  Without the
        explicit ``close_log_queue`` in the timeout handler, the
        consumer would block forever because the agent (which just
        timed out) may never emit the terminal RpcResponse that
        normally closes the queue.
        """
        session = await registry.register("vm-1")
        # Open the log queue BEFORE dispatch — matches the contract
        # where callers attach StreamExecLogs first for Exec ops.
        queue = session.open_log_queue("req-exec-timeout")

        req = DispatchToAgentRequest(
            vm_id="vm-1",
            rpc_request=RpcRequest(
                request_id="req-exec-timeout",
                exec=ExecRequest(task_id="t", command="make test"),
            ),
            timeout_seconds=1,
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.dispatch_to_agent(req)
        assert exc_info.value.status == grpclib.const.Status.DEADLINE_EXCEEDED

        from agent_gateway.registry import LOG_QUEUE_EOF

        got = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert got is LOG_QUEUE_EOF

    async def test_unexpected_exception_still_cleans_log_queue(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Defensive: if something other than TimeoutError / CancelledError
        escapes ``asyncio.wait_for`` (refactor regression, MemoryError,
        plugin-injected exception), the uniform cleanup in the
        ``finally`` block must still close the log queue so
        StreamExecLogs consumers don't hang.
        """
        import asyncio as _asyncio

        session = await registry.register("vm-1")
        queue = session.open_log_queue("req-bad")

        # Monkeypatch asyncio.wait_for to raise an unexpected class so
        # we exercise the bare ``finally`` path rather than either
        # handled exception branch.
        class _BoomError(Exception):
            pass

        async def _raise_boom(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            raise _BoomError("refactor-introduced exception")

        req = DispatchToAgentRequest(
            vm_id="vm-1",
            rpc_request=RpcRequest(
                request_id="req-bad",
                exec=ExecRequest(task_id="t", command="echo hi"),
            ),
            timeout_seconds=5,
        )
        import agent_gateway.internal_servicer as _mod

        orig_wait_for = _mod.asyncio.wait_for
        _mod.asyncio.wait_for = _raise_boom  # type: ignore[assignment]
        try:
            with pytest.raises(_BoomError):
                await servicer.dispatch_to_agent(req)
        finally:
            _mod.asyncio.wait_for = orig_wait_for  # type: ignore[assignment]

        from agent_gateway.registry import LOG_QUEUE_EOF

        got = await _asyncio.wait_for(queue.get(), timeout=1.0)
        assert got is LOG_QUEUE_EOF
        # Pending future also cleaned up so a late agent reply would
        # no-op rather than set_result on a dropped future.
        assert not session.is_pending("req-bad")

    async def test_session_eviction_translates_to_aborted(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """A reconnect (duplicate dial) evicts the session and cancels
        pending futures.  Dispatch callers must get ABORTED, not an
        unrelated CancelledError leaking out of grpclib.
        """
        await registry.register("vm-1")

        dispatch_task = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_clone_req(),
                    timeout_seconds=30,
                ),
            ),
        )
        await asyncio.sleep(0)  # let dispatch register the future

        # Simulate the VM reconnecting — evicts the old session.
        await registry.register("vm-1")

        with pytest.raises(grpclib.GRPCError) as exc_info:
            await asyncio.wait_for(dispatch_task, timeout=1.0)
        assert exc_info.value.status == grpclib.const.Status.ABORTED


# ---------------------------------------------------------------------------
# StreamExecLogs — guard clauses
# ---------------------------------------------------------------------------


class TestStreamExecLogsGuards:
    async def test_missing_vm_id_is_invalid_argument(self, servicer) -> None:  # noqa: ANN001
        with pytest.raises(grpclib.GRPCError) as exc_info:
            async for _ in servicer.stream_exec_logs(
                StreamExecLogsRequest(vm_id="", request_id="r"),
            ):
                pass
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_request_id_is_invalid_argument(self, servicer) -> None:  # noqa: ANN001
        with pytest.raises(grpclib.GRPCError) as exc_info:
            async for _ in servicer.stream_exec_logs(
                StreamExecLogsRequest(vm_id="vm-1", request_id=""),
            ):
                pass
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_absent_vm_yields_empty_stream(self, servicer) -> None:  # noqa: ANN001
        """Spec: 'empty stream, clean EOF' when vm_id is unknown."""
        collected: list[ExecLogLine] = []
        async for line in servicer.stream_exec_logs(
            StreamExecLogsRequest(vm_id="vm-absent", request_id="r"),
        ):
            collected.append(line)
        assert collected == []


# ---------------------------------------------------------------------------
# StreamExecLogs — happy-path draining + termination
# ---------------------------------------------------------------------------


class TestStreamExecLogsHappyPath:
    async def test_drains_queued_frames_and_terminates_on_close(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        session = await registry.register("vm-1")

        # Caller attaches first — matches the contract stated in the
        # proto docstring (StreamExecLogs must open before the op
        # terminates; otherwise the stream is empty).
        collected: list[ExecLogLine] = []

        async def consume() -> None:
            async for line in servicer.stream_exec_logs(
                StreamExecLogsRequest(vm_id="vm-1", request_id="req-exec"),
            ):
                collected.append(line)

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)  # let consumer open the queue

        await session.push_log(
            "req-exec",
            ExecLogLine(request_id="req-exec", stream=LogStream.STDOUT, line="l1"),
        )
        await session.push_log(
            "req-exec",
            ExecLogLine(request_id="req-exec", stream=LogStream.STDERR, line="l2"),
        )
        # Op terminates — servicer would do this on terminal rpc_response.
        session.close_log_queue("req-exec")

        await asyncio.wait_for(consumer, timeout=1.0)
        assert [line.line for line in collected] == ["l1", "l2"]
        assert collected[0].stream == LogStream.STDOUT
        assert collected[1].stream == LogStream.STDERR

    async def test_late_attach_after_completion_sees_empty_stream(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """If the op completed before the caller attached, the
        late-attaching StreamExecLogs reader gets a clean EOF rather
        than blocking forever.
        """
        session = await registry.register("vm-1")

        # Op finishes before anyone attaches.
        session.close_log_queue("req-done")

        collected: list[ExecLogLine] = []
        async for line in servicer.stream_exec_logs(
            StreamExecLogsRequest(vm_id="vm-1", request_id="req-done"),
        ):
            collected.append(line)
        assert collected == []

    async def test_session_teardown_terminates_reader(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Deregistering the session while a reader is blocked on
        queue.get must unblock it via the EOF sentinel so its gRPC
        stream closes cleanly.
        """
        session = await registry.register("vm-1")

        collected: list[ExecLogLine] = []

        async def consume() -> None:
            async for line in servicer.stream_exec_logs(
                StreamExecLogsRequest(vm_id="vm-1", request_id="req-exec"),
            ):
                collected.append(line)

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)  # open queue

        # Push one frame, then tear down the session.
        await session.push_log(
            "req-exec",
            ExecLogLine(request_id="req-exec", line="partial"),
        )
        await registry.deregister("vm-1", session)

        await asyncio.wait_for(consumer, timeout=1.0)
        assert [line.line for line in collected] == ["partial"]


# ---------------------------------------------------------------------------
# Integration: CouncilAgentServicer's rpc_response path closes the log queue
# ---------------------------------------------------------------------------


class TestCouncilServicerClosesLogOnTerminal:
    """Regression guard for the T3.6.d coupling: the public-port
    servicer must close the log queue when it receives the terminal
    RpcResponse, otherwise StreamExecLogs readers hang forever.
    """

    async def test_terminal_rpc_response_closes_log_queue(self) -> None:
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry()
        session = await registry.register("vm-1")

        queue = session.open_log_queue("req-exec")

        # Simulate the public-port servicer's rpc_response handling.
        # We replicate only the two lines that matter here.
        agent_response = RpcResponse(
            request_id="req-exec",
            exec=ExecResponse(exit_code=0, signalled=False, duration_nanos=0),
        )
        session.close_log_queue(agent_response.request_id)
        session.resolve_pending(agent_response.request_id, agent_response)

        from agent_gateway.registry import LOG_QUEUE_EOF

        assert await asyncio.wait_for(queue.get(), timeout=1.0) is LOG_QUEUE_EOF


# ---------------------------------------------------------------------------
# StreamPromptEvents (P6.5, T6.10.c) — mirror of StreamExecLogs tests
# ---------------------------------------------------------------------------


class TestStreamPromptEventsGuards:
    async def test_missing_vm_id_is_invalid_argument(self, servicer) -> None:  # noqa: ANN001
        from ai_council_proto.ai_council.agent_gateway.v1 import (
            StreamPromptEventsRequest,
        )

        with pytest.raises(grpclib.GRPCError) as exc_info:
            async for _ in servicer.stream_prompt_events(
                StreamPromptEventsRequest(vm_id="", request_id="r"),
            ):
                pass
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_request_id_is_invalid_argument(self, servicer) -> None:  # noqa: ANN001
        from ai_council_proto.ai_council.agent_gateway.v1 import (
            StreamPromptEventsRequest,
        )

        with pytest.raises(grpclib.GRPCError) as exc_info:
            async for _ in servicer.stream_prompt_events(
                StreamPromptEventsRequest(vm_id="vm-1", request_id=""),
            ):
                pass
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_absent_vm_yields_empty_stream(self, servicer) -> None:  # noqa: ANN001
        """Spec: 'empty stream, clean EOF' when vm_id is unknown."""
        from ai_council_proto.ai_council.agent.v1 import PromptEvent
        from ai_council_proto.ai_council.agent_gateway.v1 import (
            StreamPromptEventsRequest,
        )

        collected: list[PromptEvent] = []
        async for event in servicer.stream_prompt_events(
            StreamPromptEventsRequest(vm_id="vm-absent", request_id="r"),
        ):
            collected.append(event)
        assert collected == []


class TestStreamPromptEventsHappyPath:
    async def test_drains_queued_frames_and_terminates_on_close(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import (
            PromptEvent,
            TextDeltaEvent,
            TurnCompleteEvent,
        )
        from ai_council_proto.ai_council.agent_gateway.v1 import (
            StreamPromptEventsRequest,
        )

        session = await registry.register("vm-1")

        collected: list[PromptEvent] = []

        async def consume() -> None:
            async for event in servicer.stream_prompt_events(
                StreamPromptEventsRequest(vm_id="vm-1", request_id="turn-1"),
            ):
                collected.append(event)

        consumer = asyncio.create_task(consume())
        await asyncio.sleep(0)

        await session.push_prompt_event(
            "turn-1",
            PromptEvent(
                request_id="turn-1",
                text_delta=TextDeltaEvent(text="hello"),
            ),
        )
        await session.push_prompt_event(
            "turn-1",
            PromptEvent(
                request_id="turn-1",
                turn_complete=TurnCompleteEvent(
                    session_id="sess-1", duration_ms=42,
                ),
            ),
        )
        # Op terminates — servicer would do this on terminal RpcResponse.run_prompt.
        session.close_prompt_event_queue("turn-1")

        await asyncio.wait_for(consumer, timeout=1.0)
        assert len(collected) == 2
        assert collected[0].text_delta is not None
        assert collected[0].text_delta.text == "hello"
        assert collected[1].turn_complete is not None
        assert collected[1].turn_complete.session_id == "sess-1"

    async def test_late_attach_after_completion_sees_empty_stream(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import PromptEvent
        from ai_council_proto.ai_council.agent_gateway.v1 import (
            StreamPromptEventsRequest,
        )

        session = await registry.register("vm-1")
        # Op finishes before anyone attaches.
        session.close_prompt_event_queue("turn-done")

        collected: list[PromptEvent] = []
        async for event in servicer.stream_prompt_events(
            StreamPromptEventsRequest(vm_id="vm-1", request_id="turn-done"),
        ):
            collected.append(event)
        assert collected == []


class TestDispatchClosesPromptEventQueue:
    async def test_turn_silence_expiry_terminalizes_before_eof(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """When a turn goes silent, its stream must end with a TERMINAL.

        A bare EOF leaves the turn non-terminal in chat history, and the UI's
        completion oracle is the persisted terminal row — so the user waits on
        a reply that can never arrive.  The turn's watchdog must write
        ``error{code:"timeout"}`` first, then EOF.

        Since incident 50952b78 the armed dispatch carries NO absolute
        deadline of its own: the watchdog resolves the caller's waiter with
        the synthesized tombstone, so the dispatch returns a NORMAL response
        carrying the error — not a transport-level DEADLINE_EXCEEDED that
        would lie about a turn that may have been working.
        """
        from ai_council_proto.ai_council.agent.v1 import PromptEvent, RunPromptRequest

        session = await registry.register("vm-1")
        state = _FakeStateClient()
        _attach_supervisor(session, state)
        queue = session.open_prompt_event_queue("turn-1")

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=RpcRequest(
                        request_id="turn-1",
                        run_prompt=RunPromptRequest(
                            task_id="t", message="hi", provider="claude-code",
                        ),
                    ),
                    # Now the max-SILENCE budget, not an absolute deadline.
                    timeout_seconds=1,
                ),
            ),
        )
        # Drain the forwarded request; the agent then goes silent.
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)

        response = await asyncio.wait_for(dispatch, timeout=5.0)
        rpc_response = response.rpc_response
        assert rpc_response is not None
        # The honest terminal text reaches the caller as a normal response.
        assert rpc_response.error != ""
        assert "silent" in rpc_response.error

        from agent_gateway.registry import PROMPT_EVENT_QUEUE_EOF

        terminal = await asyncio.wait_for(queue.get(), timeout=2.0)
        assert isinstance(terminal, PromptEvent)
        assert terminal.error is not None
        assert terminal.error.code == "timeout"
        assert (
            await asyncio.wait_for(queue.get(), timeout=1.0)
            is PROMPT_EVENT_QUEUE_EOF
        )
        # ...and the same terminal reached chat history, not just the live stream.
        assert [e.event_kind for e in state.streams[0]] == ["error"]

    async def test_caller_giving_up_keeps_the_turn_alive(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Regression (incident b2d6b03a): the dispatch CALL failing must not
        end the TURN.

        The caller's transport deadline expired while the agent kept working.
        The old code retired the turn's stream and dropped its
        ``request_id → task_id`` mapping in ``finally``, so every event the
        agent produced afterwards was unattributable and thrown away — 28
        minutes of work lost from both history and the live stream.
        """
        from ai_council_proto.ai_council.agent.v1 import RunPromptRequest

        session = await registry.register("vm-1")
        state = _FakeStateClient()
        supervisor = _attach_supervisor(session, state)

        # Budget is long; the CALLER gives up early (cancelled task), which is
        # exactly what a client-side deadline looks like server-side.
        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=RpcRequest(
                        request_id="turn-1",
                        run_prompt=RunPromptRequest(
                            task_id="task-1", message="hi", provider="claude-code",
                        ),
                    ),
                    timeout_seconds=3600,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)
        dispatch.cancel()
        # The handler translates the cancel into ABORTED for the caller; what
        # matters here is what it does NOT do to the turn.
        with contextlib.suppress(asyncio.CancelledError, grpclib.GRPCError):
            await dispatch

        # The turn is still armed, still scoped, still buffering.
        assert session.get_prompt_task_id("turn-1") == "task-1"
        assert "turn-1" in supervisor.armed_turns

        # An event the agent produces after the caller gave up still lands.
        from ai_council_proto.ai_council.agent.v1 import (
            PromptEvent,
            RunPromptResponse,
            TextDeltaEvent,
        )

        await supervisor.emit(
            "turn-1",
            PromptEvent(request_id="turn-1", text_delta=TextDeltaEvent(text="late")),
        )
        await supervisor.complete(
            "turn-1",
            RpcResponse(request_id="turn-1", run_prompt=RunPromptResponse()),
        )
        assert [e.event_kind for e in state.streams[0]] == ["text_delta"]

    async def test_run_prompt_dispatch_preopens_prompt_event_queue(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """A RunPrompt dispatch must PRE-OPEN the prompt-event queue before the
        turn reaches the agent, so events the agent emits before any
        StreamPromptEvents subscriber attaches are buffered, not dropped
        (subscribe-vs-emit race → live chat blank until refresh). Without the
        pre-open, push_prompt_event finds no queue and silently drops the frame.
        """
        from ai_council_proto.ai_council.agent.v1 import RunPromptRequest

        session = await registry.register("vm-1")
        # Deliberately do NOT open the queue here — the dispatch must do it.
        task = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=RpcRequest(
                        request_id="turn-pre",
                        run_prompt=RunPromptRequest(
                            task_id="t", message="hi", provider="claude-code",
                        ),
                    ),
                    timeout_seconds=2,
                ),
            ),
        )
        try:
            # Let the dispatch run set_prompt_task_id + open_prompt_event_queue +
            # forward, then block on the (never-arriving) agent response.
            await asyncio.sleep(0.05)
            # An event pushed NOW — before any subscriber — must be buffered.
            await session.push_prompt_event("turn-pre", "EARLY-EVENT")
            queue = session.open_prompt_event_queue("turn-pre")  # late subscriber
            assert await asyncio.wait_for(queue.get(), timeout=1.0) == "EARLY-EVENT"
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, grpclib.GRPCError):
                await task

    async def test_terminal_response_closes_both_queues(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Terminal RpcResponse for a RunPrompt op closes the prompt-event
        queue.  Verified by simulating what the public-port servicer
        does when it sees the agent's RpcResponse.run_prompt frame.
        """
        from ai_council_proto.ai_council.agent.v1 import RunPromptResponse

        session = await registry.register("vm-1")
        prompt_q = session.open_prompt_event_queue("turn-1")
        log_q = session.open_log_queue("turn-1")  # parallel queue

        # Simulate servicer's terminal handler: close BOTH queues then
        # resolve the pending future.  Even on a non-streaming op the
        # close on a never-opened queue is a no-op.
        agent_response = RpcResponse(
            request_id="turn-1",
            run_prompt=RunPromptResponse(session_id="sess-1"),
        )
        session.close_log_queue(agent_response.request_id)
        session.close_prompt_event_queue(agent_response.request_id)

        from agent_gateway.registry import (
            LOG_QUEUE_EOF,
            PROMPT_EVENT_QUEUE_EOF,
        )

        assert await asyncio.wait_for(log_q.get(), timeout=1.0) is LOG_QUEUE_EOF
        assert (
            await asyncio.wait_for(prompt_q.get(), timeout=1.0)
            is PROMPT_EVENT_QUEUE_EOF
        )


# ---------------------------------------------------------------------------
# Armed-turn dispatch semantics (incident 50952b78 fix)
# ---------------------------------------------------------------------------


def _armed_run_prompt_req(request_id: str = "turn-1") -> RpcRequest:
    from ai_council_proto.ai_council.agent.v1 import RunPromptRequest

    return RpcRequest(
        request_id=request_id,
        run_prompt=RunPromptRequest(
            task_id="task-1", message="hi", provider="claude-code",
        ),
    )


class TestArmedDispatchIsAttachOrArm:
    async def test_duplicate_dispatch_attaches_and_forwards_once(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """A retry for an armed turn ATTACHES — forwarding a second copy of
        the same request_id is how two workers end up in one stand — and both
        callers receive the agent's single terminal outcome."""
        session = await registry.register("vm-1")
        _attach_supervisor(session, _FakeStateClient())

        first = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)

        second = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.sleep(0.05)
        assert session.outbound.empty(), (
            "a re-dispatch forwarded a second copy of a running turn"
        )

        from ai_council_proto.ai_council.agent.v1 import RunPromptResponse

        terminal = RpcResponse(
            request_id="turn-1",
            run_prompt=RunPromptResponse(session_id="s", final_text="done"),
        )
        supervisor = session.turn_supervisor
        assert supervisor is not None
        assert await supervisor.complete("turn-1", terminal)

        first_response = await asyncio.wait_for(first, timeout=1.0)
        second_response = await asyncio.wait_for(second, timeout=1.0)
        assert first_response.rpc_response.run_prompt.final_text == "done"
        assert second_response.rpc_response.run_prompt.final_text == "done"

    async def test_re_dispatch_after_terminal_receives_the_recorded_outcome(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Once a turn has ended, a late dispatch must receive WHAT HAPPENED,
        not start a second worker in the same stand."""
        session = await registry.register("vm-1")
        _attach_supervisor(session, _FakeStateClient())

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)

        from ai_council_proto.ai_council.agent.v1 import RunPromptResponse

        terminal = RpcResponse(
            request_id="turn-1",
            run_prompt=RunPromptResponse(session_id="s", final_text="done"),
        )
        supervisor = session.turn_supervisor
        assert supervisor is not None
        assert await supervisor.complete("turn-1", terminal)
        await asyncio.wait_for(dispatch, timeout=1.0)

        # The retry never reaches the agent.
        late = await asyncio.wait_for(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
            timeout=1.0,
        )
        assert session.outbound.empty()
        assert late.rpc_response.run_prompt.final_text == "done"


class TestADeferredTurnIsStoodDownNotEnded:
    """A turn the agent could not start is not a turn that happened.

    Council re-sends the same prompt under the same request_id (ADR-069), so
    the gateway must leave nothing behind that answers or silences that retry:
    no recorded outcome, and no completed stream.
    """

    async def test_the_retry_reaches_the_agent_instead_of_a_recorded_no(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        session = await registry.register("vm-1")
        _attach_supervisor(session, _FakeStateClient())

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)

        from ai_council_proto.ai_council.agent.v1 import RunPromptResponse

        deferred = RpcResponse(
            request_id="turn-1",
            run_prompt=RunPromptResponse(deferred_reason="sign_in_in_progress"),
        )
        supervisor = session.turn_supervisor
        assert supervisor is not None
        assert await supervisor.complete("turn-1", deferred)
        first = await asyncio.wait_for(dispatch, timeout=1.0)
        assert first.rpc_response.run_prompt.deferred_reason == "sign_in_in_progress"

        # The retry is forwarded — a tombstoned "not now" would have answered
        # it from memory and the prompt would never have run.
        retry = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)
        retry.cancel()
        await asyncio.gather(retry, return_exceptions=True)

    async def test_the_stream_stays_open_across_the_gap(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """A completed key cannot be re-activated, so retiring the stream here
        would leave the retry running with every subscriber at EOF."""
        session = await registry.register("vm-1")
        _attach_supervisor(session, _FakeStateClient())

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)

        from ai_council_proto.ai_council.agent.v1 import RunPromptResponse

        supervisor = session.turn_supervisor
        assert supervisor is not None
        assert await supervisor.complete(
            "turn-1",
            RpcResponse(
                request_id="turn-1",
                run_prompt=RunPromptResponse(
                    deferred_reason="sign_in_in_progress",
                ),
            ),
        )
        await asyncio.wait_for(dispatch, timeout=1.0)

        assert session.is_prompt_event_stream_active("turn-1"), (
            "the deferred turn's stream must survive for its retry"
        )


class TestArmedWaiterLearnsWhyTheSessionEnded:
    async def test_eviction_resolves_armed_waiters_with_the_reason(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        """Session teardown used to cancel pending futures — the caller got a
        bare ABORTED and no reason.  Armed turns now resolve with the
        ``agent_disconnected`` tombstone, so the dispatch returns a normal
        response carrying the reason instead of a transport error."""
        session = await registry.register("vm-1")
        _attach_supervisor(session, _FakeStateClient())

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=60,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)

        await registry.deregister("vm-1", session)

        response = await asyncio.wait_for(dispatch, timeout=2.0)
        assert response.rpc_response.error != ""
        assert "disconnected" in response.rpc_response.error


class TestHumanAnswersResumeParkedTurns:
    """``answer_*`` ops carry the target turn's request_id; a DELIVERED answer
    must restart the parked turn's silence clock, an undelivered one must
    not."""

    async def test_delivered_answer_rearms_the_clock(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import (
            AnswerPermissionRequest,
            AnswerPermissionResponse,
            PermissionRequestEvent,
            PromptEvent,
        )

        session = await registry.register("vm-1")
        supervisor = _attach_supervisor(session, _FakeStateClient())

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=1,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)
        # Park the turn on a permission request.
        await supervisor.emit(
            "turn-1",
            PromptEvent(
                request_id="turn-1",
                permission_request=PermissionRequestEvent(
                    request_id="p1", prompt="may I?",
                ),
            ),
        )
        await asyncio.sleep(1.3)  # long past the idle budget
        assert "turn-1" in supervisor.armed_turns, "parked turn was killed"

        # The human answers and the agent takes it (delivered=true).
        answer_task = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=RpcRequest(
                        request_id="ans-1",
                        answer_permission=AnswerPermissionRequest(
                            prompt_request_id="turn-1",
                            request_id="p1",
                            decision="allow",
                        ),
                    ),
                    timeout_seconds=5,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)
        session.resolve_pending(
            "ans-1",
            RpcResponse(
                request_id="ans-1",
                answer_permission=AnswerPermissionResponse(delivered=True),
            ),
        )
        await asyncio.wait_for(answer_task, timeout=2.0)

        # Clock re-armed: the still-silent turn now ends via the watchdog.
        response = await asyncio.wait_for(dispatch, timeout=5.0)
        assert response.rpc_response.error != ""
        assert "silent" in response.rpc_response.error

    async def test_undelivered_answer_keeps_the_turn_parked(
        self, registry, servicer,  # noqa: ANN001
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import (
            AnswerQuestionRequest,
            AnswerQuestionResponse,
            PromptEvent,
            QuestionRaisedEvent,
            RunPromptResponse,
        )

        session = await registry.register("vm-1")
        supervisor = _attach_supervisor(session, _FakeStateClient())

        dispatch = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=_armed_run_prompt_req(),
                    timeout_seconds=1,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)
        await supervisor.emit(
            "turn-1",
            PromptEvent(
                request_id="turn-1",
                question_raised=QuestionRaisedEvent(
                    question_id="q1", question="which one?",
                ),
            ),
        )

        # The answer misses the runner (already moved on): delivered=false.
        answer_task = asyncio.create_task(
            servicer.dispatch_to_agent(
                DispatchToAgentRequest(
                    vm_id="vm-1",
                    rpc_request=RpcRequest(
                        request_id="ans-1",
                        answer_question=AnswerQuestionRequest(
                            prompt_request_id="turn-1",
                            question_id="q1",
                            answer="this one",
                        ),
                    ),
                    timeout_seconds=5,
                ),
            ),
        )
        await asyncio.wait_for(session.outbound.get(), timeout=1.0)
        session.resolve_pending(
            "ans-1",
            RpcResponse(
                request_id="ans-1",
                answer_question=AnswerQuestionResponse(delivered=False),
            ),
        )
        await asyncio.wait_for(answer_task, timeout=2.0)

        await asyncio.sleep(1.3)  # would be dead now if the clock re-armed
        assert "turn-1" in supervisor.armed_turns, (
            "an undelivered answer restarted a parked turn's clock"
        )

        # The turn ends naturally afterwards; the dispatch sees THAT response.
        await supervisor.complete(
            "turn-1",
            RpcResponse(
                request_id="turn-1",
                run_prompt=RunPromptResponse(final_text="done"),
            ),
        )
        response = await asyncio.wait_for(dispatch, timeout=2.0)
        assert response.rpc_response.error == ""
        assert response.rpc_response.run_prompt.final_text == "done"
