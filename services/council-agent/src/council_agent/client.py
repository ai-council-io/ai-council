"""Reverse-connect stream client for the council-agent daemon (T3.5.b).

Opens a single bidirectional ``CouncilAgentService.ControlChannel``
stream to Council (ADR-025: agent dials Council, Council never dials
the VM), performs the handshake, and keeps the connection alive with
periodic heartbeats.  Inbound ``CouncilMessage`` frames are dispatched
to a handler pluggable at construction time — T3.5.b ships a no-op
default that just logs; T3.5.c wires it to the op-dispatch skeleton.

Control flow (single session):

    1. stub.control_channel(send_iter, metadata={authorization: ...})
    2. push AgentHello  (first outbound frame)
    3. await first inbound frame — MUST be hello_ack
       - accepted=False → StreamRejectedError (fatal, no reconnect)
       - wrong oneof    → ProtocolError (fatal, but reconnect can
                          still happen at the caller's discretion;
                          we treat it as fatal for cleanliness)
    4. spawn heartbeat task
    5. read loop: dispatch inbound rpc_request frames until EOF/error
    6. finally: cancel heartbeat, close send_iter, close channel

Outer reconnect loop (``run``):

    * any ``StreamRejectedError`` → propagate (caller: no retry)
    * any ``grpclib.GRPCError`` / ``OSError`` / ``ProtocolError`` /
      generic disconnect → sleep with exponential backoff, retry
    * stop_event set → exit cleanly

Testability: the stub is injected via ``stub_factory`` to avoid a
real gRPC server in unit tests.  Production call-site in ``main.py``
wires it to ``grpc_client.create_channel`` + ``CouncilAgentServiceStub``.
"""
from __future__ import annotations

import asyncio
import contextlib
import platform
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any, Protocol

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentHeartbeat,
    AgentHello,
    AgentMessage,
    CouncilMessage,
)

from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher
from council_agent.capabilities import AGENT_CAPABILITIES
from council_agent.config import Settings
from council_agent.grpc_client import ClosableChannel, close_channel_safely
from council_agent.host_resources import HostResourceSampler
from council_agent.toolkit_update import (
    read_last_update_result,
    write_liveness_marker,
)

logger = structlog.get_logger(__name__)


class StreamRejectedError(RuntimeError):
    """Council replied hello_ack.accepted=False — fatal, do not retry.

    Typical causes: revoked JWT, stale agent version, VM flagged
    ``revoked`` in state-service.  systemd will surface the
    non-zero exit; the operator fixes config (or the VM row) and
    restarts.
    """


class ProtocolError(RuntimeError):
    """Council sent an unexpected frame (e.g. rpc_request before hello_ack)."""


class _StubLike(Protocol):
    """Narrow Protocol matching ``CouncilAgentServiceStub.control_channel``.

    Narrow so the unit tests can hand-roll a stub without matching
    betterproto's full surface.
    """

    def control_channel(
        self,
        request_iter: AsyncIterable[AgentMessage],
        *,
        metadata: list[tuple[str, str]] | None = ...,
    ) -> AsyncIterator[CouncilMessage]: ...


StubFactory = Callable[[], tuple[_StubLike, ClosableChannel]]
SendCallback = Callable[[AgentMessage], Awaitable[None]]
# Handlers receive the inbound frame plus a callback they can use to
# emit response frames on the same session's outbound channel.  This
# keeps dispatchers stateless w.r.t. the stream's private queue.
# Coroutine (not bare Awaitable): handlers are always ``async def`` and
# the result is fed to ``asyncio.create_task`` (see ``StreamClient`` run
# loop), which requires a Coroutine, not any Awaitable.
InboundHandler = Callable[[CouncilMessage, SendCallback], Coroutine[Any, Any, None]]
# Per-session dispatcher factory — given a session-scoped send
# callback, produces a fresh ``AgentRpcDispatcher`` for that session
# (T8.3.0.b agent-initiated RPC direction).  Per-session lifetime is
# correct: pending futures should never survive a reconnect because
# Council loses the request_id namespace when the stream resets.
DispatcherFactory = Callable[[SendCallback], AgentRpcDispatcher]


async def _noop_handler(_msg: CouncilMessage, _send: SendCallback) -> None:
    """Default inbound handler — logs at DEBUG and returns.

    Production uses ``RpcDispatcher.handle`` (see ``dispatcher.py``)
    to route ``rpc_request`` frames to op-specific stubs.
    """
    logger.debug("inbound frame (no handler installed)", message=repr(_msg))


