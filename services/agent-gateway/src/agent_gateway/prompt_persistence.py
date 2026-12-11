"""Server-side chat-history persistence for workspace RunPrompt turns.

The agent-gateway is the one component that sees EVERY ``PromptEvent`` of
EVERY turn (worker, mentor, steer) the instant the agent emits it — before any
UI is involved. Historically persistence lived in the api-gateway's WebSocket
handler and therefore died the moment the browser tab closed / refreshed /
idled, so a turn's tool calls, reads and edits were never saved (only the
workflow-written final texts survived). With mentor-on turning a turn into a
multi-minute cycle, that became a guaranteed loss.

This module moves persistence here: for each turn we open one
``state-service.RecordPromptEvents`` client-stream and feed it every event as
it arrives, closing it when the turn's terminal ``rpc_response`` lands. It is
driven inline as a side-effect of the servicer's prompt-event routing — it does
NOT consume the per-request display queue, so the existing live
``StreamPromptEvents`` path is untouched and no fan-out rewrite is needed.

``user_id`` is intentionally left empty: the agent-gateway only knows
``task_id`` (from the dispatched ``RunPromptRequest``), and state-service
derives the owning ``user_id`` from the task row.

What it does not do — said first, because each of these reads as a guarantee:

* **It does not make history durable before the turn's close returns.** The close
  waits ``_CLOSE_TIMEOUT_SECONDS`` for the write, because it runs on the agent's
  inbound frame loop. A write that needs longer is handed to the background and
  logged, and until it lands a reader sees the turn without its tail — and the
  replay buffer the supervisor retires right after (contract I2) is already gone.
  The delta poll (``change_seq``) is what converges such a reader. Measured on the
  local stand, 2026-09-23: 607 rows took 3.7-4.2 s to write, so a burst turn can
  come close to that wait on a healthy host.
* **Its tail may interleave with the next turn's rows.** A handed-over write keeps
  inserting while the next turn's stream starts; ``seq`` is allocated at insert.
* **It drops events when the queue is full** (``_QUEUE_MAXSIZE``), terminals
  excepted, with a warning per event. Memory is bounded; completeness is not.
* **It holds everything in memory.** A process exit loses whatever is queued or
  still being written, and nothing records that it did.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any, Protocol

from ai_council_proto.ai_council.state.v1 import (
    PromptChatEventEnvelope,
    RecordPromptEventsResponse,
)
from ai_council_shared.prompt_events import current_oneof, prompt_event_payload

logger = logging.getLogger(__name__)

# Bounded so a wedged / slow state-service can never balloon agent-gateway
# memory: if the writer falls this far behind we drop events with a warning
# rather than back-pressure the agent's live stream.
_QUEUE_MAXSIZE = 512
# Terminal event kinds whose persistence is load-bearing: dropping one leaves
# the conversation with no terminal row, so on reload the turn reads as
# perpetually "running" (contract I3 — completion must be derivable from
# history). These are NEVER dropped on QueueFull; an older queued event is
# evicted to make room instead.
_TERMINAL_PERSIST_KINDS = frozenset({"turn_complete", "error"})
# How long a turn's close waits INLINE for its history to finish writing. The
# close runs on the agent's inbound frame loop, so every second here is a second
# in which no other frame of this agent is read. A write that needs longer is NOT
# cancelled — until 2026-09-23 it was, silently, which lost the turn's tail and its
# terminal row first (the terminal is queued last). It is handed to the background.
_CLOSE_TIMEOUT_SECONDS = 5.0
# How long a handed-over write may keep going before it is given up. Bounded because
# RecordPromptEvents carries no deadline of its own (a client stream): a
# state-service that stopped reading would otherwise pin the turn's queue — up to
# _QUEUE_MAXSIZE envelopes — for the life of the process. Giving up is an ERROR
# naming how many events never reached history.
_DRAIN_GIVE_UP_SECONDS = 300.0


class _RecordPromptEventsClient(Protocol):
    """Narrow shape of ``StateServiceStub`` used by the persister."""

    async def record_prompt_events(
        self, request_iterator: Any, /,  # noqa: ANN401 — async iterator of envelopes
    ) -> RecordPromptEventsResponse: ...


class _TurnStream:
    """One open ``RecordPromptEvents`` client-stream for a single turn."""

    def __init__(self, client: _RecordPromptEventsClient, task_id: str) -> None:
        self._task_id = task_id
        self._queue: asyncio.Queue[PromptChatEventEnvelope | None] = asyncio.Queue(
            maxsize=_QUEUE_MAXSIZE,
        )
        self._closing = False
        # Whether the end-of-stream marker sits in the queue: it is not an event,
        # and a count of what was lost must not include it.
        self._marker_queued = False
        self._task = asyncio.create_task(self._run(client))

    @property
    def task_id(self) -> str:
        return self._task_id

    @property
    def backlog(self) -> int:
        """Events queued and not yet handed to the RPC."""
        return self._queue.qsize() - int(self._marker_queued)

    async def _iter(self) -> Any:  # noqa: ANN401 — async generator of envelopes
        while True:
            # A close that found the queue FULL could not queue its end-of-stream
            # marker. The flag ends the stream once everything queued before the
            # close has been sent — without it the write drained, then waited for a
            # marker that never came.
            if self._closing and self._queue.empty():
                return
            env = await self._queue.get()
            if env is None:
                self._marker_queued = False
                return
            yield env

    async def _run(self, client: _RecordPromptEventsClient) -> None:
        try:
            await client.record_prompt_events(self._iter())
        except Exception:
            logger.warning(
                "RecordPromptEvents stream failed (task=%s)",
                self._task_id,
                exc_info=True,
            )

    def offer(self, envelope: PromptChatEventEnvelope) -> None:
        try:
            self._queue.put_nowait(envelope)
            return
        except asyncio.QueueFull:
            pass
        if envelope.event_kind in _TERMINAL_PERSIST_KINDS:
            # NEVER drop a terminal row — evict older queued events to make room
            # so the turn's completion always reaches history. (offer() is called
            # serially per session, so one eviction frees a slot.)
            while True:
                with contextlib.suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()
                try:
                    self._queue.put_nowait(envelope)
                    break
                except asyncio.QueueFull:
                    continue
            logger.warning(
                "chat persist queue full (task=%s) — evicted older event(s) to "
                "preserve terminal %s", self._task_id, envelope.event_kind,
            )
            return
        logger.warning(
            "chat persist queue full (task=%s) — dropping %s",
            self._task_id, envelope.event_kind,
        )

    async def aclose(self, timeout: float) -> bool:
        """End the stream and wait up to ``timeout`` for the write to finish.

        Returns whether it finished. It NEVER cancels the write: a timeout here means
        the caller could not wait, not that the rows stopped mattering. Ending the
        stream is what makes state-service flush the trailing text buffer.
        """
        if not self._closing:
            self._closing = True
            # When the queue is full the marker does not fit; ``_iter`` ends on the
            # flag instead, after draining.
            with contextlib.suppress(asyncio.QueueFull):
                self._queue.put_nowait(None)
                self._marker_queued = True
        done, _ = await asyncio.wait({self._task}, timeout=timeout)
        return bool(done)

    def abandon(self) -> int:
        """Cancel the write. Returns how many queued events it takes with it."""
        lost = self.backlog
        self._task.cancel()
        return lost


class PromptEventPersister:
    """Owns one ``RecordPromptEvents`` stream per in-flight turn (request_id).

    Lifecycle, driven by the agent reverse-stream servicer:

    * ``record(task_id, request_id, event)`` — lazily opens the turn's stream
      on its first event, then forwards each event's envelope.
    * ``close(request_id)`` — called on the turn's terminal ``rpc_response``;
      flushes + closes the stream.

    Concurrency: the servicer processes one inbound frame at a time per
    session, so calls for a given request_id are serialised. Different turns
    (request_ids) get independent streams.
    """

    def __init__(self, client: _RecordPromptEventsClient) -> None:
        self._client = client
        self._streams: dict[str, _TurnStream] = {}
        # Writes a close could not wait for. Held here because asyncio keeps only a
        # weak reference to a task: an unreferenced one may be collected mid-write.
        self._handed_over: set[asyncio.Task[None]] = set()

    def record(self, task_id: str, request_id: str, event: object) -> None:
        if not request_id:
            return
        branch = current_oneof(event, "payload")
        if branch is None:
            return
        stream = self._streams.get(request_id)
        if stream is None:
            if not task_id:
                # No task scope for this request_id (mapping missing or a
                # non-workspace op) — can't persist; state-service locks the
                # (task, user) scope on the first envelope.
                logger.warning(
                    "prompt-event persist skipped: no task_id for request_id=%s",
                    request_id,
                )
                return
            stream = _TurnStream(self._client, task_id)
            self._streams[request_id] = stream
        else:
            task_id = stream._task_id  # first envelope wins  # noqa: SLF001
        payload = prompt_event_payload(event, branch)
        stream.offer(
            PromptChatEventEnvelope(
                task_id=task_id,
                user_id="",  # derived from task_id by state-service
                prompt_request_id=request_id,
                event_kind=branch,
                payload_json=json.dumps(payload),
            ),
        )

    async def close(self, request_id: str) -> None:
        """End the turn's history stream; wait for it up to ``_CLOSE_TIMEOUT_SECONDS``.

        A write that takes longer keeps going in the background — see the module
        docstring for what a reader sees meanwhile.
        """
        stream = self._streams.pop(request_id, None)
        if stream is None:
            return
        if await stream.aclose(_CLOSE_TIMEOUT_SECONDS):
            return
        logger.warning(
            "chat history of turn %s (task=%s) is still being written after %.0f s "
            "with %d event(s) queued — the write continues in the background",
            request_id, stream.task_id, _CLOSE_TIMEOUT_SECONDS, stream.backlog,
        )
        finisher = asyncio.create_task(self._finish_handed_over(request_id, stream))
        self._handed_over.add(finisher)
        finisher.add_done_callback(self._handed_over.discard)

    async def _finish_handed_over(self, request_id: str, stream: _TurnStream) -> None:
        remaining = max(_DRAIN_GIVE_UP_SECONDS - _CLOSE_TIMEOUT_SECONDS, 0.0)
        if await stream.aclose(remaining):
            logger.info(
                "chat history of turn %s (task=%s) finished writing in the background",
                request_id, stream.task_id,
            )
            return
        lost = stream.abandon()
        logger.error(
            "gave up writing the chat history of turn %s (task=%s) after %.0f s: "
            "%d event(s) never reached history — state-service stopped reading "
            "the RecordPromptEvents stream",
            request_id, stream.task_id, _DRAIN_GIVE_UP_SECONDS, lost,
        )

    async def close_all(self) -> None:
        """Flush every open turn — used on session teardown."""
        for request_id in list(self._streams):
            await self.close(request_id)
