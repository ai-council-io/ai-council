"""Carrying a turn over is only right when someone is still running it.

The session now survives a reconnect, which fixed the false
``AGENT_DISCONNECTED``. But "survives" was applied to one case too many: when a
BRAND NEW agent process attaches after the previous one died, the turns the
session still holds belong to a process that no longer exists. Their workers
died with it. Nobody will ever send their terminal ``RpcResponse``.

What that looks like — reproduced deliberately on 2026-08-06, task ddc545bb:

    08:19:57  mentor note (the turn is under way)
    08:20:01  agent killed
    08:20:29  a FRESH agent process attaches, reconnect_count=0
    08:26:xx  Pending Activities: dispatch_to_agent, Attempt 1, Started,
              heartbeating — still waiting, six minutes on

The dispatch hangs until its 61-minute budget, the user sees nothing, and the
message they sent is neither running nor failed. This also explains the
otherwise-unexplained stuck dispatch of 2026-08-05 15:19→16:19, which ended only
when the gateway watchdog fired at exactly 3600 s.

Two signals together decide it, and neither alone is enough:

* ``attached_streams`` before this attach — was anyone still connected? If yes,
  the previous process is alive and working; touching its turns is the original
  bug (two agent daemons for one vm_id, 2026-08-05).
* ``AgentHello.reconnect_count`` — the agent's own monotonic counter, reset to 0
  when the process starts. Zero means a fresh process; above zero means the same
  process re-establishing its stream, whose worker kept running throughout.
"""
from __future__ import annotations

import pytest
from agent_gateway.prompt_persistence import PromptEventPersister
from agent_gateway.registry import InFlightRegistry
from agent_gateway.turn_supervisor import TurnSupervisor

from tests.unit.test_agent_gateway.test_turn_supervisor import (  # noqa: PLC2701
    _FakeStateClient,
    _kinds,
)


def _armed(session: object, state: _FakeStateClient) -> None:
    supervisor = session.ensure_turn_supervisor(  # type: ignore[attr-defined]
        lambda s: TurnSupervisor(s, PromptEventPersister(state)),
    )
    supervisor.attach_or_arm("turn-1", "task-1", idle_timeout=600)


@pytest.mark.asyncio
class TestAFreshProcessCannotInheritTurns:
    async def test_the_orphaned_turn_is_ended(self) -> None:
        """Its worker died with the process that owned it. Waiting for a
        terminal that can never arrive is how a turn hangs for an hour."""
        registry = InFlightRegistry(agent_grace_seconds=30)
        session = await registry.register("vm-1", reconnect_count=3)
        state = _FakeStateClient()
        _armed(session, state)

        await registry.deregister("vm-1", session)  # the process died
        await registry.register("vm-1", reconnect_count=0)  # a NEW one attaches

        assert _kinds(state) == ["error"]
        assert "agent_disconnected" in state.streams[0][0].payload_json

    async def test_the_dispatch_waiting_on_it_is_released(self) -> None:
        """The pending future is what the orchestrator's activity is blocked on;
        leaving it hanging is the six-minute silence itself."""
        registry = InFlightRegistry(agent_grace_seconds=30)
        session = await registry.register("vm-1", reconnect_count=3)
        _armed(session, _FakeStateClient())
        pending = session.register_pending("turn-1")

        await registry.deregister("vm-1", session)
        await registry.register("vm-1", reconnect_count=0)

        assert pending.cancelled() or pending.done()

    async def test_the_new_process_starts_clean(self) -> None:
        """It must not inherit scoping for turns it knows nothing about, or its
        own events would be filed under a dead turn."""
        registry = InFlightRegistry(agent_grace_seconds=30)
        session = await registry.register("vm-1", reconnect_count=3)
        _armed(session, _FakeStateClient())

        await registry.deregister("vm-1", session)
        fresh = await registry.register("vm-1", reconnect_count=0)

        assert fresh.get_prompt_task_id("turn-1") == ""


@pytest.mark.asyncio
class TestTheSameProcessStillCarriesItsWork:
    """The fix this replaces must not be undone: a stream dropping and the same
    process dialling back is exactly what the grace window is for."""

    async def test_a_resuming_process_keeps_its_turn(self) -> None:
        registry = InFlightRegistry(agent_grace_seconds=30)
        session = await registry.register("vm-1", reconnect_count=3)
        state = _FakeStateClient()
        _armed(session, state)

        await registry.deregister("vm-1", session)
        resumed = await registry.register("vm-1", reconnect_count=4)

        assert _kinds(state) == [], "a resuming process lost its live turn"
        assert resumed.get_prompt_task_id("turn-1") == "task-1"


@pytest.mark.asyncio
class TestAnAgentThatIsStillConnectedIsNeverTouched:
    """The original incident: two agent daemons on one vm_id. The second one is
    a fresh process (reconnect_count=0) — but the first is ALIVE and running the
    turn, so its work must survive."""

    async def test_a_second_live_daemon_does_not_end_the_first_s_turn(
        self,
    ) -> None:
        registry = InFlightRegistry(agent_grace_seconds=30)
        first = await registry.register("vm-1", reconnect_count=0)
        state = _FakeStateClient()
        _armed(first, state)

        # No deregister: the first stream is still attached.
        await registry.register("vm-1", reconnect_count=0)

        assert _kinds(state) == [], (
            "a second daemon killed a turn the first was still running"
        )

    async def test_the_turn_keeps_its_scoping(self) -> None:
        registry = InFlightRegistry(agent_grace_seconds=30)
        first = await registry.register("vm-1", reconnect_count=0)
        _armed(first, _FakeStateClient())

        second = await registry.register("vm-1", reconnect_count=0)

        assert second.get_prompt_task_id("turn-1") == "task-1"


@pytest.mark.asyncio
class TestAnAgentWithNothingInFlight:
    async def test_a_fresh_process_on_an_idle_session_is_silent(self) -> None:
        registry = InFlightRegistry(agent_grace_seconds=30)
        session = await registry.register("vm-1", reconnect_count=2)
        state = _FakeStateClient()
        session.ensure_turn_supervisor(
            lambda s: TurnSupervisor(s, PromptEventPersister(state)),
        )

        await registry.deregister("vm-1", session)
        await registry.register("vm-1", reconnect_count=0)

        assert _kinds(state) == []
