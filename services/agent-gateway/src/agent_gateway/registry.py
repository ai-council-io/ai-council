"""In-flight stream registry for agent-gateway (T3.6.c).

One ``StreamSession`` per connected VM, tracked in ``InFlightRegistry``
keyed by ``vm_id``.  The session is the meeting point between:

* **Inbound** — the servicer's ControlChannel loop reads frames from
  the agent, resolves matching ``pending`` futures on ``rpc_response``,
  and forwards ``exec_log`` frames to per-request queues.
* **Outbound** — DispatchToAgent (T3.6.d) puts an ``AgentMessage``
  onto the session's outbound queue + registers a pending future;
  the servicer's outbound writer task drains the queue into the
  gRPC stream.

Concurrency:

* An ``asyncio.Lock`` inside the registry serialises register /
  deregister / eviction so two parallel agent dials for the same
  vm_id can't both believe they own the slot.
* Per-session primitives (``pending``, ``log_queues``, outbound
  ``Queue``) run inside a single stream task — no intra-session
  locking required.

Duplicate vm_id policy: when a second agent dials with the same
``vm_id``, the old session is evicted — its pending futures get
cancelled (so Dispatch callers surface ``CancelledError`` instead
of hanging) and the new session takes the slot.  The old servicer
loop will notice its session is no longer the registered one on
its ``deregister`` call and silently exit.  This matches the VM
lifecycle: a VM that reconnects has restarted, so its prior
in-flight ops are orphaned anyway.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from resumable_turn_stream import EOF as _RTS_EOF
from resumable_turn_stream import ReplayHub

logger = logging.getLogger(__name__)

# End-of-stream sentinel pushed onto a log queue when the corresponding
# Exec op terminates (servicer receives the terminal ``RpcResponse``).
# StreamExecLogs readers drain the queue until they see this sentinel
# and then exit cleanly.  Distinct singleton object rather than ``None``
# so valid log payloads (if the schema ever allows null) never collide.
LOG_QUEUE_EOF: Final[object] = object()

# Backwards-compatible alias for the private name used inside this
# module.  Readers outside the registry compare against the public
# name so the sentinel identity is stable across imports.
_LOG_QUEUE_EOF: Final[object] = LOG_QUEUE_EOF

# Prompt-event stream sentinel (P6.5, T6.10.c). The replay buffer + subscriber
# fan-out + completion marker now live in the shared ``resumable_turn_stream``
# core (used by both agent-gateway and claude-bridge), so the EOF sentinel is
# re-exported FROM that package — its identity must be the package's so readers
# (internal_servicer, tests) that ``import PROMPT_EVENT_QUEUE_EOF`` compare
# against the same object the hub pushes on close.
PROMPT_EVENT_QUEUE_EOF: Final[object] = _RTS_EOF


class TurnSupervisorLike(Protocol):
    """The slice of ``turn_supervisor.TurnSupervisor`` its holders need.

    Declared structurally rather than imported so this module stays free of
    proto types (see the module docstring's transport-neutrality note) — the
    supervisor synthesizes ``PromptEvent`` terminals and therefore cannot be
    imported here without dragging betterproto into every registry test.

    Covers what the ControlChannel handler uses as well as the session's own
    calls, because the handler now reaches the supervisor THROUGH the session
    (it is the agent's, not the stream's) and sees it at this type.
    """

    def attach_or_arm(
        self, request_id: str, task_id: str, idle_timeout: float,
    ) -> tuple[asyncio.Future[object], bool]: ...

    async def emit(self, request_id: str, event: object) -> None: ...

    async def complete(self, request_id: str, rpc_response: object) -> bool: ...

    def resume(self, request_id: str, *, clear_all: bool = False) -> None: ...

    def detach_waiter(
        self, request_id: str, future: asyncio.Future[object],
    ) -> None: ...

    async def terminalize(self, request_id: str, *, code: str, message: str) -> None: ...
    async def terminalize_all_agent_gone(self) -> None: ...

    @property
    def armed_turns(self) -> frozenset[str]: ...


@dataclass
class StreamSession:
    """Per-VM session state shared between ControlChannel handler and
    internal DispatchToAgent RPC.

    Typed with ``Any`` for the queued values because the session is
    agnostic about the exact envelope shape — the servicer feeds in
    ``AgentMessage`` outbound frames and ``RpcResponse`` /
    ``ExecLogLine`` inbound payloads, and keeping the registry free
    of proto imports keeps it transport-neutral for testing.
    """

    vm_id: str

    # Outbound frames to the agent — DispatchToAgent pushes, the
    # servicer's writer task drains into the gRPC stream.
    outbound: asyncio.Queue[Any] = field(default_factory=asyncio.Queue)

    # request_id → Future[RpcResponse].  DispatchToAgent awaits the
    # future; the servicer's rpc_response handler resolves it.
    _pending: dict[str, asyncio.Future[Any]] = field(default_factory=dict)

    # request_id → LIST of subscriber Queues[ExecLogLine | EOF].  StreamExecLogs
    # (T3.6.d) drains these; the servicer's exec_log handler FANS OUT each line to
    # every subscriber. A list (not one queue) so MULTIPLE concurrent readers —
    # e.g. the same task open in two browser tabs — each get the FULL stream; a
    # single shared queue is single-consumer (destructive get) and splits events
    # across readers. Each queue carries ``_LOG_QUEUE_EOF`` as its terminal frame.
    _log_queues: dict[str, list[asyncio.Queue[Any]]] = field(default_factory=dict)

    # request_ids whose log queue has already been closed.  Readers
    # that open the queue late (after the op terminated) need to get a
    # clean EOF immediately rather than blocking forever.  Bounded by
    # number of Exec ops per session — reset on deregister.
    _completed_logs: set[str] = field(default_factory=set)

    # Prompt-event streaming (P6.5, T6.10.c): replay buffer + multi-subscriber
    # fan-out + completion marker, keyed by request_id. Delegated to the shared
    # ``resumable_turn_stream`` core so the SAME hardened logic backs both the
    # workspace transport (here) and the chat transport (claude-bridge). Two
    # tabs on one task both get the full stream; a tab attaching mid-turn is
    # seeded from the replay buffer.
    _prompt_hub: ReplayHub = field(default_factory=ReplayHub)

    # request_id → task_id for in-flight workspace RunPrompt turns.  Set by
    # the internal DispatchToAgent path (which sees the RunPromptRequest) so
    # the prompt-event persister — driven later from the agent's reverse
    # stream, where only request_id is on the frame — can scope each turn's
    # chat-history rows to the right task.
    _prompt_task_ids: dict[str, str] = field(default_factory=dict)

    # Owner of this connection's workspace-turn lifetimes (watchdogs + the
    # persist/fan-out funnel).  Attached by the ControlChannel handler, which
    # is where the per-connection persister lives; ``None`` in tests that
    # exercise the raw session, where turn arming degrades to buffering only.
    _turn_supervisor: TurnSupervisorLike | None = None

    # How many control streams are attached to this VM right now. Normally 1;
    # briefly 2 while a reconnecting agent's new stream overlaps the old one's
    # teardown, and 0 only when the agent really has no way back — see
    # ``detach_stream``.
    _streams: int = 0

    # ------------------------------------------------------------------
    # Pending-request futures (Dispatch path)
    # ------------------------------------------------------------------

    def register_pending(self, request_id: str) -> asyncio.Future[Any]:
        """Create + track a future for ``request_id``.

        Raises ``ValueError`` on duplicate — DispatchToAgent is
        expected to mint globally-unique request_ids (T3.6.d will
        use uuid4).
        """
        if request_id in self._pending:
            raise ValueError(f"request_id already pending: {request_id}")
        loop = asyncio.get_event_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[request_id] = future
        return future

    def is_pending(self, request_id: str) -> bool:
        return request_id in self._pending

    def resolve_pending(self, request_id: str, value: object) -> bool:
        """Set the future for ``request_id`` and drop it from tracking.

        Returns ``True`` if a pending future existed and was resolved,
        ``False`` when the request was unknown (cancelled / timed out
        before the agent replied — silently dropped).
        """
        future = self._pending.pop(request_id, None)
        if future is None:
            return False
        if not future.done():
            future.set_result(value)
        return True

    def cancel_all_pending(self) -> None:
        """Cancel every tracked future — used on session teardown."""
        for future in self._pending.values():
            if not future.done():
                future.cancel()
        self._pending.clear()

    # ------------------------------------------------------------------
    # Per-request log queues (Exec path)
    # ------------------------------------------------------------------

    def open_log_queue(self, request_id: str) -> asyncio.Queue[Any]:
        """Register a NEW subscriber queue for ``request_id`` and return it.

        Each reader (e.g. each browser tab) gets its OWN queue so the fan-out in
        :meth:`push_log` delivers every line to all of them. (A single shared
        queue would split lines across readers — destructive single-consumer get.)

        If the op already completed (close_log_queue fired first), a one-shot
        queue pre-seeded with EOF is returned (NOT registered) so the late reader
        sees clean EOF instead of blocking forever.
        """
        if request_id in self._completed_logs:
            late_queue: asyncio.Queue[Any] = asyncio.Queue()
            late_queue.put_nowait(_LOG_QUEUE_EOF)
            return late_queue
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._log_queues.setdefault(request_id, []).append(queue)
        return queue

    def release_log_queue(self, request_id: str, queue: asyncio.Queue[Any]) -> None:
        """Deregister one subscriber queue (reader disconnected / drain ended).

        Keeps a closed tab's queue from lingering in the fan-out set. Idempotent.
        """
        subs = self._log_queues.get(request_id)
        if subs is None:
            return
        with contextlib.suppress(ValueError):
            subs.remove(queue)
        if not subs:
            self._log_queues.pop(request_id, None)

    async def push_log(self, request_id: str, line: object) -> None:
        """Fan one log line out to EVERY subscriber queue for the request.

        No-op when no reader is attached — a busy agent doing Exec without a
        consumer must not accumulate unbounded state. Iterates a snapshot so a
        concurrent ``release_log_queue`` can't break the loop.
        """
        for queue in list(self._log_queues.get(request_id, ())):
            await queue.put(line)

    def close_log_queue(self, request_id: str) -> None:
        """Signal end-of-stream to EVERY subscriber for ``request_id``.

        Pushes EOF to each subscriber queue (blocked readers wake + exit), drops
        the request from the open-map, and records it completed so a late
        ``open_log_queue`` gets a one-shot EOF instead of dangling.
        """
        subs = self._log_queues.pop(request_id, None)
        if subs is not None:
            for queue in subs:
                queue.put_nowait(_LOG_QUEUE_EOF)
        self._completed_logs.add(request_id)

    def close_all_log_queues(self) -> None:
        """Signal EOF on every open log queue — used on session teardown.

        Matches ``cancel_all_pending`` for the log-stream path: readers
        blocked on ``queue.get`` wake up with the sentinel and exit.
        """
        for request_id in list(self._log_queues.keys()):
            self.close_log_queue(request_id)

    # ------------------------------------------------------------------
    # Per-request prompt-event queues (RunPrompt path, P6.5 / T6.10.c)
    # ------------------------------------------------------------------

    def ensure_turn_supervisor(
        self, factory: Callable[[StreamSession], TurnSupervisorLike],
    ) -> TurnSupervisorLike:
        """Return this VM's turn-lifetime owner, creating it on first attach.

        Get-or-create rather than set, because the supervisor holds the live
        turns' watchdogs and their ``request_id → task_id`` scoping: a
        reconnecting stream that installed a fresh one would orphan every turn
        the previous stream armed — the events would keep arriving and be
        dropped as unattributable. Synchronous on purpose (no await inside), so
        two streams racing to attach cannot both run the factory.
        """
        if self._turn_supervisor is None:
            self._turn_supervisor = factory(self)
        return self._turn_supervisor

    @property
    def turn_supervisor(self) -> TurnSupervisorLike | None:
        return self._turn_supervisor

    def attach_or_arm_turn(
        self, request_id: str, task_id: str, idle_timeout: float,
    ) -> tuple[asyncio.Future[Any], bool]:
        """Register interest in a workspace turn's outcome; arm it if new.

        Returns ``(future, should_forward)`` — see
        ``TurnSupervisor.attach_or_arm``.  The silence clock lives in the
        supervisor, NOT in the dispatch RPC that calls this: a caller hanging
        up must not decide whether the turn is over (the bug that lost 28
        minutes of an agent's work), and a re-dispatch must never forward a
        second copy of a running turn.  Without a supervisor attached this
        degrades to the pre-supervisor behaviour — scope + buffer + a plain
        pending future, no watchdog.
        """
        if self._turn_supervisor is not None:
            return self._turn_supervisor.attach_or_arm(
                request_id, task_id, idle_timeout,
            )
        future = self.register_pending(request_id)
        self.set_prompt_task_id(request_id, task_id)
        self.activate_prompt_event_buffer(request_id)
        return future, True

    def resume_turn(self, request_id: str, *, clear_all: bool = False) -> None:
        """A human answer landed for a parked turn: unwind its suspension.

        Delegation only — without a supervisor nothing is ever parked.
        """
        if self._turn_supervisor is not None:
            self._turn_supervisor.resume(request_id, clear_all=clear_all)

    def detach_turn_waiter(
        self, request_id: str, future: asyncio.Future[Any],
    ) -> None:
        """One dispatch caller gave up: drop its interest, keep the turn.

        With a supervisor the turn stays armed for the next attacher; without
        one the future lives in ``_pending`` and is removed so a late response
        finds nothing to resolve (the pre-supervisor cleanup).
        """
        if self._turn_supervisor is not None:
            self._turn_supervisor.detach_waiter(request_id, future)
            return
        self.resolve_pending(request_id, None)

    async def terminalize_all_turns_agent_gone(self) -> None:
        """Write a terminal for every turn still in flight — agent is gone."""
        if self._turn_supervisor is not None:
            await self._turn_supervisor.terminalize_all_agent_gone()

    # ------------------------------------------------------------------
    # Control-stream attachment
    # ------------------------------------------------------------------

    def attach_stream(self) -> asyncio.Queue[Any]:
        """Bind one more control stream to this VM; return ITS outbound queue.

        A fresh queue per stream, because the previous stream's writer task is
        still draining when the replacement registers: sharing one queue lets a
        dying writer take a frame off it and fail to send it, and the frame is
        gone. Rotating hands the old writer a queue nobody else feeds, so it
        starves and exits instead of stealing.
        """
        self._streams += 1
        self.outbound = asyncio.Queue()
        return self.outbound

    def detach_stream(self) -> int:
        """Unbind one control stream; return how many remain.

        Zero means the agent has no way to reach Council right now — the only
        state from which "the agent is gone" can be concluded. Counting rather
        than comparing session identity makes the conclusion independent of the
        order in which the old stream's teardown and the new stream's
        registration happen to run, which is exactly the ordering that produced
        the 2026-08-05 false disconnect.
        """
        self._streams = max(0, self._streams - 1)
        return self._streams

    @property
    def attached_streams(self) -> int:
        return self._streams

    def set_prompt_task_id(self, request_id: str, task_id: str) -> None:
        """Record the ``task_id`` a workspace RunPrompt turn belongs to.

        Set at dispatch time (the only point that sees the RunPromptRequest);
        read by the prompt-event persister when the agent's frames — which
        carry only ``request_id`` — start arriving.
        """
        if request_id and task_id:
            self._prompt_task_ids[request_id] = task_id

    def get_prompt_task_id(self, request_id: str) -> str:
        """Return the ``task_id`` for an in-flight turn, or ``""`` if unknown."""
        return self._prompt_task_ids.get(request_id, "")

    # Prompt-event streaming — thin delegations to the shared ``ReplayHub``
    # (resumable_turn_stream). Method names + semantics are preserved so callers
    # (internal_servicer, servicer, tests) are unchanged; the hardened buffer /
    # fan-out / completion logic lives once in the package.
    def activate_prompt_event_buffer(self, request_id: str) -> None:
        """Start buffering a turn's events at dispatch — BEFORE the turn is
        forwarded to the agent — so the events it emits immediately (augment note,
        first tokens, tool calls) are captured for whichever subscriber attaches
        next, instead of being dropped in the subscribe-vs-emit race. Idempotent."""
        self._prompt_hub.activate(request_id)

    def open_prompt_event_queue(self, request_id: str) -> asyncio.Queue[Any]:
        """Register a NEW subscriber queue for ``request_id`` and return it.

        Each ``StreamPromptEvents`` reader (each browser tab) gets its OWN queue,
        seeded with the turn's replay buffer so a reader attaching mid-turn still
        gets the events emitted before it subscribed. Returns a one-shot EOF-
        seeded queue when the op already completed (late reader → clean EOF).
        """
        return self._prompt_hub.subscribe(request_id)

    def release_prompt_event_queue(
        self, request_id: str, queue: asyncio.Queue[Any],
    ) -> None:
        """Deregister one subscriber queue (a tab closed / its drain ended)."""
        self._prompt_hub.release(request_id, queue)

    async def push_prompt_event(self, request_id: str, event: object) -> None:
        """Buffer + fan one ``PromptEvent`` out to EVERY subscriber for the request.

        Outside the ``activate_prompt_event_buffer`` → ``close`` window the event
        is dropped (orphan)."""
        await self._prompt_hub.publish(request_id, event)

    def is_prompt_event_stream_active(self, request_id: str) -> bool:
        """True while ``request_id``'s replay buffer is live (armed, not closed).

        A closed key cannot be re-activated, so this is what a turn stood down
        rather than ended (ADR-069) must still report — otherwise its retry
        runs with every subscriber already at EOF.
        """
        return self._prompt_hub.is_active(request_id)

    def close_prompt_event_queue(self, request_id: str) -> None:
        """Signal end-of-stream to EVERY subscriber + retire the replay buffer."""
        self._prompt_hub.close(request_id)
        # Turn over — drop the task-id mapping too (registry-specific; the
        # persister already captured the scope on the turn's first event).
        self._prompt_task_ids.pop(request_id, None)

    def close_all_prompt_event_queues(self) -> None:
        """Signal EOF on every open prompt-event queue — used on
        session teardown.  Parallel to :meth:`close_all_log_queues`."""
        self._prompt_hub.close_all()


class InFlightRegistry:
    """Maps ``vm_id`` → the agent's ``StreamSession``.

    The session belongs to the AGENT, not to the control stream that happens
    to be carrying its traffic. An agent redials for reasons that say nothing
    about its work — a proxy idle-timeout, a dropped TCP connection, a
    heartbeat gap — and its turns, their watchdogs, their event scoping and
    their live subscribers all have to survive that. So a reconnect attaches a
    second stream to the same session; the session is only torn down when no
    stream is attached and none comes back within the grace window.

    All mutation goes through an ``asyncio.Lock`` so concurrent
    register / deregister calls from parallel stream handlers can't
    interleave in ways that leave the map inconsistent.
    """

    def __init__(self, agent_grace_seconds: float = 30.0) -> None:
        self._sessions: dict[str, StreamSession] = {}
        self._lock = asyncio.Lock()
        self._grace = agent_grace_seconds
        # vm_id → pending "the agent did not come back" task.
        self._departures: dict[str, asyncio.Task[None]] = {}
        # vm_id → turns Council terminalized while the agent was unreachable.
        # The agent may still be running them (a worker is not killed by its
        # control stream dropping), so they are cancelled the moment it dials
        # back in — otherwise the abandoned worker keeps writing into the task
        # stand and collides with whatever the next turn starts there.
        self._abandoned: dict[str, set[str]] = {}
        # vm_id → what its agent said it can do when it last dialled in (``AgentHello.capabilities``),
        # read by the dispatch path before it relies on one (RN-3.1c). Kept across a departure: the
        # next dial replaces it, and nothing is dispatched to an agent that is not connected.
        self._capabilities: dict[str, frozenset[str]] = {}

    def capabilities_of(self, vm_id: str) -> frozenset[str]:
        """What the agent of ``vm_id`` said it can do; empty for an agent predating the field, or unseen."""
        return self._capabilities.get(vm_id, frozenset())

    async def register(
        self, vm_id: str, *, reconnect_count: int = 1, capabilities: frozenset[str] = frozenset(),
    ) -> StreamSession:
        """Attach a control stream for ``vm_id`` and return the VM's session.

        Returns the EXISTING session when the agent already had one: the turns
        it armed keep their watchdogs, their ``request_id → task_id`` scoping
        and their subscribers, and no terminal is written for work that is
        still running. Only the outbound queue is rotated, so the outgoing
        stream's writer cannot swallow frames meant for the new one.

        EXCEPT when the arriving agent is a different PROCESS than the one that
        armed those turns. Carrying a turn over is only right while someone is
        still running it; a worker dies with the process that spawned it, so its
        terminal ``RpcResponse`` can never arrive and the dispatch waiting on it
        hangs for its whole budget (reproduced 2026-08-06: six minutes of silence
        and counting, and the unexplained 15:19→16:19 hang the day before).

        Two signals decide it and neither is sufficient alone:

        * ``attached_streams`` — if a stream is STILL attached, the previous
          process is alive and working. Its turns are untouchable; ending them
          is the original false-disconnect bug (two agent daemons on one vm_id).
        * ``reconnect_count`` — the agent's own monotonic counter from
          ``AgentHello``, reset to 0 when the process starts. Zero means a fresh
          process; above zero means the same process re-establishing its stream.
        """
        async with self._lock:
            session = self._sessions.get(vm_id)
            if session is None:
                session = StreamSession(vm_id=vm_id)
                self._sessions[vm_id] = session
            self._capabilities[vm_id] = capabilities
            self._cancel_departure(vm_id)
            orphaned = (
                session.attached_streams == 0
                and reconnect_count == 0
                and bool(_armed_turns(session))
            )
            if orphaned:
                logger.warning(
                    "a fresh agent process attached to vm_id=%s while turns "
                    "were still armed — their workers died with the previous "
                    "process; ending them instead of waiting forever",
                    vm_id,
                )
                await session.terminalize_all_turns_agent_gone()
                session.cancel_all_pending()
            session.attach_stream()
            abandoned = self._abandoned.pop(vm_id, set())
        for request_id in abandoned:
            await _request_turn_cancel(session, request_id)
        return session

    async def deregister(self, vm_id: str, session: StreamSession) -> None:
        """Detach one control stream — idempotent.

        Tears the session down only once NO stream is attached and the grace
        window passes without the agent dialling back. An old stream's cleanup
        running after the replacement registered simply brings the count from
        two back to one and changes nothing, which is the whole point.
        """
        async with self._lock:
            if self._sessions.get(vm_id) is not session:
                return
            if session.detach_stream() > 0:
                return
            if self._grace <= 0:
                await self._depart(vm_id, session)
                return
            self._departures[vm_id] = asyncio.create_task(
                self._depart_after_grace(vm_id, session),
                name=f"agent-departure:{vm_id}",
            )

    async def get(self, vm_id: str) -> StreamSession | None:
        """Look up the current session for ``vm_id`` (lock-free read is
        safe because dict.get is atomic in CPython, but we still take
        the lock for consistency across register/deregister windows).
        """
        async with self._lock:
            return self._sessions.get(vm_id)

    # ------------------------------------------------------------------
    # Departure
    # ------------------------------------------------------------------

    def _cancel_departure(self, vm_id: str) -> None:
        task = self._departures.pop(vm_id, None)
        if task is not None and not task.done():
            task.cancel()

    async def _depart_after_grace(
        self, vm_id: str, session: StreamSession,
    ) -> None:
        await asyncio.sleep(self._grace)
        async with self._lock:
            self._departures.pop(vm_id, None)
            # Re-check under the lock: a register may have landed while we
            # slept and cancelled us a moment too late.
            if self._sessions.get(vm_id) is not session:
                return
            if session.attached_streams > 0:
                return
            await self._depart(vm_id, session)

    async def _depart(self, vm_id: str, session: StreamSession) -> None:
        """The agent is gone: end its turns and release everything.

        Must be called with the lock held. Terminalizing comes BEFORE the
        queues are torn down — the terminal event travels the normal
        persist-then-fan-out path and a retired replay buffer would swallow it.
        """
        armed = _armed_turns(session)
        await session.terminalize_all_turns_agent_gone()
        if armed:
            self._abandoned.setdefault(vm_id, set()).update(armed)
        session.cancel_all_pending()
        session.close_all_log_queues()
        session.close_all_prompt_event_queues()
        self._sessions.pop(vm_id, None)


def _armed_turns(session: StreamSession) -> set[str]:
    supervisor = session.turn_supervisor
    return set(supervisor.armed_turns) if supervisor is not None else set()


async def _request_turn_cancel(session: StreamSession, request_id: str) -> None:
    """Ask the agent to stop a turn Council has already given up on.

    Imported lazily: this module is deliberately free of proto types (see the
    module docstring's transport-neutrality note) and a top-level import would
    drag betterproto into every registry test.
    """
    from ai_council_proto.ai_council.agent.v1 import (  # noqa: PLC0415
        CancelTurnRequest,
        CouncilMessage,
        RpcRequest,
    )

    logger.info(
        "cancelling abandoned turn on reconnect: vm_id=%s request_id=%s",
        session.vm_id, request_id,
    )
    await session.outbound.put(
        CouncilMessage(
            rpc_request=RpcRequest(
                request_id=f"cancel-{request_id}",
                cancel_turn=CancelTurnRequest(prompt_request_id=request_id),
            ),
        ),
    )
