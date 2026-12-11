"""Tests for InFlightRegistry + StreamSession (T3.6.c).

The registry is the agent-gateway's in-memory router.  One session
per connected VM: owns the outbound queue (frames the servicer
must send to the agent), plus a ``pending`` map that resolves
DispatchToAgent futures when the agent responds with matching
``request_id``, plus per-request log queues for Exec's streamed
stdout/stderr.
"""
from __future__ import annotations

import asyncio

import pytest


class TestStreamSession:
    """Basic session primitives — queues + futures + log routing."""

    async def test_register_pending_creates_future(self) -> None:
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        future = session.register_pending("req-1")

        assert isinstance(future, asyncio.Future)
        assert not future.done()
        # The session tracks it.
        assert session.is_pending("req-1")

    async def test_register_same_request_id_twice_raises(self) -> None:
        """Council's DispatchToAgent must generate unique request_ids;
        duplicate registration is a programming error.
        """
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        session.register_pending("req-1")
        with pytest.raises(ValueError, match="already pending"):
            session.register_pending("req-1")

    async def test_resolve_pending_sets_future(self) -> None:
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        future = session.register_pending("req-1")

        sentinel = object()
        resolved = session.resolve_pending("req-1", sentinel)

        assert resolved is True
        assert future.done()
        assert future.result() is sentinel
        assert not session.is_pending("req-1")

    async def test_resolve_unknown_request_returns_false(self) -> None:
        """Agent may send an rpc_response for a request we've already
        cancelled / timed out.  The registry silently drops it — the
        Dispatch caller already moved on.
        """
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        assert session.resolve_pending("nonexistent", object()) is False

    async def test_cancel_all_pending_cancels_live_futures(self) -> None:
        """On session close, every pending future must be cancelled so
        Dispatch callers don't hang forever.
        """
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        f1 = session.register_pending("req-1")
        f2 = session.register_pending("req-2")

        session.cancel_all_pending()

        assert f1.cancelled()
        assert f2.cancelled()
        assert not session.is_pending("req-1")

    async def test_log_queue_round_trip(self) -> None:
        """Exec logs arrive as frames correlated by request_id; the
        session buffers them per-request so StreamExecLogs can drain.
        """
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        q = session.open_log_queue("exec-1")

        await session.push_log("exec-1", "line1")
        await session.push_log("exec-1", "line2")

        assert await q.get() == "line1"
        assert await q.get() == "line2"

    async def test_push_log_for_unknown_request_is_no_op(self) -> None:
        """An exec_log frame after the caller gave up should not crash."""
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        # No open_log_queue call — just push.  Must not raise.
        await session.push_log("unknown", "orphan")

    async def test_close_log_queue_signals_eof_to_blocked_reader(self) -> None:
        """A reader blocked on ``queue.get`` must wake up when the op
        terminates — otherwise StreamExecLogs would hang.
        """
        from agent_gateway.registry import LOG_QUEUE_EOF, StreamSession

        session = StreamSession(vm_id="vm-1")
        q = session.open_log_queue("req-1")

        async def read_one() -> object:
            return await q.get()

        reader = asyncio.create_task(read_one())
        await asyncio.sleep(0)
        session.close_log_queue("req-1")

        got = await asyncio.wait_for(reader, timeout=1.0)
        assert got is LOG_QUEUE_EOF

    async def test_open_log_queue_after_close_returns_primed_queue(self) -> None:
        """Late attach — op completed before anyone subscribed.
        Opening returns a fresh one-shot queue pre-seeded with EOF so
        the reader terminates cleanly instead of blocking forever.
        """
        from agent_gateway.registry import LOG_QUEUE_EOF, StreamSession

        session = StreamSession(vm_id="vm-1")
        session.close_log_queue("req-done")  # never opened

        q = session.open_log_queue("req-done")
        assert await asyncio.wait_for(q.get(), timeout=1.0) is LOG_QUEUE_EOF

    async def test_close_all_log_queues_signals_every_open_queue(self) -> None:
        """Session teardown must release readers on every open queue."""
        from agent_gateway.registry import LOG_QUEUE_EOF, StreamSession

        session = StreamSession(vm_id="vm-1")
        q1 = session.open_log_queue("req-1")
        q2 = session.open_log_queue("req-2")

        session.close_all_log_queues()

        assert await asyncio.wait_for(q1.get(), timeout=1.0) is LOG_QUEUE_EOF
        assert await asyncio.wait_for(q2.get(), timeout=1.0) is LOG_QUEUE_EOF

    # P6.5 / T6.10.c — workspace prompt-event queue mirror tests.
    async def test_prompt_event_queue_round_trip(self) -> None:
        """Workspace RunPrompt events arrive as PromptEvent frames;
        the session buffers per-request so StreamPromptEvents can drain.
        """
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        q = session.open_prompt_event_queue("turn-1")

        await session.push_prompt_event("turn-1", {"type": "text_delta"})
        await session.push_prompt_event("turn-1", {"type": "turn_complete"})

        assert await q.get() == {"type": "text_delta"}
        assert await q.get() == {"type": "turn_complete"}

    async def test_push_prompt_event_for_unknown_request_is_no_op(self) -> None:
        """A prompt_event frame after the caller gave up should not crash."""
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        await session.push_prompt_event("unknown", {"type": "text_delta"})

    async def test_close_prompt_event_queue_signals_eof_to_blocked_reader(
        self,
    ) -> None:
        """Stop-button + turn-complete must wake the StreamPromptEvents reader."""
        from agent_gateway.registry import (
            PROMPT_EVENT_QUEUE_EOF,
            StreamSession,
        )

        session = StreamSession(vm_id="vm-1")
        q = session.open_prompt_event_queue("turn-1")

        async def read_one() -> object:
            return await q.get()

        reader = asyncio.create_task(read_one())
        await asyncio.sleep(0)
        session.close_prompt_event_queue("turn-1")

        got = await asyncio.wait_for(reader, timeout=1.0)
        assert got is PROMPT_EVENT_QUEUE_EOF

    async def test_open_prompt_event_queue_after_close_returns_primed_queue(
        self,
    ) -> None:
        """Late-attach reader for an already-finished turn gets clean EOF."""
        from agent_gateway.registry import (
            PROMPT_EVENT_QUEUE_EOF,
            StreamSession,
        )

        session = StreamSession(vm_id="vm-1")
        session.close_prompt_event_queue("turn-done")  # never opened

        q = session.open_prompt_event_queue("turn-done")
        assert await asyncio.wait_for(q.get(), timeout=1.0) is PROMPT_EVENT_QUEUE_EOF

    async def test_close_all_prompt_event_queues_signals_every_open_queue(
        self,
    ) -> None:
        """Session teardown releases readers on every open prompt-event queue."""
        from agent_gateway.registry import (
            PROMPT_EVENT_QUEUE_EOF,
            StreamSession,
        )

        session = StreamSession(vm_id="vm-1")
        q1 = session.open_prompt_event_queue("turn-1")
        q2 = session.open_prompt_event_queue("turn-2")

        session.close_all_prompt_event_queues()

        assert await asyncio.wait_for(q1.get(), timeout=1.0) is PROMPT_EVENT_QUEUE_EOF
        assert await asyncio.wait_for(q2.get(), timeout=1.0) is PROMPT_EVENT_QUEUE_EOF

    async def test_two_prompt_subscribers_each_get_full_stream(self) -> None:
        """THE two-tabs fix: two readers on the same turn must EACH get every
        event (fan-out) — not have the stream split between them (the old single
        destructive queue gave each event to only one reader)."""
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        q1 = session.open_prompt_event_queue("turn-1")
        q2 = session.open_prompt_event_queue("turn-1")
        for i in range(3):
            await session.push_prompt_event("turn-1", {"type": "text_delta", "i": i})
        for q in (q1, q2):
            for i in range(3):
                got = await asyncio.wait_for(q.get(), timeout=1.0)
                assert got == {"type": "text_delta", "i": i}

    async def test_prompt_subscriber_seeded_from_replay_buffer(self) -> None:
        """A reader attaching MID-turn (subscribe-vs-emit race, or a 2nd tab
        opening late) is seeded with the events it missed, then gets live ones."""
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        session.activate_prompt_event_buffer("turn-1")
        await session.push_prompt_event("turn-1", {"i": 0})
        await session.push_prompt_event("turn-1", {"i": 1})
        q = session.open_prompt_event_queue("turn-1")  # attaches AFTER 0,1
        await session.push_prompt_event("turn-1", {"i": 2})
        for i in range(3):
            assert await asyncio.wait_for(q.get(), timeout=1.0) == {"i": i}

    async def test_release_prompt_event_queue_stops_fanout(self) -> None:
        """A disconnected reader's queue is deregistered and no longer fed."""
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        q1 = session.open_prompt_event_queue("turn-1")
        q2 = session.open_prompt_event_queue("turn-1")
        session.release_prompt_event_queue("turn-1", q1)
        await session.push_prompt_event("turn-1", {"x": 1})
        assert await asyncio.wait_for(q2.get(), timeout=1.0) == {"x": 1}
        assert q1.empty()

    async def test_two_log_subscribers_each_get_full_stream(self) -> None:
        """Exec-log path fan-out — two tabs watching dev-server logs both get
        every line (same single-consumer bug, same fix)."""
        from agent_gateway.registry import StreamSession

        session = StreamSession(vm_id="vm-1")
        q1 = session.open_log_queue("op-1")
        q2 = session.open_log_queue("op-1")
        await session.push_log("op-1", "line1")
        await session.push_log("op-1", "line2")
        for q in (q1, q2):
            assert await asyncio.wait_for(q.get(), timeout=1.0) == "line1"
            assert await asyncio.wait_for(q.get(), timeout=1.0) == "line2"

    async def test_log_and_prompt_event_queues_independent(self) -> None:
        """Closing one stream does not leak EOF into the other."""
        from agent_gateway.registry import (
            LOG_QUEUE_EOF,
            PROMPT_EVENT_QUEUE_EOF,
            StreamSession,
        )

        session = StreamSession(vm_id="vm-1")
        log_q = session.open_log_queue("op-1")
        prompt_q = session.open_prompt_event_queue("op-1")

        session.close_log_queue("op-1")

        assert await asyncio.wait_for(log_q.get(), timeout=1.0) is LOG_QUEUE_EOF
        # Prompt queue is still alive — push a frame and read it.
        await session.push_prompt_event("op-1", {"type": "text_delta"})
        got = await asyncio.wait_for(prompt_q.get(), timeout=1.0)
        assert got == {"type": "text_delta"}
        # Sanity: closing the prompt queue separately works.
        session.close_prompt_event_queue("op-1")
        assert (
            await asyncio.wait_for(prompt_q.get(), timeout=1.0)
            is PROMPT_EVENT_QUEUE_EOF
        )


