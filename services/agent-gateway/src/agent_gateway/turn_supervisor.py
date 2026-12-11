"""Owner of a workspace turn's lifetime, independent of the dispatch RPC.

Why this exists
---------------

A workspace turn used to live and die with the ``DispatchToAgent`` call that
started it: the RPC handler's ``finally`` retired the turn's event stream on
every failure path.  That conflated two unrelated lifetimes and produced the
"turn died silently" incident:

* the caller's transport deadline expired while the agent was still working;
* the handler retired the replay buffer AND dropped the ``request_id →
  task_id`` mapping;
* every subsequent event the agent produced was then unattributable — dropped
  from history AND from the live stream ("orphan"), unrecoverable because the
  replay buffer had gone with the mapping;
* nothing terminal was ever written, so the UI waited forever.

The rule this module encodes: **a dispatch call failing is not a turn ending.**
A turn ends when the agent sends its terminal ``RpcResponse``, when the agent
goes away, or when the turn's own budget runs out — and in every one of those
cases a terminal row is written (ADR-043 invariant I3, "single completion
oracle": the UI derives 'done' from the persisted terminal row).

What the budget measures
------------------------

Since incident 50952b78 (2026-08-06) the budget measures **silence, not
lifetime**.  The old absolute wall-clock budget armed at dispatch and killed
turns that were actively working — one was terminated in the very second it
generated its final reply.  Now:

* every event the agent emits refreshes the deadline (``emit`` is the single
  funnel every event passes through, so liveness is observed, not probed);
* a turn parked on a human answer (``permission_request`` /
  ``question_raised``) suspends the clock altogether — waiting for a human is
  legitimate silence, and the VM runner already enforces its own tiered idle
  watchdog for genuine hangs;
* a turn is a state machine ``UNKNOWN → ARMED → TERMINAL``: a re-dispatch for
  an armed turn attaches to the existing outcome instead of forwarding a
  second copy, and a re-dispatch for a terminal turn receives the recorded
  outcome (tombstone) instead of starting a second worker in the same stand.

What it owns
------------

* the per-turn watchdog that enforces the silence budget on a timer of its
  own, so terminalization no longer depends on anyone still holding the RPC
  open;
* the single funnel every prompt event goes through — persist to chat history
  first, then fan out to live subscribers — so a gateway-synthesized terminal
  is indistinguishable from an agent-produced one downstream;
* the outcome futures every attached dispatch caller waits on, resolved by
  whichever ending wins.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from ai_council_proto.ai_council.agent.v1 import (
    ErrorEvent,
    PromptEvent,
    RpcResponse,
    RunPromptResponse,
)
from ai_council_shared.prompt_events import current_oneof, run_prompt_was_deferred

if TYPE_CHECKING:  # pragma: no cover — import cycle only matters for typing
    from agent_gateway.prompt_persistence import PromptEventPersister
    from agent_gateway.registry import StreamSession

logger = logging.getLogger(__name__)

# ``ErrorEvent.code`` values this module mints.  Stable strings — the UI keys
# its rendering off them and they land in ``chat_messages.payload.code``.
TIMEOUT_CODE: Final[str] = "timeout"
AGENT_DISCONNECTED_CODE: Final[str] = "agent_disconnected"

_AGENT_GONE_MESSAGE: Final[str] = (
    "The agent disconnected before finishing this turn."
)

# Exact refusal the workspace agent returns when Council re-forwards a
# RunPrompt whose runner is still registered (council-agent
# ``turn/gates.py::refuse_redelivery``).  The frame loop matches this prefix to attach
# to the in-flight turn instead of finalizing it with a failure — the agent
# still owns the turn and will send the real terminal under this request_id.
DUPLICATE_IN_FLIGHT_PREFIX: Final[str] = (
    "a turn is already in flight for request_id="
)

# Event branches that park the turn on a human: the clock stops until the
# matching answer arrives (see ``resume``).
_SUSPEND_BRANCHES: Final[frozenset[str]] = frozenset(
    {"permission_request", "question_raised"},
)

# How many terminal outcomes stay answerable for late re-dispatches.  Bounded
# because a tombstone lives until the session tears down; eviction order is
# oldest-first.
_TOMBSTONE_CAP: Final[int] = 512


def turn_idle_timeout_message(idle_seconds: int) -> str:
    """Honest terminal text for a turn killed by the silence watchdog.

    The message this replaced claimed the turn "never started" and was "safe
    to re-send" — a lie for a turn that had been working for an hour and was
    killed mid-reply.  This one states what actually happened and points the
    user at the diff before they decide to re-send.
    """
    return (
        f"The agent was working on this turn but went silent for "
        f"{idle_seconds} seconds, so Council stopped it. Partial changes "
        f"may already be in the task's stand — check the diff before "
        f"re-sending the message; re-sending is not automatically safe."
    )


@dataclass
class _TurnClock:
    """Mutable timing state of one armed turn.

    ``deadline`` is a monotonic loop-time instant: the last observed activity
    plus ``idle_timeout``.  ``pending_human_answers`` > 0 parks the watchdog:
    each suspend event increments it, each delivered answer decrements it.

    ``waiters`` holds one future per attached dispatch caller.  They are NOT
    a single shared future: asyncio cancels a future when the task awaiting
    it is cancelled, so one caller giving up must not resolve (or cancel)
    everyone else's wait.
    """

    idle_timeout: float
    deadline: float
    pending_human_answers: int = 0
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    waiters: list[asyncio.Future[object]] = field(default_factory=list)


class TurnSupervisor:
    """Per-agent-connection owner of every in-flight workspace turn.

    Created alongside the connection's :class:`PromptEventPersister` in the
    ControlChannel handler and attached to the session, so the dispatch path
    (a different RPC, on a different task) can arm turns through it.
    """

    def __init__(
        self,
        session: StreamSession,
        persister: PromptEventPersister,
    ) -> None:
        self._session = session
        self._persister = persister
        # request_id → clock.  Membership IS the ARMED state: ``complete`` /
        # ``terminalize`` pop it synchronously, so exactly one of any racing
        # endings wins and every other ending call becomes a no-op.
        self._clocks: dict[str, _TurnClock] = {}
        # request_id → watchdog task enforcing the silence budget.
        self._watchdogs: dict[str, asyncio.Task[None]] = {}
        # request_id → outcome of a turn that already ended.  Lets a late
        # re-dispatch receive what happened instead of starting a second
        # worker.  Insertion-ordered so the cap evicts oldest first.
        self._tombstones: OrderedDict[str, object] = OrderedDict()

    # ------------------------------------------------------------------
    # Turn lifecycle
    # ------------------------------------------------------------------

    def attach_or_arm(
        self, request_id: str, task_id: str, idle_timeout: float,
    ) -> tuple[asyncio.Future[object], bool]:
        """Register interest in a turn's outcome; arm it if it is new.

        Returns ``(future, should_forward)``:

        * UNKNOWN → ARMED: scopes events to ``task_id``, starts buffering,
          starts the silence watchdog, and the caller must forward the request
          to the agent.
        * ARMED: the caller only attaches — a re-dispatch must NOT forward a
          second copy of the same turn to the agent (that is how two workers
          end up editing one stand).
        * TERMINAL: the future is already resolved with the recorded outcome
          (tombstone) — nothing to forward, nothing to wait for.

        Fully synchronous: the state transition happens before the caller's
        first await, so an attach racing a concurrent ending lands in the
        winner's waiter list or reads the tombstone — never both, never
        neither.
        """
        loop = asyncio.get_running_loop()
        if not request_id:
            future = loop.create_future()
            future.set_result(
                RpcResponse(
                    request_id="",
                    error="dispatch without a request_id cannot be armed",
                ),
            )
            return future, False
        tombstone = self._tombstones.get(request_id)
        if tombstone is not None:
            future = loop.create_future()
            future.set_result(tombstone)
            return future, False
        clock = self._clocks.get(request_id)
        if clock is not None:
            future = loop.create_future()
            clock.waiters.append(future)
            return future, False

        # UNKNOWN → ARMED.
        self._session.set_prompt_task_id(request_id, task_id)
        # Buffer from NOW, before the request reaches the agent, so events it
        # emits immediately are not lost to the subscribe-vs-emit race.
        self._session.activate_prompt_event_buffer(request_id)
        clock = _TurnClock(
            idle_timeout=idle_timeout,
            deadline=loop.time() + idle_timeout,
        )
        future = loop.create_future()
        clock.waiters.append(future)
        self._clocks[request_id] = clock
        self._watchdogs[request_id] = asyncio.create_task(
            self._watch(request_id),
            name=f"turn-watchdog:{request_id}",
        )
        return future, True

    async def emit(self, request_id: str, event: object) -> None:
        """The one funnel for a turn's events: persist, then fan out.

        Persist-before-fan-out matches the ordering the terminal path relies
        on (contract I2, no-gap recoverability): whatever a live subscriber
        has seen is already durable in history.

        Also the liveness signal: every event refreshes the silence deadline,
        and a suspend event parks the clock until a human answers.
        """
        self._note_activity(request_id, current_oneof(event, "payload"))
        self._persister.record(
            self._session.get_prompt_task_id(request_id), request_id, event,
        )
        await self._session.push_prompt_event(request_id, event)

    def resume(self, request_id: str, *, clear_all: bool = False) -> None:
        """A human answer arrived for a parked turn: unwind the suspension.

        ``clear_all`` is the ``cancel_turn`` shape: the turn is being wound
        down, so every outstanding question stops mattering at once.  A plain
        resume unwinds one answer; the counter clamps at zero because drift
        in either direction must degrade to "the idle clock runs" (one
        backstop cycle), never to "parked forever".
        """
        clock = self._clocks.get(request_id)
        if clock is None:
            return
        if clear_all:
            clock.pending_human_answers = 0
        else:
            clock.pending_human_answers = max(0, clock.pending_human_answers - 1)
        if clock.pending_human_answers == 0:
            clock.deadline = asyncio.get_running_loop().time() + clock.idle_timeout
        clock.wake.set()

    async def complete(self, request_id: str, rpc_response: object) -> bool:
        """End a turn that terminalized on its own (agent's ``RpcResponse``).

        Synchronously moves ARMED → TERMINAL so a racing ``terminalize`` sees
        the turn gone and becomes a no-op — exactly one ending writes rows and
        resolves waiters.  Flushes + closes the history stream BEFORE retiring
        the replay buffer, so a client reconnecting in that window never finds
        the tail missing from both places.

        A DEFERRED reply (ADR-069) ends the DISPATCH without ending the turn,
        so it does neither of those things. The agent is saying it could not
        start, Council will send the same prompt again under the same
        request_id, and both bookkeeping halves would sabotage that:

        * a tombstone answers every retry with the recorded "not now", so the
          prompt never reaches the agent again — and never runs;
        * retiring the stream marks it completed, and a completed key cannot be
          re-activated: the retry would run with every live subscriber already
          at EOF, its answer surfacing only later and by poll.

        So a deferral stands the turn down instead: watchdog cancelled, waiters
        released, clock dropped, and the live stream left open across the gap,
        so the retry re-arms the same key and continues into the same stream.
        The HISTORY stream is still flushed and closed — whatever the deferral
        said (the "finish the open sign-in card" notice) becomes durable, and
        the persister reopens lazily on the retry's first event, so a prompt
        that is never retried leaves nothing hanging.

        Returns ``False`` for a turn this supervisor does not own (never armed
        here, or already ended); the frame loop then falls back to resolving
        the op like any non-turn response.
        """
        clock = self._clocks.pop(request_id, None)
        if clock is None:
            return False
        self._cancel_watchdog(request_id)
        if run_prompt_was_deferred(rpc_response):
            await self._persister.close(request_id)
            self._resolve_waiters(clock.waiters, rpc_response)
            return True
        self._record_tombstone(request_id, rpc_response)
        await self._retire(request_id)
        self._resolve_waiters(clock.waiters, rpc_response)
        return True

    async def terminalize(
        self, request_id: str, *, code: str, message: str,
    ) -> None:
        """End a turn that will never terminalize on its own.

        Synthesizes an ``error`` event and pushes it through the normal funnel,
        so it becomes a real terminal row in chat history (state-service maps
        ``error`` to a terminal) and reaches live subscribers — then closes the
        turn exactly like a natural ending and resolves every attached dispatch
        waiter with the synthesized outcome.

        No-op for a turn that is not armed: already finished, never started, or
        a concurrent ending won the race.
        """
        clock = self._clocks.pop(request_id, None)
        if clock is None:
            return
        watchdog = self._watchdogs.pop(request_id, None)
        # The watchdog calls us on expiry; cancelling ourselves there would
        # abort the very terminal we are about to write.
        if (
            watchdog is not None
            and watchdog is not asyncio.current_task()
            and not watchdog.done()
        ):
            watchdog.cancel()
        tombstone = RpcResponse(
            request_id=request_id,
            error=message,
            # Proto convention: on error the response oneof branch is still
            # populated (zero response) so consumers can switch on request
            # type without tracking it separately.
            run_prompt=RunPromptResponse(),
        )
        self._record_tombstone(request_id, tombstone)
        logger.warning(
            "terminalizing turn %s: %s (%s)", request_id, message, code,
        )
        await self.emit(
            request_id,
            PromptEvent(
                request_id=request_id,
                error=ErrorEvent(message=message, code=code),
            ),
        )
        await self._retire(request_id)
        self._resolve_waiters(clock.waiters, tombstone)
        await self._request_agent_cancel(request_id)

    def detach_waiter(
        self, request_id: str, future: asyncio.Future[object],
    ) -> None:
        """One dispatch caller gave up (task cancelled): drop only its future.

        The turn itself is unaffected — the agent is still working and other
        attached callers (or a later re-dispatch) still receive the outcome.
        """
        clock = self._clocks.get(request_id)
        if clock is None:
            return
        with contextlib.suppress(ValueError):
            clock.waiters.remove(future)

    async def _request_agent_cancel(self, request_id: str) -> None:
        """Tell the agent to drop the runner for a turn Council gave up on.

        Writing the terminal row only ends the turn on Council's side. The
        worker on the VM keeps going: it holds the task stand, keeps editing
        files nobody is reading, and collides with whatever the next turn
        starts in the same directory — which is how one stand ended up with
        two agents editing it concurrently on 2026-08-05.

        Best-effort by nature: if the agent is unreachable the frame simply
        queues, and the registry re-issues it when the agent dials back in.
        """
        from ai_council_proto.ai_council.agent.v1 import (  # noqa: PLC0415
            CancelTurnRequest,
            CouncilMessage,
            RpcRequest,
        )

        try:
            await self._session.outbound.put(
                CouncilMessage(
                    rpc_request=RpcRequest(
                        request_id=f"cancel-{request_id}",
                        cancel_turn=CancelTurnRequest(
                            prompt_request_id=request_id,
                        ),
                    ),
                ),
            )
        except Exception:  # noqa: BLE001 — observability over suppression
            logger.warning(
                "failed to request agent cancel for turn %s",
                request_id,
                exc_info=True,
            )
        else:
            logger.info("requested agent cancel for turn %s", request_id)

    async def terminalize_all(self, *, code: str, message: str) -> None:
        """Terminalize every still-armed turn — the agent is gone.

        Used on connection teardown and session eviction: without it a turn
        that was mid-flight when the agent dropped keeps its partial history
        and no terminal row, which is the same forever-pending UI as the
        original bug.
        """
        for request_id in list(self._clocks):
            with contextlib.suppress(Exception):
                await self.terminalize(request_id, code=code, message=message)
        # Flush any stream that was open without an armed turn (a mentor turn,
        # or one already terminalized above).
        await self._persister.close_all()

    async def terminalize_all_agent_gone(self) -> None:
        """``terminalize_all`` for the one case the registry can trigger.

        Exists so the registry can end orphaned turns on session eviction
        without importing proto types or knowing the wording — it stays
        transport-neutral, which is what keeps it unit-testable without stubs.
        """
        await self.terminalize_all(
            code=AGENT_DISCONNECTED_CODE, message=_AGENT_GONE_MESSAGE,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _watch(self, request_id: str) -> None:
        """Enforce the silence budget on a clock nobody else can stop.

        Deliberately NOT tied to the dispatch RPC: whether the caller is still
        connected has no bearing on whether the agent is still working, and the
        turn must terminalize either way.

        Loop shape: re-read the clock every iteration, sleep only until the
        next wake or deadline, and re-check after every wake AND after every
        timeout — the post-timeout re-read is the lost-wakeup guard for
        activity that raced the waiter's cancellation.
        """
        loop = asyncio.get_running_loop()
        while True:
            clock = self._clocks.get(request_id)
            if clock is None:
                return  # ended elsewhere; the winner already did the work
            parked = clock.pending_human_answers > 0
            deadline = clock.deadline
            clock.wake.clear()
            if parked:
                if clock.pending_human_answers == 0:
                    continue  # resumed while we were clearing: re-evaluate
                await clock.wake.wait()
                continue
            remaining = deadline - loop.time()
            if remaining <= 0:
                await self.terminalize(
                    request_id,
                    code=TIMEOUT_CODE,
                    message=turn_idle_timeout_message(int(clock.idle_timeout)),
                )
                return
            if clock.deadline != deadline or clock.pending_human_answers > 0:
                # Activity raced the wake.clear() above and its set() was
                # erased — re-evaluate with the fresh state instead of
                # sleeping on a stale deadline.
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(clock.wake.wait(), timeout=remaining)
            # Re-read the clock before acting: emit/resume may have moved the
            # deadline or parked the turn during the wait.
            continue

    def _note_activity(self, request_id: str, branch: str | None) -> None:
        """Feed the turn's clock from the event funnel (see ``emit``)."""
        clock = self._clocks.get(request_id)
        if clock is None:
            return
        if branch in _SUSPEND_BRANCHES:
            clock.pending_human_answers += 1
        else:
            clock.deadline = asyncio.get_running_loop().time() + clock.idle_timeout
        clock.wake.set()

    def _record_tombstone(self, request_id: str, outcome: object) -> None:
        self._tombstones[request_id] = outcome
        while len(self._tombstones) > _TOMBSTONE_CAP:
            self._tombstones.popitem(last=False)

    async def _retire(self, request_id: str) -> None:
        """Close history first, THEN the replay buffer (contract I2)."""
        await self._persister.close(request_id)
        self._session.close_prompt_event_queue(request_id)

    @staticmethod
    def _resolve_waiters(
        waiters: list[asyncio.Future[object]], outcome: object,
    ) -> None:
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(outcome)

    def _cancel_watchdog(self, request_id: str) -> None:
        task = self._watchdogs.pop(request_id, None)
        if task is not None and not task.done():
            task.cancel()

    def cancel_all_watchdogs(self) -> None:
        """Drop every timer without writing terminals — teardown last resort."""
        for request_id in list(self._watchdogs):
            self._cancel_watchdog(request_id)

    @property
    def armed_turns(self) -> frozenset[str]:
        """Turns still expected to produce a terminal (tests + diagnostics)."""
        return frozenset(self._clocks)