async def _read_next(response_iter: AsyncIterator[CouncilMessage]) -> CouncilMessage:
    """Await exactly one inbound frame.

    Wrapping ``__anext__`` in a coroutine lets the read be scheduled as a Task
    and raced against the stop signal in the session loop — an async-generator
    ``__anext__()`` returns a bare awaitable, not a coroutine, so it can't be
    handed to ``create_task`` directly. Re-raises ``StopAsyncIteration`` on a
    clean EOF from Council.
    """
    return await response_iter.__anext__()


class StreamClient:
    """Reverse-connect stream lifecycle for the council-agent daemon."""

    def __init__(
        self,
        *,
        settings: Settings,
        stub_factory: StubFactory,
        inbound_handler: InboundHandler | None = None,
        dispatcher_factory: DispatcherFactory | None = None,
    ) -> None:
        self._settings = settings
        self._stub_factory = stub_factory
        self._inbound_handler = inbound_handler or _noop_handler
        # Default dispatcher factory builds a fresh AgentRpcDispatcher
        # per session.  Callers that want a custom default timeout (or
        # a fake for testing) inject their own factory.
        self._dispatcher_factory: DispatcherFactory = (
            dispatcher_factory or (lambda send: AgentRpcDispatcher(send=send))
        )
        # Set during _run_one_session, cleared on session exit.  Op
        # handlers call ``current_dispatcher.call(...)`` to issue
        # agent-initiated RPCs (T8.3.1+).  None outside an active
        # session — handlers must guard.
        self._current_dispatcher: AgentRpcDispatcher | None = None

    @property
    def current_dispatcher(self) -> AgentRpcDispatcher | None:
        """Active session's dispatcher, or None outside a session.

        Op handlers (T8.3.1+) read this to issue agent-initiated RPCs.
        Returns None between sessions or before the first reconnect —
        handlers must guard.
        """
        return self._current_dispatcher

    # ------------------------------------------------------------------
    # Outer reconnect loop
    # ------------------------------------------------------------------

    async def run(self, *, stop_event: asyncio.Event) -> None:
        """Run the reverse-connect loop until ``stop_event`` is set.

        Fatal errors (``StreamRejectedError``) propagate out of this
        coroutine so the daemon exits with a visible failure.  All
        other disconnects are swallowed into a backoff-sleep-retry.
        """
        backoff = self._settings.reconnect_initial_backoff_seconds
        reconnect_count = 0
        while not stop_event.is_set():
            try:
                await self._run_one_session(stop_event=stop_event, reconnect_count=reconnect_count)
                # Clean EOF from Council — reset backoff and reconnect
                # quickly.  This path also lands on a cooperative shutdown
                # from Council's side.
                backoff = self._settings.reconnect_initial_backoff_seconds
            except StreamRejectedError:
                # Fatal — bubble up.  Caller (main.py) reports exit.
                raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — transport boundary
                logger.warning(
                    "stream session ended with error; will reconnect",
                    error=str(exc),
                    error_type=type(exc).__name__,
                    backoff_seconds=backoff,
                )
                await self._sleep_with_cancel(backoff, stop_event)
                backoff = self._next_backoff(backoff)

            reconnect_count += 1

    def _next_backoff(self, current: float) -> float:
        """Double with cap at ``reconnect_max_backoff_seconds``."""
        return min(current * 2, self._settings.reconnect_max_backoff_seconds)

    async def _sleep_with_cancel(self, seconds: float, stop_event: asyncio.Event) -> None:
        """Sleep ``seconds`` but wake up early if stop_event is set."""
        # TimeoutError = normal expiry; any other outcome propagates.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=seconds)

    # ------------------------------------------------------------------
    # Single session
    # ------------------------------------------------------------------

    def _hello(self, reconnect_count: int) -> AgentHello:
        """The first frame of a session.

        T-VMU — the exact installed bundle id, and the root updater's last verdict
        read NOW, not at boot: the updater writes it while this process runs (a
        refused update does not swap), and this echo is its only road to Council.
        """
        last_update = read_last_update_result(self._settings.update_dir)
        return AgentHello(
            agent_version=self._settings.agent_version,
            vm_name=self._settings.vm_name,
            os_arch=f"{platform.system().lower()}/{platform.machine()}",
            reconnect_count=reconnect_count,
            bundle_id=self._settings.bundle_id,
            last_update_status=last_update.status,
            last_update_error=last_update.error,
            last_update_bundle_id=last_update.bundle_id,
            # What Council may rely on this agent to do (RN-3.1c).
            capabilities=list(AGENT_CAPABILITIES),
        )

    async def _run_one_session(
        self,
        *,
        stop_event: asyncio.Event,
        reconnect_count: int,
    ) -> None:
        stub, channel = self._stub_factory()
        send_queue: asyncio.Queue[AgentMessage | None] = asyncio.Queue()

        async def _sender() -> AsyncIterator[AgentMessage]:
            while True:
                msg = await send_queue.get()
                if msg is None:
                    return
                yield msg

        metadata: list[tuple[str, str]] = [
            # HTTP/2 metadata keys must be lowercase; grpclib enforces it
            # and fails with a not-very-helpful error on mixed case.
            ("authorization", f"Bearer {self._settings.jwt_token.get_secret_value()}"),
        ]

        heartbeat_task: asyncio.Task[None] | None = None
        # Initialised here so the ``finally`` cleanup path is safe even
        # if we exit before reaching the inbound loop (e.g. handshake
        # rejection raises before ``handler_tasks`` would otherwise be
        # bound).  Empty set = nothing to cancel.
        handler_tasks: set[asyncio.Task[None]] = set()
        try:
            response_iter = stub.control_channel(_sender(), metadata=metadata)

            # Step 1: outbound hello.
            await send_queue.put(AgentMessage(hello=self._hello(reconnect_count)))

            # Step 2: inbound hello_ack (or protocol violation).
            try:
                first: CouncilMessage = await response_iter.__anext__()
            except StopAsyncIteration as exc:
                raise ProtocolError("stream closed before hello_ack") from exc

            # betterproto raises AttributeError when you touch a oneof
            # branch that isn't the selected one, so check the oneof
            # group BEFORE dereferencing.
            if _current_oneof(first, "payload") != "hello_ack":
                raise ProtocolError(
                    f"expected hello_ack as first frame, got {_frame_kind(first)}",
                )
            ack = first.hello_ack
            # The oneof check above guarantees hello_ack is populated;
            # assert to narrow the Optional for pyright.
            assert ack is not None  # noqa: S101

            if not ack.accepted:
                raise StreamRejectedError(
                    f"Council rejected hello: {ack.reason or '(no reason)'}",
                )

            logger.info(
                "stream connected",
                stream_id=ack.stream_id,
                reconnect_count=reconnect_count,
            )

            # T-VMU — write the stream-open liveness marker.  The root
            # updater's post-restart health gate reads this to confirm the
            # NEW code actually opened the Council stream (not just that
            # the process didn't crash on boot) before declaring an update
            # a success; its absence triggers the automatic rollback.
            write_liveness_marker(
                self._settings.health_dir,
                bundle_id=self._settings.bundle_id,
                agent_version=self._settings.agent_version,
                stream_id=ack.stream_id,
            )

            # Step 3: heartbeat loop runs concurrently with inbound dispatch.
            heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(send_queue, stop_event),
            )

            # Step 4: dispatch inbound frames until EOF / error.
            async def _send(msg: AgentMessage) -> None:
                await send_queue.put(msg)

            # Build the per-session AgentRpcDispatcher (T8.3.0.b) and
            # publish it on the instance so op handlers can issue
            # agent-initiated RPCs via ``self.current_dispatcher``.
            self._current_dispatcher = self._dispatcher_factory(_send)

            # Handler-task tracking is hoisted to the function top so
            # the ``finally`` block can cancel cleanly even on early-
            # exit error paths.  Handlers run detached from the read
            # loop because any handler that issues an agent-initiated
            # RPC (Push → fetch_push_credential, file_watcher →
            # task_diff_changed, …) awaits the reverse response, which
            # can only land on a SUBSEQUENT iteration of this same
            # loop.  Awaiting the handler inline therefore deadlocks
            # the loop and the RPC response in lockstep (Finding #5).
            # Each frame spawns its own task; the ``handler_tasks`` set
            # keeps strong refs so they're not GC'd mid-flight
            # (asyncio caveat — bare create_task results can vanish if
            # no one holds them).
            def _handler_done(task: asyncio.Task[None]) -> None:
                handler_tasks.discard(task)
                if task.cancelled():
                    return
                exc = task.exception()
                if exc is not None:
                    logger.exception(
                        "inbound handler raised — staying connected",
                        error=str(exc),
                        exc_info=exc,
                    )

            # Each inbound read is raced against ``stop_event`` so a shutdown
            # signal (SIGINT/SIGTERM) unblocks an idle reader immediately. A
            # plain ``async for`` parks in ``__anext__`` until Council sends the
            # next frame (or the connection breaks), so Ctrl-C hung the daemon
            # in the foreground (on a VM, systemd's SIGKILL masked it). The
            # ``stop_event.is_set()`` check is kept on the inbound side too in
            # case a frame and the signal land together.
            stop_wait: asyncio.Task[bool] = asyncio.create_task(stop_event.wait())
            try:
                while not stop_event.is_set():
                    read_task: asyncio.Task[CouncilMessage] = asyncio.create_task(
                        _read_next(response_iter),
                    )
                    done, _pending = await asyncio.wait(
                        {read_task, stop_wait},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if read_task not in done:
                        # stop_event fired first — cancel the parked read and
                        # exit; the ``finally`` below closes the channel.
                        read_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await read_task
                        break
                    try:
                        inbound = read_task.result()
                    except StopAsyncIteration:
                        break  # clean EOF from Council

                    # Route Council → agent reverse-direction responses to
                    # the dispatcher BEFORE the generic inbound handler.
                    # The handler API is for server-initiated RPC frames
                    # (`rpc_request`); reverse-direction `agent_rpc_response`
                    # frames belong to the dispatcher's pending-future
                    # registry alone (T8.3.0.a separate request_id namespace
                    # invariant).
                    if _current_oneof(inbound, "payload") == "agent_rpc_response":
                        rev = inbound.agent_rpc_response
                        assert rev is not None  # noqa: S101 — narrowed by oneof
                        self._current_dispatcher.handle_response(rev)
                        continue

                    handler_task = asyncio.create_task(
                        self._inbound_handler(inbound, _send),
                    )
                    handler_tasks.add(handler_task)
                    handler_task.add_done_callback(_handler_done)
            finally:
                stop_wait.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stop_wait

        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                # Absorb cancellation / any heartbeat exception so we
                # can close the channel cleanly.  The outer reconnect
                # loop surfaces persistent errors via dial failures on
                # the next iteration, not via the heartbeat task.
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await heartbeat_task
            # Cancel any in-flight detached inbound-handler tasks.  Their
            # AgentRpcDispatcher.call() awaits become NoActiveStreamError
            # on the next session because ``self._current_dispatcher`` is
            # nulled below — but the in-flight tasks themselves need a
            # cooperative cancel so they don't leak past the gRPC
            # channel close that frees the stream.
            for handler_task in list(handler_tasks):
                if not handler_task.done():
                    handler_task.cancel()
            if handler_tasks:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.gather(*handler_tasks, return_exceptions=True)
            # Drop the per-session dispatcher reference — pending
            # futures should never survive a reconnect because Council
            # loses the request_id namespace on stream reset.
            self._current_dispatcher = None
            # Signal the sender generator to exit.
            await send_queue.put(None)
            await close_channel_safely(channel)

    async def _heartbeat_loop(
        self,
        send_queue: asyncio.Queue[AgentMessage | None],
        stop_event: asyncio.Event,
    ) -> None:
        """Emit AgentHeartbeat every ``heartbeat_interval_seconds``.

        Carries real resource numbers since 2026-08-10. They were placeholder
        zeros from T3.5.b onward, which read as harmless — the heartbeat's other
        job, resetting Council's 60 s silence timer, never needed them. It was
        not harmless: the disk figure is the only signal that would have shown
        council-vm-laptop reaching 95 % before a live task failed to build its
        stack with nothing anywhere saying why.

        Sampling is best-effort and never raises (``host_resources``), because a
        heartbeat that dies over a metric turns a cosmetic gap into an agent that
        looks dead. A field that cannot be read stays 0 = "unknown", exactly what
        older agents send.
        """
        sampler = HostResourceSampler(disk_path=self._settings.work_dir)
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._settings.heartbeat_interval_seconds,
                )
            except TimeoutError:
                # Normal: interval expired without a stop signal — emit.
                pass
            else:
                # stop_event became set — exit without emitting one more.
                return

            reading = sampler.sample()
            await send_queue.put(
                AgentMessage(
                    heartbeat=AgentHeartbeat(
                        cpu_pct=reading.cpu_pct,
                        mem_used_bytes=reading.mem_used_bytes,
                        mem_total_bytes=reading.mem_total_bytes,
                        disk_used_bytes=reading.disk_used_bytes,
                        disk_total_bytes=reading.disk_total_bytes,
                        in_flight_rpcs=0,
                        # T10.4.followup-b.2 — propagate auto-detected
                        # outbound IP so agent-gateway can hydrate
                        # ``developer_vm.vm_host`` without operator
                        # typing the value.  Empty default = no-op
                        # forward on the gateway side.
                        vm_host=self._settings.vm_host,
                    ),
                ),
            )


# ----------------------------------------------------------------------
# Helpers — keep them out of the class to stay testable + stateless.
# ----------------------------------------------------------------------


def _frame_kind(msg: CouncilMessage) -> str:
    return _current_oneof(msg, "payload") or "empty"


def _current_oneof(msg: object, group: str) -> str | None:
    """Return the name of the populated oneof branch in ``group``, or None.

    betterproto exposes ``_group_current: dict[str, str]`` on each
    message instance, mapping group name → selected field name.
    """
    groups = getattr(msg, "_group_current", None)
    if isinstance(groups, dict):
        return groups.get(group)
    return None