class TestInFlightRegistry:
    async def test_register_then_get(self) -> None:
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry()
        session = await registry.register("vm-1")

        assert await registry.get("vm-1") is session

    async def test_get_absent_vm_returns_none(self) -> None:
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry()
        assert await registry.get("vm-absent") is None

    async def test_deregister_drops_session(self) -> None:
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=0)
        session = await registry.register("vm-1")
        await registry.deregister("vm-1", session)

        assert await registry.get("vm-1") is None

    async def test_deregister_only_drops_the_exact_session(self) -> None:
        """The old stream's cleanup must not take the VM's session down with
        it once a replacement stream has attached."""
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=0)
        old = await registry.register("vm-1")
        new = await registry.register("vm-1")

        # Old session's finally path runs after new is registered.
        await registry.deregister("vm-1", old)
        # The session survives.
        assert await registry.get("vm-1") is new

    async def test_a_reconnect_keeps_the_session_and_its_readers(self) -> None:
        """A duplicate dial is the agent ARRIVING, not leaving.

        The session, its pending dispatches and its live readers all belong to
        the agent and must survive the churn of its control stream — replacing
        them cut a working turn's stream mid-flight (2026-08-05). Only the
        outbound queue is stream-bound and gets rotated.
        """
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=0)
        old = await registry.register("vm-1")
        old_future = old.register_pending("req-1")
        old_log_q = old.open_log_queue("exec-1")
        old_prompt_q = old.open_prompt_event_queue("turn-1")
        first_outbound = old.outbound

        new = await registry.register("vm-1")

        assert new is old
        # The dispatch caller keeps waiting: the reconnected agent can still
        # answer it, and a spurious CancelledError would surface as a failure
        # of a turn that never failed.
        assert not old_future.cancelled()
        # Readers stay attached — no EOF, no dropped frame.
        assert old_log_q.empty()
        assert old_prompt_q.empty()
        # ...but the outgoing stream's writer is left draining a queue nobody
        # feeds, so it cannot steal the new stream's frames.
        assert new.outbound is not first_outbound

    async def test_concurrent_registers_serialise(self) -> None:
        """Two tasks dialling the same vm_id simultaneously must not race —
        the registry serialises through an asyncio.Lock, both attach to the one
        session, and its stream count reflects both.
        """
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=0)

        s1, s2 = await asyncio.gather(
            registry.register("vm-1"),
            registry.register("vm-1"),
        )
        assert s1 is s2
        assert s1.attached_streams == 2
        assert await registry.get("vm-1") is s1

    async def test_the_session_outlives_a_single_stream_dropping(self) -> None:
        """The grace window: an agent that redials within it finds its work
        exactly where it left it.

        Without this, a proxy idle-timeout or a dropped TCP connection — events
        that say nothing about whether the agent is working — end every turn it
        had in flight.
        """
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=30)
        session = await registry.register("vm-1")

        await registry.deregister("vm-1", session)

        assert await registry.get("vm-1") is session
        assert session.attached_streams == 0
        assert await registry.register("vm-1") is session

    async def test_the_grace_window_does_expire(self) -> None:
        """It is a grace period, not an amnesty: a turn whose agent never comes
        back still has to end, or the UI waits on it forever."""
        from agent_gateway.registry import InFlightRegistry

        registry = InFlightRegistry(agent_grace_seconds=0.01)
        session = await registry.register("vm-1")
        prompt_q = session.open_prompt_event_queue("turn-1")

        await registry.deregister("vm-1", session)
        await asyncio.sleep(0.05)

        assert await registry.get("vm-1") is None
        assert not prompt_q.empty()
