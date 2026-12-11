"""Replay buffer + multi-subscriber fan-out + completion marker, keyed per turn.

A ``ReplayHub`` manages many independent streams keyed by an opaque string (a
``request_id`` for the workspace transport, a ``conversation_id`` for the chat
transport). For each key it enforces the "resumable turn stream" contract:

* **Durability-by-replay (I-buffer).** Every published event is appended to a
  bounded per-key buffer, so a subscriber attaching mid-turn (reconnect, a
  second tab, the subscribe-vs-emit race) is SEEDED with what it missed, then
  receives the live fan-out.
* **No-gap recoverability (I2).** The buffer is retired only by ``close(key)``;
  callers MUST persist the turn's terminal state to durable history BEFORE
  calling ``close`` so there is never a window where the tail is in neither the
  buffer nor history.
* **Attach-anytime (I4).** ``subscribe`` on a completed (or never-activated)
  key returns a one-shot queue pre-seeded with :data:`EOF`, so a late reader
  gets a clean end-of-stream instead of blocking forever.

Concurrency: callers drive a hub from a single task per session (the servicer's
inbound loop / the bridge's turn), so the methods are not internally locked;
``publish`` is the only coroutine (it awaits per-subscriber ``Queue.put``).
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any, Final

# End-of-stream sentinel pushed onto a subscriber queue when its key closes.
# A distinct singleton (not ``None``) so a valid event payload can never be
# mistaken for EOF. Readers compare by identity (``item is EOF``).
EOF: Final[object] = object()

# Default per-key replay buffer cap. Bounded so a very long turn with a slow /
# absent consumer can't grow without bound; trimmed oldest-first (the trimmed
# prefix is still recoverable from persisted history on hydrate).
_DEFAULT_BUFFER_CAP: Final[int] = 5000


class ReplayHub:
    """Per-key replayable broadcast streams (replay buffer + subscriber fan-out)."""

    def __init__(self, *, buffer_cap: int = _DEFAULT_BUFFER_CAP) -> None:
        self._buffer_cap = buffer_cap
        # key → list of subscriber queues (a list, not one queue, so N readers
        # each get the FULL stream — a shared queue is single-consumer).
        self._subscribers: dict[str, list[asyncio.Queue[Any]]] = {}
        # key → bounded replay buffer of events emitted so far.
        self._buffers: dict[str, list[Any]] = {}
        # keys whose stream has closed — a late subscriber gets a one-shot EOF.
        self._completed: set[str] = set()

    def activate(self, key: str) -> None:
        """Start buffering ``key`` BEFORE its first event (so the immediate
        first tokens / tool calls are captured for whoever attaches next).
        Idempotent; a no-op once the key has completed."""
        if key and key not in self._completed:
            self._buffers.setdefault(key, [])

    def subscribe(self, key: str) -> asyncio.Queue[Any]:
        """Register a new subscriber queue and return it.

        Seeded with the key's replay buffer so a reader attaching mid-turn gets
        the events emitted before it subscribed. Returns a one-shot EOF-seeded
        queue (NOT registered) when the key already completed, so a late reader
        sees clean EOF rather than blocking forever.
        """
        if key in self._completed:
            late: asyncio.Queue[Any] = asyncio.Queue()
            late.put_nowait(EOF)
            return late
        queue: asyncio.Queue[Any] = asyncio.Queue()
        for buffered in self._buffers.get(key, ()):
            queue.put_nowait(buffered)
        self._subscribers.setdefault(key, []).append(queue)
        return queue

    def release(self, key: str, queue: asyncio.Queue[Any]) -> None:
        """Deregister one subscriber queue (its reader disconnected). Idempotent."""
        subs = self._subscribers.get(key)
        if subs is None:
            return
        with contextlib.suppress(ValueError):
            subs.remove(queue)
        if not subs:
            self._subscribers.pop(key, None)

    async def publish(self, key: str, event: object) -> None:
        """Append ``event`` to the key's replay buffer + fan it out to every
        subscriber. Outside the activate→close window the event is dropped
        (orphan). Iterates a snapshot so a concurrent ``release`` is safe."""
        buf = self._buffers.get(key)
        if buf is not None:
            buf.append(event)
            if len(buf) > self._buffer_cap:
                del buf[: len(buf) - self._buffer_cap]
        for queue in list(self._subscribers.get(key, ())):
            await queue.put(event)

    def close(self, key: str) -> None:
        """Signal EOF to every subscriber of ``key`` + retire its buffer.

        Marks the key completed so later subscribers get a one-shot EOF. Call
        this ONLY after the turn's terminal state is durable in history (I2).
        """
        subs = self._subscribers.pop(key, None)
        if subs is not None:
            for queue in subs:
                queue.put_nowait(EOF)
        self._completed.add(key)
        self._buffers.pop(key, None)

    def close_all(self) -> None:
        """Close every open key — used on session/process teardown."""
        for key in list(self._subscribers.keys()):
            self.close(key)

    def is_completed(self, key: str) -> bool:
        return key in self._completed

    def is_active(self, key: str) -> bool:
        """True when ``key`` has a live (activated, not closed) buffer — i.e. a
        turn is in flight and a ``subscribe`` would replay + continue it."""
        return key in self._buffers
