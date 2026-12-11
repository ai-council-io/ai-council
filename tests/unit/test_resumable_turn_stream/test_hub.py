"""Contract tests for the shared ``ReplayHub`` (resumable-turn-stream core).

These exercise the invariants BOTH transports (agent-gateway, claude-bridge)
rely on, so a regression here surfaces once for both surfaces:

* I-buffer — a subscriber attaching mid-turn is seeded with what it missed.
* multi-subscriber fan-out — N readers each get the FULL stream.
* I4 attach-anytime — subscribing to a completed/absent key returns clean EOF.
* bounded buffer — a long turn trims oldest-first, never grows unbounded.
"""
from __future__ import annotations

import asyncio

import pytest
from resumable_turn_stream import EOF, ReplayHub


async def _drain(queue: asyncio.Queue) -> list:
    """Drain a subscriber queue up to (and excluding) the EOF sentinel."""
    out: list = []
    while True:
        item = await asyncio.wait_for(queue.get(), timeout=1.0)
        if item is EOF:
            return out
        out.append(item)


@pytest.mark.asyncio
async def test_subscribe_is_seeded_with_replay_buffer() -> None:
    hub = ReplayHub()
    hub.activate("k")
    await hub.publish("k", "e1")
    await hub.publish("k", "e2")
    # Subscribe AFTER events were emitted — must be seeded with the buffer.
    q = hub.subscribe("k")
    await hub.publish("k", "e3")
    hub.close("k")
    assert await _drain(q) == ["e1", "e2", "e3"]


@pytest.mark.asyncio
async def test_multi_subscriber_fan_out_full_stream_each() -> None:
    hub = ReplayHub()
    hub.activate("k")
    a = hub.subscribe("k")
    b = hub.subscribe("k")
    await hub.publish("k", "x")
    await hub.publish("k", "y")
    hub.close("k")
    assert await _drain(a) == ["x", "y"]
    assert await _drain(b) == ["x", "y"]  # not split across readers


@pytest.mark.asyncio
async def test_subscribe_to_completed_key_returns_one_shot_eof() -> None:
    hub = ReplayHub()
    hub.activate("k")
    await hub.publish("k", "e1")
    hub.close("k")
    q = hub.subscribe("k")  # late reader, turn already done
    assert await _drain(q) == []  # immediate EOF, never blocks


@pytest.mark.asyncio
async def test_close_signals_eof_to_live_subscribers() -> None:
    hub = ReplayHub()
    hub.activate("k")
    q = hub.subscribe("k")
    await hub.publish("k", "e")
    hub.close("k")
    # _drain returns when it sees EOF — proves close pushed the sentinel.
    assert await _drain(q) == ["e"]
    assert hub.is_completed("k") is True
    assert hub.is_active("k") is False


@pytest.mark.asyncio
async def test_buffer_trims_oldest_first_at_cap() -> None:
    hub = ReplayHub(buffer_cap=3)
    hub.activate("k")
    for i in range(5):
        await hub.publish("k", i)
    q = hub.subscribe("k")  # late subscriber gets only the last `cap`
    hub.close("k")
    assert await _drain(q) == [2, 3, 4]


@pytest.mark.asyncio
async def test_release_removes_subscriber() -> None:
    hub = ReplayHub()
    hub.activate("k")
    q = hub.subscribe("k")
    hub.release("k", q)
    await hub.publish("k", "after-release")
    # The released queue never received the post-release event.
    assert q.empty()


@pytest.mark.asyncio
async def test_independent_keys_do_not_cross_talk() -> None:
    hub = ReplayHub()
    hub.activate("a")
    hub.activate("b")
    qa = hub.subscribe("a")
    qb = hub.subscribe("b")
    await hub.publish("a", "for-a")
    hub.close("a")
    hub.close("b")
    assert await _drain(qa) == ["for-a"]
    assert await _drain(qb) == []


@pytest.mark.asyncio
async def test_activate_is_noop_after_completion() -> None:
    hub = ReplayHub()
    hub.activate("k")
    hub.close("k")
    hub.activate("k")  # must NOT resurrect a completed key
    assert hub.is_active("k") is False
    assert hub.subscribe("k").get_nowait() is EOF
