"""Watchdog loop flipping silent ``online`` VMs to ``offline`` (T3.6.e).

The public-port servicer bumps ``developer_vm.last_seen_at`` on every
agent heartbeat (T3.6.b); that flips rows forward into ``online`` but
never back.  When an agent drops (VM powered off, network blip,
process crash) the row stays ``online`` indefinitely without this
watchdog.

The loop calls state-service's ``ExpireStaleDeveloperVMs`` (T3.6.e,
added alongside this module) at a cadence strictly shorter than the
silence threshold (enforced by ``Settings._watchdog_cadence_sane``)
so disconnects surface within ~one tick of the threshold.

Failure shape:

* gRPC errors from state-service are swallowed at WARNING level — a
  transient state-service blip must not crash agent-gateway.
* ``asyncio.CancelledError`` during the idle ``sleep`` propagates so
  the caller's ``asyncio.gather`` teardown completes normally.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Protocol

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    ExpireStaleDeveloperVMsRequest,
    ExpireStaleDeveloperVMsResponse,
)

logger = logging.getLogger(__name__)


class _StateClientLike(Protocol):
    """Narrow Protocol for the single RPC the watchdog consumes.

    Accepting a Protocol rather than the concrete stub keeps unit
    tests free of grpclib channels — a plain ``unittest.mock.AsyncMock``
    with the right attribute name is substitutable.
    """

    async def expire_stale_developer_v_ms(  # noqa: N802 — betterproto name-mangling
        self, request: ExpireStaleDeveloperVMsRequest, /,
    ) -> ExpireStaleDeveloperVMsResponse: ...


async def run_watchdog(
    state_client: _StateClientLike,
    *,
    interval_seconds: float,
    max_silence_seconds: int,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Flip silent-online VMs to ``offline`` on a loop.

    Runs until ``stop_event`` fires or the task is cancelled.  When
    ``stop_event`` is ``None`` the loop runs forever (production boot
    path — cancellation via ``asyncio.gather`` on shutdown).
    """
    logger.info(
        "VM watchdog started: interval=%.1fs, silence_threshold=%ds",
        interval_seconds, max_silence_seconds,
    )
    while True:
        # Sleep first, then sweep — lets the initial heartbeats from
        # freshly-booted agents land before we race them.  Also means
        # we never sweep on a cold start when state-service may still
        # be initialising its connection pool.
        if stop_event is not None:
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=interval_seconds,
                )
            except TimeoutError:
                pass
            else:
                # stop_event fired during the sleep — exit cleanly
                # without one final sweep (the caller asked us to stop).
                logger.info("VM watchdog stopped via stop_event")
                return
        else:
            await asyncio.sleep(interval_seconds)

        try:
            resp = await state_client.expire_stale_developer_v_ms(
                ExpireStaleDeveloperVMsRequest(
                    max_silence_seconds=max_silence_seconds,
                ),
            )
        except grpclib.GRPCError as exc:
            # Transient state-service failure (restart, network blip)
            # should not crash the gateway.  Log + keep going — next
            # sweep will retry.  NB: ``message`` collides with a
            # reserved LogRecord attribute, so we flatten into the
            # formatted log string rather than ``extra``.
            logger.warning(
                "watchdog sweep failed (grpc): status=%s detail=%s",
                exc.status.name, exc.message or "",
            )
        except (ConnectionError, OSError) as exc:
            logger.warning(
                "watchdog sweep failed (transport)",
                extra={"error": str(exc)},
            )
        else:
            if resp.expired_count > 0:
                logger.info(
                    "watchdog flipped %d stale VM(s) to offline",
                    resp.expired_count,
                )
