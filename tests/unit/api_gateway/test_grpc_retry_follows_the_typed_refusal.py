"""retry_idempotent_grpc retries a call that broke on its way, never a peer that was not there.

The proxy reports a transport failure as ``UpstreamUnavailableError`` with the transport error as
its cause, so routes answer 503 instead of 500 (2026-09-17). The ladder recognises that typed form.

What it repeats: a call that broke after it was sent through a connection that had gone — the
case it was written for (ADR-032). What it does not repeat, measured 2026-12-09 (defect b1646087):
a call refused before it left. A refused peer is restarting, and 4–17 s of restart is not outlasted
by 150 ms of retries; a name that does not resolve costs the resolver's 5 s on every attempt. The
proxy waits those out for a caller that declared it waits (``X-AI-Council-Peer-Wait``).
"""

from __future__ import annotations

import socket

import pytest
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.grpc_retry import retry_idempotent_grpc
from grpclib.exceptions import StreamTerminatedError


@pytest.mark.asyncio
async def test_a_call_that_broke_on_its_way_is_retried() -> None:
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise UpstreamUnavailableError("state", "get_project", cause=StreamTerminatedError("gone"))
        return "ok"

    assert await retry_idempotent_grpc(call) == "ok"
    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", [ConnectionRefusedError(), socket.gaierror(-3, "Try again")])
async def test_a_peer_that_was_not_there_is_not_retried(cause: BaseException) -> None:
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        raise UpstreamUnavailableError("state", "get_project", cause=cause)

    with pytest.raises(UpstreamUnavailableError):
        await retry_idempotent_grpc(call)
    assert calls == 1


@pytest.mark.asyncio
async def test_an_open_breaker_is_not_retried() -> None:
    """It stays open for its reset timeout; three quick attempts only add latency."""
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        raise UpstreamUnavailableError("state", "get_project")

    with pytest.raises(UpstreamUnavailableError):
        await retry_idempotent_grpc(call)
    assert calls == 1
