"""Unit tests for agent-gateway VM watchdog loop (T3.6.e, ADR-025)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ExpireStaleDeveloperVMsResponse,
)


class TestRunWatchdog:
    async def test_stop_event_exits_cleanly_without_sweeping(self) -> None:
        """stop_event during the initial sleep short-circuits — the
        loop sleeps first then sweeps, so a fast stop means zero
        sweeps recorded.  This documents the lifecycle.
        """
        from agent_gateway.watchdog import run_watchdog

        state = AsyncMock()
        state.expire_stale_developer_v_ms = AsyncMock(
            return_value=ExpireStaleDeveloperVMsResponse(expired_count=0),
        )
        stop_event = asyncio.Event()
        stop_event.set()  # fire before we run

        await asyncio.wait_for(
            run_watchdog(
                state,
                interval_seconds=0.01,
                max_silence_seconds=60,
                stop_event=stop_event,
            ),
            timeout=1.0,
        )
        # Zero sweeps because stop_event fired during the first
        # "sleep-or-stop" wait.
        state.expire_stale_developer_v_ms.assert_not_awaited()

    async def test_sweep_fires_after_interval(self) -> None:
        """After the interval lapses, the watchdog calls the RPC once
        per tick.  We stop after first sweep to keep the test tight.
        """
        from agent_gateway.watchdog import run_watchdog

        state = AsyncMock()
        sweep_call = asyncio.Event()

        async def _on_expire(_req):  # noqa: ANN001, ANN202
            sweep_call.set()
            return ExpireStaleDeveloperVMsResponse(expired_count=1)

        state.expire_stale_developer_v_ms = AsyncMock(side_effect=_on_expire)
        stop_event = asyncio.Event()

        runner = asyncio.create_task(
            run_watchdog(
                state,
                interval_seconds=0.01,
                max_silence_seconds=60,
                stop_event=stop_event,
            ),
        )
        await asyncio.wait_for(sweep_call.wait(), timeout=1.0)
        stop_event.set()
        await asyncio.wait_for(runner, timeout=1.0)

        assert state.expire_stale_developer_v_ms.await_count >= 1
        # Verify the RPC was called with the configured threshold.
        call = state.expire_stale_developer_v_ms.await_args_list[0]
        req = call.args[0]
        assert req.max_silence_seconds == 60

    async def test_grpc_error_swallowed_loop_continues(self) -> None:
        """A state-service blip must not crash the gateway — the loop
        keeps sweeping on the next tick.
        """
        from agent_gateway.watchdog import run_watchdog

        state = AsyncMock()
        second_call = asyncio.Event()
        calls = [0]

        async def _dispatch(_req):  # noqa: ANN001, ANN202
            calls[0] += 1
            if calls[0] == 1:
                raise grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, "down")
            second_call.set()
            return ExpireStaleDeveloperVMsResponse(expired_count=0)

        state.expire_stale_developer_v_ms = AsyncMock(side_effect=_dispatch)
        stop_event = asyncio.Event()

        runner = asyncio.create_task(
            run_watchdog(
                state,
                interval_seconds=0.01,
                max_silence_seconds=60,
                stop_event=stop_event,
            ),
        )
        await asyncio.wait_for(second_call.wait(), timeout=1.0)
        stop_event.set()
        await asyncio.wait_for(runner, timeout=1.0)

        # First call raised, second returned — runner survived.
        assert state.expire_stale_developer_v_ms.await_count >= 2

    async def test_transport_error_swallowed(self) -> None:
        """ConnectionError (channel reset) is not a gRPC error but must
        still be tolerated — state-service restart during a watchdog
        call should not take down the gateway.
        """
        from agent_gateway.watchdog import run_watchdog

        state = AsyncMock()
        second_call = asyncio.Event()
        calls = [0]

        async def _dispatch(_req):  # noqa: ANN001, ANN202
            calls[0] += 1
            if calls[0] == 1:
                raise ConnectionError("channel reset")
            second_call.set()
            return ExpireStaleDeveloperVMsResponse(expired_count=0)

        state.expire_stale_developer_v_ms = AsyncMock(side_effect=_dispatch)
        stop_event = asyncio.Event()
        runner = asyncio.create_task(
            run_watchdog(
                state,
                interval_seconds=0.01,
                max_silence_seconds=60,
                stop_event=stop_event,
            ),
        )
        await asyncio.wait_for(second_call.wait(), timeout=1.0)
        stop_event.set()
        await asyncio.wait_for(runner, timeout=1.0)
        assert calls[0] >= 2

    async def test_stop_event_mid_sleep_terminates_within_interval(self) -> None:
        """A fired stop_event during the sleep wakes the loop immediately.
        Proves the ``asyncio.wait_for(stop_event.wait(), ...)`` pattern
        doesn't block until the full interval.
        """
        from agent_gateway.watchdog import run_watchdog

        state = AsyncMock()
        state.expire_stale_developer_v_ms = AsyncMock(
            return_value=ExpireStaleDeveloperVMsResponse(expired_count=0),
        )
        stop_event = asyncio.Event()

        # Use a large interval so only stop_event can end the loop in
        # time.  If the stop wakeup was broken we'd time out.
        runner = asyncio.create_task(
            run_watchdog(
                state,
                interval_seconds=5.0,
                max_silence_seconds=60,
                stop_event=stop_event,
            ),
        )
        # Fire stop after a short delay and expect fast shutdown.
        await asyncio.sleep(0.05)
        stop_event.set()
        await asyncio.wait_for(runner, timeout=0.5)


@pytest.mark.asyncio
async def test_exports_run_watchdog_symbol() -> None:
    """Smoke: the module surfaces the callable the main.py wiring
    imports by name.
    """
    from agent_gateway.watchdog import run_watchdog

    assert callable(run_watchdog)
