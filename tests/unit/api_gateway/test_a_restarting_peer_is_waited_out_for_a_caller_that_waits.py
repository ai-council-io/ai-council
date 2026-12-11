"""A peer that refuses connections is waited out for a caller that said it waits (defect b1646087).

The gateway's proxy, over a real socket and a real grpclib server that starts late — the shape of
a container that has started and whose gRPC server is not listening yet (measured 2026-12-09:
rag-service 4.0 s from container start to listening, graph-service 6.4 s, state-service 17 s).

The input that lets the broken version answer wrongly is the late server: before the fix the
first call is refused at once and the route answers 503, whatever the caller declared.

WHAT THIS DOES NOT DO: drive a route or a real restart of a container. The header's road into
the proxy is ``test_the_peer_wait_header_reaches_the_pool.py``; mcp-server's side is
``tests/unit/test_mcp_server/test_a_tool_call_tells_the_gateway_it_waits.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from ai_council_proto.ai_council.rag.v1 import (
    BriefMeOnRequest,
    BriefMeOnResponse,
    RagServiceBase,
    RagServiceStub,
)
from api_gateway.grpc_clients import (
    GRPCClientPool,
    UpstreamUnavailableError,
    _HealingStubProxy,
    reset_pool_breakers,
)
from api_gateway.middleware.peer_wait import PEER_WAIT_S
from grpclib.exceptions import StreamTerminatedError
from grpclib.server import Server

from tests.free_port import free_port


class _Rag(RagServiceBase):
    async def brief_me_on(self, brief_me_on_request: BriefMeOnRequest) -> BriefMeOnResponse:
        return BriefMeOnResponse(target_fqn=f"brief of {brief_me_on_request.target}")


@pytest.fixture(autouse=True)
def _clean_breakers() -> None:
    reset_pool_breakers()


@contextlib.contextmanager
def _caller_waits(seconds: float) -> Iterator[None]:
    token = PEER_WAIT_S.set(seconds)
    try:
        yield
    finally:
        PEER_WAIT_S.reset(token)


@contextlib.asynccontextmanager
async def _rag_listening_after(port: int, delay: float, pool: GRPCClientPool) -> AsyncIterator[None]:
    """A rag server on ``port`` from ``delay`` seconds on. Stopping it first closes ``pool``'s
    channels (they reopen on next use): ``Server.wait_closed`` waits for open client connections."""
    server = Server([_Rag()])

    async def start() -> None:
        await asyncio.sleep(delay)
        await server.start("127.0.0.1", port)

    starting = asyncio.create_task(start())
    try:
        yield
    finally:
        await starting
        await pool.close_all()
        server.close()
        await server.wait_closed()


@contextlib.asynccontextmanager
async def _pool_on(port: int) -> AsyncIterator[GRPCClientPool]:
    pool = GRPCClientPool(extension_hosts={"probe": f"127.0.0.1:{port}"})
    try:
        yield pool
    finally:
        await pool.close_all()


def _rag(pool: GRPCClientPool) -> RagServiceStub:
    return pool.stub("probe", RagServiceStub)


@pytest.mark.asyncio
async def test_a_caller_that_waits_gets_the_answer_once_the_peer_listens() -> None:
    port = free_port()
    async with _pool_on(port) as pool, _rag_listening_after(port, delay=0.8, pool=pool):
        started = time.monotonic()
        with _caller_waits(5.0):
            answer = await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))
        waited = time.monotonic() - started

    assert answer.target_fqn == "brief of x.py"
    assert waited >= 0.7, f"answered after {waited:.2f} s, before the server listened"
    assert pool.get_service_channel("probe").breaker.current_state == "closed"


@pytest.mark.asyncio
async def test_a_caller_that_does_not_wait_is_refused_at_once() -> None:
    """The control, and the shape of every caller before the fix: no declaration, no wait."""
    port = free_port()
    async with _pool_on(port) as pool, _rag_listening_after(port, delay=0.8, pool=pool):
        started = time.monotonic()
        with pytest.raises(UpstreamUnavailableError) as refused:
            await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))
        elapsed = time.monotonic() - started

    assert elapsed < 0.3
    assert refused.value.never_sent is True
    assert str(refused.value) == "Service probe could not be reached (ConnectionRefusedError)"


@pytest.mark.asyncio
async def test_a_refused_connection_never_opens_the_breaker() -> None:
    """Measured 2026-12-09: hook calls opened gateway.graph 6 s before graph-service listened, and
    it went on refusing for 30 s while the service answered. A refusal costs 0.3 ms — there is
    nothing for the breaker to save, and it would refuse the waiting caller as well."""
    port = free_port()
    async with _pool_on(port) as pool, _rag_listening_after(port, delay=0.8, pool=pool):
        breaker = pool.get_service_channel("probe").breaker
        for _ in range(breaker.fail_max * 2):
            with pytest.raises(UpstreamUnavailableError):
                await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0

        with _caller_waits(5.0):
            answer = await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))
    assert answer.target_fqn == "brief of x.py"


@pytest.mark.asyncio
async def test_the_wait_is_bounded_by_how_long_the_peer_has_been_refusing() -> None:
    """A peer that is down for good costs a waiting caller one allowance per outage, not per call."""
    port = free_port()
    async with _pool_on(port) as pool:
        with _caller_waits(0.4):
            started = time.monotonic()
            with pytest.raises(UpstreamUnavailableError) as first:
                await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))
            first_took = time.monotonic() - started

            started = time.monotonic()
            with pytest.raises(UpstreamUnavailableError):
                await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))
            second_took = time.monotonic() - started

    assert 0.35 <= first_took < 1.5, first_took
    assert second_took < 0.2, f"the second call waited {second_took:.2f} s on an outage older than its allowance"
    assert "waited" in str(first.value), str(first.value)


@pytest.mark.asyncio
async def test_the_outage_clock_restarts_once_the_peer_has_answered() -> None:
    port = free_port()
    async with _pool_on(port) as pool:
        with _caller_waits(0.3), pytest.raises(UpstreamUnavailableError):
            await _rag(pool).brief_me_on(BriefMeOnRequest(target="x.py"))

        async with _rag_listening_after(port, delay=0, pool=pool):
            await asyncio.sleep(0.05)
            assert (await _rag(pool).brief_me_on(BriefMeOnRequest(target="a"))).target_fqn == "brief of a"

        # The service went away and comes back: a new outage, so a new allowance — the first
        # one, long spent, must not refuse this caller.
        async with _rag_listening_after(port, delay=0.5, pool=pool):
            with _caller_waits(5.0):
                answer = await _rag(pool).brief_me_on(BriefMeOnRequest(target="b"))
    assert answer.target_fqn == "brief of b"


# --- with a stub double: the failures a real socket does not give on demand ----------------------


class _Stub:
    script: list[Any] = []
    calls = 0

    def __init__(self, _channel: object, *, timeout: float | None = None) -> None:
        del timeout

    async def rpc(self) -> str:
        type(self).calls += 1
        outcome = type(self).script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _proxy(script: list[Any]) -> tuple[GRPCClientPool, Any]:
    stub = type("Stub", (_Stub,), {"script": list(script), "calls": 0})
    pool = GRPCClientPool()
    return pool, _HealingStubProxy(pool, "state", stub)


@pytest.mark.asyncio
async def test_an_unresolvable_name_is_still_counted_by_the_breaker() -> None:
    """The control for the breaker change: a name that does not resolve costs the resolver's
    timeout (5 s measured in the gateway container), so the breaker's fast refusal still pays."""
    pool, proxy = _proxy([socket.gaierror(-3, "Try again")])
    with pytest.raises(UpstreamUnavailableError) as refused:
        await proxy.rpc()
    assert refused.value.never_sent is True
    assert pool.get_service_channel("state").breaker.fail_counter == 1
    await pool.close_all()


@pytest.mark.asyncio
async def test_a_call_that_broke_after_it_was_sent_is_not_replayed() -> None:
    """Only a call that never left may be sent again: this one may have reached the peer."""
    pool, proxy = _proxy([StreamTerminatedError("peer gone"), "second"])
    with _caller_waits(5.0), pytest.raises(UpstreamUnavailableError) as broken:
        await proxy.rpc()
    assert broken.value.never_sent is False
    assert proxy._stub_cls.calls == 1  # noqa: SLF001
    await pool.close_all()


@pytest.mark.asyncio
async def test_a_refused_call_is_sent_again_unchanged() -> None:
    pool, proxy = _proxy([ConnectionRefusedError(), ConnectionRefusedError(), "answered"])
    with _caller_waits(5.0):
        assert await proxy.rpc() == "answered"
    assert proxy._stub_cls.calls == 3  # noqa: SLF001
    assert pool.get_service_channel("state").refusing_since is None, "an answer ends the outage"
    await pool.close_all()
