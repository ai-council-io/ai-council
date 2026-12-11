"""An agent reconnecting is not an agent that went away.

A workspace turn belongs to the AGENT, not to the control stream that happened
to carry its dispatch. The gateway already learned half of this once: the budget
clock was moved out of the dispatch RPC because "a caller hanging up must not
decide whether the turn is over (the bug that lost 28 minutes of an agent's
work)". The other half was still missing — a *stream* hanging up decided it.

Observed live on 2026-08-05, task ddc545bb:

    11:31:47.1798  agent connected: vm_id=6009e311…
    11:31:47.1799  terminalizing turn 7563e6c8…: The agent disconnected
                   before finishing this turn. (agent_disconnected)

0.1 ms apart. The agent had opened a second control stream; the registry evicted
the first and wrote a terminal error for a turn whose worker was **still
running**. Three consequences followed, in order:

1. The user saw AGENT_DISCONNECTED on a turn that was alive and working.
2. Every event the worker produced afterwards was discarded —
   ``prompt-event persist skipped: no task_id for request_id=…``, hundreds of
   lines — because ``terminalize`` had dropped the request_id → task_id
   mapping. That is the 28-minute-loss bug, back through a different door.
3. Nothing stopped the worker. The next message started a SECOND worker in the
   SAME stand directory, and two agents edited the same files concurrently.

So eviction must hand the in-flight turns to the incoming session instead of
killing them. Terminalizing stays correct for the case it was written for: the
agent is really gone and nothing took its place.
"""
from __future__ import annotations

import asyncio

import pytest
from agent_gateway.prompt_persistence import PromptEventPersister
from agent_gateway.registry import InFlightRegistry
from agent_gateway.turn_supervisor import TurnSupervisor

from tests.unit.test_agent_gateway.test_turn_supervisor import (  # noqa: PLC2701
    _FakeStateClient,
    _kinds,
)


def _supervised(session: object, state: _FakeStateClient) -> TurnSupervisor:
    return session.ensure_turn_supervisor(  # type: ignore[attr-defined,no-any-return]
        lambda s: TurnSupervisor(s, PromptEventPersister(state)),
    )


@pytest.mark.asyncio
class TestAReconnectDoesNotEndTheTurn:
    async def test_no_terminal_error_is_written(self) -> None:
        """The user-visible half: the turn must not be reported as failed while
        its worker is still producing output."""
        registry = InFlightRegistry(agent_grace_seconds=0)
        old = await registry.register("vm-1")
        state = _FakeStateClient()
        _supervised(old, state).attach_or_arm("turn-1", "task-1", idle_timeout=60)

        await registry.register("vm-1")  # the SAME agent dials again

        assert _kinds(state) == [], (
            "a reconnect wrote a terminal row for a live turn"
        )

    async def test_the_new_session_can_still_place_the_turn_s_events(
        self,
    ) -> None:
        """The data half, and the one that silently lost 28 minutes: the
        request_id → task_id mapping must survive, or every event the worker
        sends next is dropped with ``no task_id``."""
        registry = InFlightRegistry(agent_grace_seconds=0)
        old = await registry.register("vm-1")
        _supervised(old, _FakeStateClient()).attach_or_arm("turn-1", "task-1", 60)

        new = await registry.register("vm-1")

        assert new.get_prompt_task_id("turn-1") == "task-1"

    async def test_the_budget_clock_keeps_running(self) -> None:
        """The turn still has to end if the agent goes quiet — carrying it over
        must not hand it an unbounded life."""
        registry = InFlightRegistry(agent_grace_seconds=0)
        old = await registry.register("vm-1")
        _supervised(old, _FakeStateClient()).attach_or_arm("turn-1", "task-1", 60)

        new = await registry.register("vm-1")
        state = _FakeStateClient()
        _supervised(new, state)

        assert new.turn_supervisor is not None
        assert "turn-1" in new.turn_supervisor.armed_turns, (
            "the carried-over turn lost its watchdog"
        )


@pytest.mark.asyncio
class TestTheAgentReallyGoneStillTerminalizes:
    """The case eviction was written for must keep working, or a turn whose
    agent died waits forever — the original defect."""

    async def test_a_session_torn_down_with_no_successor_writes_the_terminal(
        self,
    ) -> None:
        registry = InFlightRegistry(agent_grace_seconds=0)
        session = await registry.register("vm-1")
        state = _FakeStateClient()
        supervisor = _supervised(session, state)
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)

        await registry.deregister("vm-1", session)

        assert _kinds(state) == ["error"]
        assert "agent_disconnected" in state.streams[0][0].payload_json

    async def test_an_evicted_session_s_teardown_is_silent(self) -> None:
        """The old stream's ``finally`` runs AFTER the new one registered. It
        must not write a terminal for a turn the successor now owns — that is
        the exact ordering that produced the live incident."""
        registry = InFlightRegistry(agent_grace_seconds=0)
        old = await registry.register("vm-1")
        state = _FakeStateClient()
        _supervised(old, state).attach_or_arm("turn-1", "task-1", idle_timeout=60)

        await registry.register("vm-1")
        await registry.deregister("vm-1", old)

        assert _kinds(state) == []


@pytest.mark.asyncio
class TestNothingIsLeftRunningWithNowhereToGo:
    async def test_terminalizing_a_turn_asks_the_agent_to_stop_it(self) -> None:
        """A turn Council has given up on must not keep a worker alive on the
        VM. Left running, it writes files nobody is reading and collides with
        whatever the next message starts — which is how two agents ended up
        editing one stand."""
        registry = InFlightRegistry(agent_grace_seconds=0)
        session = await registry.register("vm-1")
        supervisor = _supervised(session, _FakeStateClient())
        supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=60)

        await registry.deregister("vm-1", session)

        sent = []
        while not session.outbound.empty():
            sent.append(session.outbound.get_nowait())
        assert any(
            getattr(f, "cancel_turn", None) is not None
            or "cancel" in str(f).lower()
            for f in sent
        ), "no cancellation was sent to the agent for the abandoned turn"


@pytest.mark.asyncio
class TestConcurrencyOfTheHandover:
    async def test_two_dials_racing_leave_exactly_one_owner(self) -> None:
        registry = InFlightRegistry(agent_grace_seconds=0)
        first = await registry.register("vm-1")
        _supervised(first, _FakeStateClient()).attach_or_arm("turn-1", "task-1", 60)

        second, third = await asyncio.gather(
            registry.register("vm-1"), registry.register("vm-1"),
        )
        current = await registry.get("vm-1")

        assert current in (second, third)
        assert current.get_prompt_task_id("turn-1") == "task-1", (
            "the turn was lost in a race between two reconnects"
        )
