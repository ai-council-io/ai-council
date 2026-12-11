"""AgentGatewayServicer — internal (cluster-private) gRPC surface (T3.6.d).

Exposed on ``agent-gateway``'s internal port (default 50101), NOT
reachable from outside the Council cluster.  Callers are orchestrator
Temporal activities that need to reach a VM agent over its reverse-
connect stream; the network boundary is the trust boundary, so these
RPCs carry no JWT of their own.

Two RPCs:

* ``DispatchToAgent`` — unary, routes an ``RpcRequest`` to the agent
  identified by ``vm_id`` and awaits the terminal ``RpcResponse``.
  The caller owns ``request_id`` uniqueness so it can attach
  ``StreamExecLogs`` before the Dispatch future resolves.
* ``StreamExecLogs`` — server-streaming, yields ``ExecLogLine`` frames
  for the matching ``(vm_id, request_id)`` until the op terminates or
  the caller cancels.

The servicer shares the ``InFlightRegistry`` instance with
``CouncilAgentServicer`` via ``main.py`` so the two surfaces agree on
the same set of live sessions.  Dispatch path:

1. Look up session via ``registry.get(vm_id)`` — ``FAILED_PRECONDITION``
   when absent (agent not connected / revoked / never enrolled).
2. Register pending future under caller-supplied ``request_id`` —
   ``ALREADY_EXISTS`` on duplicate (should not happen with uuid4
   caller ids but we surface it rather than silently overwrite).
3. Push ``CouncilMessage(rpc_request=...)`` onto the session's
   outbound queue; the ``CouncilAgentServicer`` writer task drains
   it into the agent's gRPC stream.
4. Await the future with ``asyncio.wait_for(..., timeout_seconds)``.
5. ``DEADLINE_EXCEEDED`` on timeout, ``ABORTED`` if the session was
   evicted mid-wait (CancelledError from the future itself).

The agent's error (e.g. subprocess failure) rides in
``RpcResponse.error`` and does NOT become a gRPC status — callers must
inspect the embedded response to distinguish transport from op-level
failures.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Final

import grpclib
import grpclib.const
from ai_council_proto.ai_council.agent.v1 import (
    BundleChunk,
    CouncilMessage,
    ExecLogLine,
    PromptEvent,
    RpcRequest,
    RpcResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceBase,
    DispatchStreamingFrame,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
    StreamExecLogsRequest,
    StreamPromptEventsRequest,
)
from ai_council_shared.prompt_events import current_oneof, is_armed_worker_run_prompt

from agent_gateway.registry import (
    LOG_QUEUE_EOF,
    PROMPT_EVENT_QUEUE_EOF,
    InFlightRegistry,
    StreamSession,
)
from agent_gateway.toolkit_gate import (
    TOOLKIT_OUTDATED_CODE,
    StateClientLike,
    old_toolkit_refusal,
    old_updater_refusal,
)

logger = logging.getLogger(__name__)

# Default timeout applied when ``DispatchToAgentRequest.timeout_seconds``
# is zero.  Bounded so a silent agent never hangs an orchestrator
# activity indefinitely.
_DEFAULT_TIMEOUT_SECONDS: Final[int] = 60


class AgentGatewayServicer(AgentGatewayServiceBase):
    """Internal-port servicer for orchestrator → agent dispatch."""

    def __init__(self, *, registry: InFlightRegistry, state_client: StateClientLike) -> None:
        self._registry = registry
        # Reads whom a task and a machine belong to, for the turn an old agent may not run (RN-3.1c).
        self._state = state_client

    async def dispatch_to_agent(  # type: ignore[override]
        self, dispatch_to_agent_request: DispatchToAgentRequest,
    ) -> DispatchToAgentResponse:
        req = dispatch_to_agent_request
        vm_id = req.vm_id
        rpc_request = req.rpc_request
        request_id = rpc_request.request_id if rpc_request is not None else ""

        if not vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "vm_id is required",
            )
        if rpc_request is None or not request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "rpc_request.request_id is required",
            )

        session = await self._registry.get(vm_id)
        if session is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"no agent connected for vm_id={vm_id}",
            )

        timeout = (
            req.timeout_seconds if req.timeout_seconds > 0 else _DEFAULT_TIMEOUT_SECONDS
        )

        # Workspace worker turns (RunPrompt without ``system_prompt_override``;
        # mentor turns carry the MENTOR role prompt and remain ordinary
        # deadline-bound ops) are attach-or-arm: the turn's silence clock and
        # outcome future live in the session's turn supervisor, not in this
        # RPC.  A re-dispatch for a request_id that is already armed only
        # ATTACHES — forwarding a second copy is how two workers end up
        # editing one stand — and a re-dispatch for an already-terminal turn
        # receives the recorded outcome.  Every other op keeps the plain
        # pending-future plumbing.
        armed = is_armed_worker_run_prompt(rpc_request)
        refusal = await self._toolkit_refusal(vm_id, rpc_request, armed=armed)
        try:
            if armed:
                run_prompt = rpc_request.run_prompt
                assert run_prompt is not None  # noqa: S101 — predicate checked
                future, should_forward = session.attach_or_arm_turn(
                    request_id, run_prompt.task_id, timeout,
                )
            else:
                future = session.register_pending(request_id)
                should_forward = True
        except ValueError as exc:
            # Duplicate request_id within the same session — caller
            # bug (uuid4 should not collide).  Surface rather than
            # silently overwrite the prior future.
            raise grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                str(exc),
            ) from exc

        # Buffering for armed turns started inside ``attach_or_arm_turn``
        # BEFORE this point, so the events the agent emits immediately
        # (first tokens, tool calls) are captured for whichever
        # StreamPromptEvents subscriber is still attaching, instead of
        # being dropped in the subscribe-vs-emit race.
        await _forward_or_refuse(session, rpc_request, should_forward=should_forward, refusal=refusal)

        response: RpcResponse | None = None
        try:
            try:
                if armed:
                    # No absolute deadline: the future is resolved by the
                    # turn's ending — the agent's terminal response, the
                    # silence watchdog, or the agent going away.  A parked
                    # turn (waiting on a human answer) is resolved whenever
                    # the turn itself ends, which may be days out.
                    response = await future
                else:
                    response = await asyncio.wait_for(future, timeout=timeout)
            except TimeoutError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.DEADLINE_EXCEEDED,
                    f"agent did not respond within {timeout}s",
                ) from exc
            except asyncio.CancelledError:
                # The future was cancelled by ``cancel_all_pending`` —
                # typically a session eviction (duplicate dial for same
                # vm_id) or full teardown.  Translate to ABORTED so the
                # caller can retry; otherwise re-raise and let grpclib
                # close the stream.
                if future.cancelled():
                    raise grpclib.GRPCError(
                        grpclib.const.Status.ABORTED,
                        "agent session ended before response",
                    ) from None
                raise
        finally:
            # Uniform cleanup on every failure mode (eviction, parent-cancel,
            # or any unexpected exception): for ordinary ops close the log
            # queue so StreamExecLogs consumers wake up on EOF, and drop the
            # pending future so a late agent reply is silently discarded
            # instead of raising InvalidStateError.  Happy path skips cleanup
            # — the frame-loop in ``CouncilAgentServicer`` already closed the
            # log queue before resolving the future.
            #
            # For armed turns the departing caller only detaches ITS waiter:
            # the turn stays armed (THIS CALL failing says nothing about
            # whether the AGENT is still working), and null-resolving the
            # shared outcome would rob every other attached caller.  The
            # turn's own watchdog decides when the turn is over and
            # guarantees a terminal row either way.
            if response is None:
                if armed:
                    session.detach_turn_waiter(request_id, future)
                else:
                    session.close_log_queue(request_id)
                    session.resolve_pending(request_id, None)

        # Reached only on the happy path — every exception branch
        # above re-raises, so ``response`` is guaranteed populated.
        assert response is not None  # noqa: S101 — narrows for pyright
        _maybe_resume_target_turn(session, rpc_request, response)
        return DispatchToAgentResponse(rpc_response=response)

    async def _toolkit_refusal(self, vm_id: str, rpc_request: RpcRequest, *, armed: bool) -> str:
        """Why a worker turn may not reach this machine's agent, or "" (RN-3.1c, ``toolkit_gate``).

        Asked BEFORE the turn is armed: a lookup that fails raises with nothing armed, and the
        dispatch is retried instead of a turn being refused for a reason nobody established.

        A toolkit update the agent's updater cannot serve is refused here too, as a status: unlike a
        turn it has no chat to end in, and its caller reads the sentence off the status.
        """
        capabilities = self._registry.capabilities_of(vm_id)
        if current_oneof(rpc_request, "payload") == "update_toolkit":
            refused = old_updater_refusal(capabilities)
            if refused:
                raise grpclib.GRPCError(grpclib.const.Status.FAILED_PRECONDITION, refused)
        if not armed or rpc_request.run_prompt is None:
            return ""
        return await old_toolkit_refusal(
            self._state, capabilities=capabilities,
            vm_id=vm_id, task_id=rpc_request.run_prompt.task_id,
        )

    async def dispatch_streaming_to_agent(  # type: ignore[override]
        self,
        dispatch_streaming_frame_iterator: AsyncIterator[DispatchStreamingFrame],
    ) -> DispatchToAgentResponse:
        """Client-streaming variant of ``DispatchToAgent`` (ADR-033).

        Wire contract is documented at the proto level; this implementation
        reuses the unary path's in-flight-future plumbing and just funnels
        the byte chunks through the same outbound queue between the
        leading ``rpc_request`` and the agent's terminal response.

        Failure modes mirror the unary variant: ``INVALID_ARGUMENT`` on a
        missing leading frame or empty ids, ``FAILED_PRECONDITION`` when
        the agent is not connected, ``ALREADY_EXISTS`` on duplicate
        ``request_id``, ``DEADLINE_EXCEEDED`` on agent-reply timeout,
        ``ABORTED`` on session eviction.  Council-side aborts are
        delivered as ``BundleChunk.error`` and the agent's handler
        surfaces them as a clean ``RpcResponse.error``.
        """
        try:
            first_frame = await dispatch_streaming_frame_iterator.__anext__()
        except StopAsyncIteration as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "DispatchStreamingToAgent: client closed before sending leading frame",
            ) from exc

        leading = first_frame.request
        if leading is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "DispatchStreamingToAgent: first frame must carry the request envelope",
            )
        vm_id = leading.vm_id
        rpc_request = leading.rpc_request
        request_id = rpc_request.request_id if rpc_request is not None else ""
        if not vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "vm_id is required",
            )
        if rpc_request is None or not request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "rpc_request.request_id is required",
            )

        session = await self._registry.get(vm_id)
        if session is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"no agent connected for vm_id={vm_id}",
            )

        try:
            future = session.register_pending(request_id)
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                str(exc),
            ) from exc

        timeout = (
            leading.timeout_seconds
            if leading.timeout_seconds > 0
            else _DEFAULT_TIMEOUT_SECONDS
        )

        # Push the leading rpc_request first.  Chunks land on the same
        # outbound queue and the agent reads in FIFO order, so the agent's
        # ``_spawn_bundle_handler`` is guaranteed to register its chunk
        # queue before any chunk reaches its dispatcher.
        await session.outbound.put(CouncilMessage(rpc_request=rpc_request))

        # Forward chunks until eof / error / end-of-stream.  Council-side
        # aborts (``DispatchStreamingChunk.error``) propagate verbatim
        # into the agent's BundleChunk.error field so the agent's handler
        # surfaces them in its terminal RpcResponse.error.
        response: RpcResponse | None = None
        try:
            try:
                async for frame in dispatch_streaming_frame_iterator:
                    chunk = frame.chunk
                    if chunk is None:
                        # A second leading-frame would be a caller bug.
                        # Forward an explicit error chunk so the agent's
                        # handler errors out cleanly, then break.
                        await session.outbound.put(
                            CouncilMessage(
                                bundle_chunk=BundleChunk(
                                    request_id=request_id,
                                    eof=True,
                                    error=(
                                        "agent-gateway: streaming frame missing "
                                        "chunk envelope"
                                    ),
                                ),
                            ),
                        )
                        break
                    await session.outbound.put(
                        CouncilMessage(
                            bundle_chunk=BundleChunk(
                                request_id=request_id,
                                data=chunk.data,
                                eof=chunk.eof,
                                error=chunk.error,
                            ),
                        ),
                    )
                    if chunk.eof or chunk.error:
                        break
            except asyncio.CancelledError:
                # Caller (orchestrator activity) gave up — let the agent
                # know via an error chunk so its handler bails out
                # rather than waiting forever for an EOF that will never
                # arrive.  Best-effort; outbound queue may already be
                # torn down.
                with contextlib.suppress(Exception):
                    await session.outbound.put(
                        CouncilMessage(
                            bundle_chunk=BundleChunk(
                                request_id=request_id,
                                eof=True,
                                error="agent-gateway: caller cancelled stream",
                            ),
                        ),
                    )
                raise

            try:
                response = await asyncio.wait_for(future, timeout=timeout)
            except TimeoutError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.DEADLINE_EXCEEDED,
                    f"agent did not respond within {timeout}s",
                ) from exc
            except asyncio.CancelledError:
                if future.cancelled():
                    raise grpclib.GRPCError(
                        grpclib.const.Status.ABORTED,
                        "agent session ended before response",
                    ) from None
                raise
        finally:
            if response is None:
                session.resolve_pending(request_id, None)

        assert response is not None  # noqa: S101
        return DispatchToAgentResponse(rpc_response=response)

    async def stream_exec_logs(  # type: ignore[override]
        self, stream_exec_logs_request: StreamExecLogsRequest,
    ) -> AsyncIterator[ExecLogLine]:
        req = stream_exec_logs_request
        vm_id = req.vm_id
        request_id = req.request_id

        if not vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "vm_id is required",
            )
        if not request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "request_id is required",
            )

        session = await self._registry.get(vm_id)
        if session is None:
            # No agent connected — spec says "empty stream, clean EOF".
            # The generator simply returns without yielding.
            return

        async for line in _drain_log_queue(session, request_id):
            yield line

    async def stream_prompt_events(  # type: ignore[override]
        self, stream_prompt_events_request: StreamPromptEventsRequest,
    ) -> AsyncIterator[PromptEvent]:
        """Mirror of :meth:`stream_exec_logs` for the workspace RunPrompt
        op (P6.5, T6.10.c).  Drains ``session._prompt_event_queues``.
        """
        req = stream_prompt_events_request
        vm_id = req.vm_id
        request_id = req.request_id

        if not vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "vm_id is required",
            )
        if not request_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "request_id is required",
            )

        session = await self._registry.get(vm_id)
        if session is None:
            return

        async for event in _drain_prompt_event_queue(session, request_id):
            yield event


async def _forward_or_refuse(
    session: StreamSession, rpc_request: RpcRequest, *, should_forward: bool, refusal: str,
) -> None:
    """Hand a freshly armed request to the agent — or end the turn in words without it.

    A refused turn is ended the way any turn that never ran is: ``terminalize`` writes the error row
    the person reads in the chat and resolves the dispatch with it. A request that only attached to
    a turn already armed or ended (``should_forward`` false) goes nowhere either way.
    """
    if not should_forward:
        return
    if not refusal:
        await session.outbound.put(CouncilMessage(rpc_request=rpc_request))
        return
    supervisor = session.turn_supervisor
    if supervisor is None:
        raise grpclib.GRPCError(grpclib.const.Status.FAILED_PRECONDITION, refusal)
    await supervisor.terminalize(rpc_request.request_id, code=TOOLKIT_OUTDATED_CODE, message=refusal)


def _maybe_resume_target_turn(
    session: StreamSession,
    rpc_request: RpcRequest,
    response: RpcResponse,
) -> None:
    """Unpark the turn a human answer was just delivered to.

    ``answer_*`` resumes only when the agent actually took the answer
    (``delivered=true``): a stale answer for a turn that already moved on
    must not re-arm a clock that is measuring real activity.  ``cancel_turn``
    resumes unconditionally — it unwinds every outstanding question at once,
    and no-ops cleanly when the turn already ended.  ``interject`` is NOT a
    resume: it is not an answer to a question, and a running turn refreshes
    its own clock through its events.
    """
    branch = current_oneof(rpc_request, "payload")
    if branch == "answer_permission":
        answer = rpc_request.answer_permission
        reply = response.answer_permission
        # A non-None reply IS the oneof narrowing: it means the agent
        # answered this very op and reported whether it reached the turn.
        if answer is not None and reply is not None and reply.delivered:
            session.resume_turn(answer.prompt_request_id)
    elif branch == "answer_question":
        answer = rpc_request.answer_question
        reply = response.answer_question
        if answer is not None and reply is not None and reply.delivered:
            session.resume_turn(answer.prompt_request_id)
    elif branch == "cancel_turn":
        cancel = rpc_request.cancel_turn
        if cancel is not None:
            session.resume_turn(cancel.prompt_request_id, clear_all=True)


async def _drain_log_queue(
    session: StreamSession, request_id: str,
) -> AsyncIterator[ExecLogLine]:
    """Drain ``session``'s log queue for ``request_id`` until EOF.

    Separate generator so the caller's ``async for`` in
    ``stream_exec_logs`` stays simple and so pyright has a narrow
    typed generator to infer.  Cancellation of the caller's stream is
    propagated as ``CancelledError`` during ``queue.get()``; we
    swallow it and return so the session's queue doesn't leak its
    next-pushed frame to the cancelled consumer.
    """
    queue = session.open_log_queue(request_id)
    try:
        while True:
            item = await queue.get()
            if item is LOG_QUEUE_EOF:
                return
            # Queue typing is ``Any``; narrow for callers.
            if isinstance(item, ExecLogLine):
                yield item
            else:
                # Defensive — registry is transport-neutral and
                # accepts Any, but in practice only ExecLogLine ever
                # gets pushed.  Log and continue rather than crash.
                logger.warning(
                    "unexpected log-queue payload shape",
                    extra={"type": type(item).__name__, "request_id": request_id},
                )
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            # Make no attempt to "put back" the in-flight item — the
            # caller gave up, subsequent lines continue to arrive at
            # the queue and eventually EOF lands on session teardown.
            pass
        raise
    finally:
        # Deregister THIS reader's queue from the fan-out set (tab closed /
        # stream cancelled / EOF) so it doesn't linger receiving copies.
        session.release_log_queue(request_id, queue)


async def _drain_prompt_event_queue(
    session: StreamSession, request_id: str,
) -> AsyncIterator[PromptEvent]:
    """Drain ``session``'s prompt-event queue for ``request_id`` until EOF.

    Mirror of :func:`_drain_log_queue` for the workspace RunPrompt path
    (P6.5, T6.10.c).  Same cancellation semantics.
    """
    queue = session.open_prompt_event_queue(request_id)
    try:
        while True:
            item = await queue.get()
            if item is PROMPT_EVENT_QUEUE_EOF:
                return
            if isinstance(item, PromptEvent):
                yield item
            else:
                logger.warning(
                    "unexpected prompt-event-queue payload shape",
                    extra={"type": type(item).__name__, "request_id": request_id},
                )
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            pass
        raise
    finally:
        # Deregister THIS reader's queue (tab closed / cancelled / EOF) so it
        # doesn't linger in the fan-out set receiving copies forever.
        session.release_prompt_event_queue(request_id, queue)
