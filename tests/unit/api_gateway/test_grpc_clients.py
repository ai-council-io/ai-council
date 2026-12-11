"""Tests for the api-gateway gRPC client pool.

Covers the post-mortem 2026-05-01 fix: long-lived self-healing channels
plus pybreaker-backed accounting via :class:`_HealingStubProxy`. The
suite asserts three invariants:

* Connection-class failures invalidate the cached channel before the
  next call (no more "poisoned channel held forever").
* Upstream-fault GRPCErrors poison the breaker; client-fault
  GRPCErrors do not (so a 404 on one route can't 503 every other one).
* The breaker recovers on the half-open probe once the channel heals.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pybreaker
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ListProjectsRequest as _ListProjectsRequest,
)
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from api_gateway.grpc_clients import (
    GRPCClientPool,
    ServiceChannel,
    UpstreamUnavailableError,
    _HealingStubProxy,
    reset_pool_breakers,
)
from grpclib import GRPCError
from grpclib.client import Channel
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import StreamTerminatedError


@pytest.fixture(autouse=True)
def _reset_breakers() -> None:
    """pybreaker's registry is process-global by name. Reset between
    tests so a failure-count from a prior case doesn't leak in.
    """
    reset_pool_breakers()


# ---------------------------------------------------------------------------
# ServiceChannel
# ---------------------------------------------------------------------------


class TestServiceChannel:
    def _make(self) -> ServiceChannel:
        breaker = pybreaker.CircuitBreaker(fail_max=5, name="test.svc")
        return ServiceChannel(name="svc", host="localhost:50051", breaker=breaker)

    @pytest.mark.asyncio
    async def test_lazy_channel_creation(self) -> None:
        svc = self._make()
        channel = svc.get_channel()
        assert channel is not None
        # Calling again returns the same channel.
        assert svc.get_channel() is channel
        await svc.close()

    @pytest.mark.asyncio
    async def test_invalidate_drops_channel(self) -> None:
        svc = self._make()
        channel = svc.get_channel()
        assert channel is not None

        svc.invalidate()

        # Slot is cleared synchronously — next call MUST build a fresh one.
        assert svc._channel is None  # noqa: SLF001 — explicit invariant check
        new_channel = svc.get_channel()
        assert new_channel is not channel

        # Let the fire-and-forget close task drain.
        await asyncio.sleep(0)
        await svc.close()

    @pytest.mark.asyncio
    async def test_close_clears_slot(self) -> None:
        svc = self._make()
        svc.get_channel()
        await svc.close()
        assert svc._channel is None  # noqa: SLF001 — explicit invariant check

    def test_invalidate_without_channel_is_noop(self) -> None:
        svc = self._make()
        # Never opened — must not raise even though no event loop is running.
        svc.invalidate()
        assert svc._channel is None  # noqa: SLF001 — explicit invariant check


# ---------------------------------------------------------------------------
# _HealingStubProxy — error classification + channel self-heal
# ---------------------------------------------------------------------------


class _FakeStub:
    """Minimal stub the proxy can instantiate against a Channel.

    Each instance records the underlying Channel object so tests can
    assert that the proxy used a *fresh* channel after invalidation.
    """

    # The proxy reaches in via ``__getattr__("rpc_method")``, so we
    # define the per-test method on the fixture's stub class.
    last_channel: Channel | None = None
    last_timeout: float | None = None

    def __init__(self, channel: Channel, *, timeout: float | None = None) -> None:
        # `timeout` is not decoration: the proxy builds every stub through
        # `stub_for_channel`, which passes the deadline at CONSTRUCTION — the
        # only place "no deadline" can be expressed (AF-152). A double that
        # refuses the argument is a double of the contract this file's subject
        # no longer has, and it would hide the deadline going missing.
        type(self).last_channel = channel
        type(self).last_timeout = timeout
        self._channel = channel
        self._timeout = timeout


def _make_stub_class(behaviour: list[BaseException | str]) -> type[_FakeStub]:
    """Build a stub class whose ``rpc`` method consumes one entry from
    *behaviour* per call. Strings are returned as the result; exception
    instances are raised. Tracks the channel each call saw.
    """

    class _Stub(_FakeStub):
        channels_seen: list[Channel] = []

        async def rpc(self, *_args: Any, **_kwargs: Any) -> str:
            type(self).channels_seen.append(self._channel)
            outcome = behaviour.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    _Stub.channels_seen = []
    _Stub.last_channel = None
    return _Stub


def _make_pool_for(stub_cls: type[_FakeStub]) -> tuple[GRPCClientPool, Any]:
    """Real :class:`GRPCClientPool` plus a healing proxy bound to *stub_cls*.

    The proxy reaches for ``pool.get_service_channel("state")`` for
    breaker / channel state, so all the production code paths run; we
    only swap the stub class so the test can choose what each call
    returns or raises.
    """
    pool = GRPCClientPool()
    proxy = _HealingStubProxy(pool, "state", stub_cls)
    return pool, proxy


class TestHealingStubProxy:
    @pytest.mark.asyncio
    async def test_success_records_breaker_success(self) -> None:
        stub_cls = _make_stub_class(["ok"])
        pool, proxy = _make_pool_for(stub_cls)

        result = await proxy.rpc()

        assert result == "ok"
        breaker = pool.get_service_channel("state").breaker
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_channel_invalidated_on_connection_refused(self) -> None:
        stub_cls = _make_stub_class([ConnectionRefusedError("boom"), "ok"])
        pool, proxy = _make_pool_for(stub_cls)

        with pytest.raises(UpstreamUnavailableError) as refused:
            await proxy.rpc()
        assert isinstance(refused.value.__cause__, ConnectionRefusedError)

        # Second call must use a *different* Channel because the first
        # poisoned one was invalidated.
        result = await proxy.rpc()
        assert result == "ok"
        seen = stub_cls.channels_seen  # type: ignore[attr-defined]
        assert len(seen) == 2
        assert seen[0] is not seen[1]

        await asyncio.sleep(0)  # drain fire-and-forget close
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_channel_invalidated_on_missing_content_type(self) -> None:
        # The exact symptom from the post-mortem: peer was restarted,
        # cached HTTP/2 stream returns a non-gRPC response, grpclib
        # surfaces it as GRPCError(UNKNOWN, "Missing content-type ...").
        stub_cls = _make_stub_class(
            [
                GRPCError(GRPCStatus.UNKNOWN, "Missing content-type header", None),
                "ok",
            ],
        )
        pool, proxy = _make_pool_for(stub_cls)

        with pytest.raises(UpstreamUnavailableError) as refused:
            await proxy.rpc()
        assert isinstance(refused.value.__cause__, GRPCError)

        result = await proxy.rpc()
        assert result == "ok"
        seen = stub_cls.channels_seen  # type: ignore[attr-defined]
        assert len(seen) == 2
        assert seen[0] is not seen[1]

        await asyncio.sleep(0)
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_an_unreachable_peer_is_a_named_retryable_refusal(self) -> None:
        """Measured 2026-09-17: while state-service was stopped, the raw transport error
        reached routes that catch only GRPCError and answered an anonymous 500."""
        import socket

        stub_cls = _make_stub_class([socket.gaierror(-3, "Try again"), "ok"])
        pool, proxy = _make_pool_for(stub_cls)

        with pytest.raises(UpstreamUnavailableError) as refused:
            await proxy.rpc()

        assert refused.value.transport_failure is True
        assert (refused.value.service, refused.value.rpc) == ("state", "rpc")
        assert str(refused.value) == "Service state could not be reached (gaierror)"
        assert isinstance(refused.value.__cause__, socket.gaierror)
        assert pool.get_service_channel("state").breaker.fail_counter == 1, "counted"
        assert await proxy.rpc() == "ok", "and the channel was rebuilt"

        await asyncio.sleep(0)
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_channel_invalidated_on_stream_terminated(self) -> None:
        stub_cls = _make_stub_class([StreamTerminatedError("peer gone"), "ok"])
        pool, proxy = _make_pool_for(stub_cls)

        with pytest.raises(UpstreamUnavailableError):
            await proxy.rpc()
        result = await proxy.rpc()
        assert result == "ok"
        seen = stub_cls.channels_seen  # type: ignore[attr-defined]
        assert seen[0] is not seen[1]

        await asyncio.sleep(0)
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_breaker_poisoned_by_upstream_fault(self) -> None:
        # ``threshold`` UNAVAILABLE responses → breaker OPEN. Channel is
        # NOT rebuilt because the problem is server-side, not transport.
        # The first ``threshold-1`` calls reraise the original GRPCError;
        # the call that tips the breaker into OPEN raises RuntimeError
        # (public contract route code already handles as 503).
        threshold = 5
        stub_cls = _make_stub_class(
            [GRPCError(GRPCStatus.UNAVAILABLE, "down", None) for _ in range(threshold)],
        )
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker
        breaker.fail_max = threshold

        for _ in range(threshold - 1):
            with pytest.raises(GRPCError):
                await proxy.rpc()

        # Call N: tips the breaker into OPEN — original error is chained
        # as __cause__ via ``raise ... from breaker_exc`` for log trace.
        with pytest.raises(RuntimeError, match="Circuit breaker open"):
            await proxy.rpc()

        assert breaker.current_state == "open"

        # Call N+1: breaker already OPEN, short-circuits in before_call.
        with pytest.raises(RuntimeError, match="Circuit breaker open"):
            await proxy.rpc()

        # All calls that reached the stub used the SAME channel — server
        # fault, not transport — so no invalidation happened.
        seen = stub_cls.channels_seen  # type: ignore[attr-defined]
        assert all(ch is seen[0] for ch in seen)

        await pool.close_all()

    @pytest.mark.asyncio
    async def test_breaker_not_poisoned_by_client_fault(self) -> None:
        # NOT_FOUND on every call — must NOT open the breaker even after
        # many calls, because that's a normal business outcome.
        stub_cls = _make_stub_class(
            [GRPCError(GRPCStatus.NOT_FOUND, "missing", None) for _ in range(20)],
        )
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker

        for _ in range(20):
            with pytest.raises(GRPCError):
                await proxy.rpc()

        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_breaker_not_poisoned_by_unauthenticated(self) -> None:
        # UNAUTHENTICATED is a client fault. One bad-token request
        # must not 503 every legitimate user.
        stub_cls = _make_stub_class(
            [GRPCError(GRPCStatus.UNAUTHENTICATED, "bad token", None) for _ in range(20)],
        )
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker

        for _ in range(20):
            with pytest.raises(GRPCError):
                await proxy.rpc()

        assert breaker.current_state == "closed"
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_breaker_recovers_after_channel_heals(self) -> None:
        # The exact post-mortem scenario: ``threshold`` connection
        # errors -> breaker OPEN, but the channel has been invalidated
        # along the way. After reset_timeout the half-open probe sees a
        # fresh channel and succeeds, returning the breaker to CLOSED.
        # A broken stream, not a refused connect: a refusal is not counted
        # (defect b1646087, test_a_restarting_peer_is_waited_out_...).
        threshold = 5
        sequence: list[BaseException | str] = [
            StreamTerminatedError("peer gone") for _ in range(threshold)
        ]
        sequence.append("recovered")
        stub_cls = _make_stub_class(sequence)
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker
        breaker.fail_max = threshold
        # Tiny reset_timeout so the test doesn't sleep 30 seconds.
        breaker.reset_timeout = 0.05

        # First N-1 fails reraise the original transport error.
        for _ in range(threshold - 1):
            with pytest.raises(UpstreamUnavailableError, match="could not be reached"):
                await proxy.rpc()
        # The call that tips the breaker into OPEN surfaces as
        # RuntimeError per the public contract.
        with pytest.raises(RuntimeError, match="Circuit breaker open"):
            await proxy.rpc()

        assert breaker.current_state == "open"

        # Wait past reset_timeout so pybreaker's half-open probe lets
        # the next call through.
        await asyncio.sleep(0.1)

        # Drain any pending fire-and-forget close before the recovery
        # probe so the channels_seen list reflects only stub-visible
        # calls.
        await asyncio.sleep(0)

        result = await proxy.rpc()
        assert result == "recovered"
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0

        await asyncio.sleep(0)
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_a_failed_recovery_probe_reopens_the_breaker(self) -> None:
        """The other half of the case above, and the one that discriminates.

        pybreaker's ``before_call`` is a precheck in every state but OPEN,
        where (1.4.1) it half-opens and then CALLS the guarded function —
        which on a coroutine function only builds a coroutine object nobody
        awaits. The breaker therefore closed on a probe that never reached the
        peer, and the real failure that followed landed on a CLOSED breaker as
        failure 1 of ``fail_max``: after every ``reset_timeout`` a dead peer
        got five more requests instead of one.

        So on this input the two versions answer differently: with the phantom
        probe the caller sees the transport refusal and the breaker reads
        ``closed``; with a precheck that runs nothing, the trial failure
        re-opens it and the caller gets the public 503 contract.
        """
        threshold = 5
        sequence: list[BaseException | str] = [
            StreamTerminatedError("peer gone") for _ in range(threshold + 1)
        ]
        stub_cls = _make_stub_class(sequence)
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker
        breaker.fail_max = threshold
        breaker.reset_timeout = 0.05

        for _ in range(threshold - 1):
            with pytest.raises(UpstreamUnavailableError, match="could not be reached"):
                await proxy.rpc()
        with pytest.raises(RuntimeError, match="Circuit breaker open"):
            await proxy.rpc()
        assert breaker.current_state == "open"

        await asyncio.sleep(0.1)

        with pytest.raises(RuntimeError, match="Circuit breaker open"):
            await proxy.rpc()
        assert breaker.current_state == "open"

        await asyncio.sleep(0)
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_the_recovery_probe_abandons_no_coroutine(self) -> None:
        """A probe that only BUILDS the call leaves the coroutine unawaited,
        and Python reports it whenever the collector next runs — on some other
        test, as an unraisable, which is how this surfaced.
        """
        import gc
        import warnings

        stub_cls = _make_stub_class(["recovered"])
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker
        breaker.reset_timeout = 0.05
        breaker.open()
        assert breaker.current_state == "open"

        await asyncio.sleep(0.1)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert await proxy.rpc() == "recovered"
            gc.collect()

        ghosts = [w for w in caught if "never awaited" in str(w.message)]
        assert not ghosts, f"the probe built a call nobody awaited: {ghosts}"

        await asyncio.sleep(0)
        await pool.close_all()


# ---------------------------------------------------------------------------
# GRPCClientPool — typed surface still matches stub classes via cast()
# ---------------------------------------------------------------------------


class TestGRPCClientPool:
    @pytest.mark.asyncio
    async def test_state_proxy_quacks_like_stub(self) -> None:
        """Proxy is opaque at runtime but ``cast`` keeps the property
        type as ``StateServiceStub`` — the route call shape
        ``pool.state.list_developer_v_ms(req)`` survives unchanged.
        """
        pool = GRPCClientPool()
        stub = pool.state
        # ``isinstance`` check on the proxy would fail; the contract
        # is *type-checker-time*, not runtime. Just verify attribute
        # access yields a callable for at least one known method.
        method = stub.list_developer_v_ms  # type: ignore[attr-defined]
        assert callable(method)
        # Stub class accessor must still be discoverable for code that
        # introspects the type at static analysis time.
        assert StateServiceStub.__name__ == "StateServiceStub"
        await pool.close_all()

    def test_get_status_uses_pybreaker_state(self) -> None:
        pool = GRPCClientPool()
        status = pool.get_status()
        assert "state" in status
        assert status["state"]["circuit_state"] == "closed"
        assert status["state"]["failure_count"] == 0

    def test_unknown_service_raises(self) -> None:
        pool = GRPCClientPool()
        with pytest.raises(KeyError, match="Unknown service"):
            pool.get_service_channel("does_not_exist")

    @pytest.mark.asyncio
    async def test_close_all_clears_channels(self) -> None:
        pool = GRPCClientPool()
        # Trigger lazy creation by calling get_channel directly via
        # the service handle — proxy access doesn't open the channel
        # because we never invoke an RPC method here.
        pool.get_service_channel("state").get_channel()
        await pool.close_all()
        assert pool.get_service_channel("state")._channel is None  # noqa: SLF001


# ---------------------------------------------------------------------------
# Server-streaming dispatch — the proxy must yield events, not return a
# coroutine. Regression for the chat "internal stream error" caused by the
# unary `await method(...)` path being applied to an async generator.
# ---------------------------------------------------------------------------


def _make_streaming_stub_class(
    behaviour: list[BaseException | list[str]],
) -> type[_FakeStub]:
    """Build a stub class whose ``rpc_stream`` is an async generator.

    Each entry in *behaviour*:
      * ``list[str]`` — yield each value in order, then complete.
      * ``BaseException`` — raise mid-stream (after yielding nothing).
    """

    class _Stub(_FakeStub):
        channels_seen: list[Channel] = []

        async def rpc_stream(self, *_args: Any, **_kwargs: Any) -> Any:
            type(self).channels_seen.append(self._channel)
            outcome = behaviour.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            for item in outcome:
                yield item

    _Stub.channels_seen = []
    _Stub.last_channel = None
    return _Stub


class TestHealingStubProxyStreaming:
    @pytest.mark.asyncio
    async def test_async_for_yields_events_not_a_coroutine(self) -> None:
        """`async for` must work directly on the proxy method call.

        Before the fix, the proxy wrapped the call in
        ``async def call(...) -> ... = await method(...)``, which made
        ``proxy.rpc_stream(req)`` return a coroutine. Call sites doing
        ``async for x in proxy.rpc_stream(req)`` then crashed with
        ``TypeError: 'async for' requires an object with __aiter__
        method, got coroutine``.  This test pins the contract.
        """
        stub_cls = _make_streaming_stub_class([["a", "b", "c"]])
        pool, proxy = _make_pool_for(stub_cls)

        events: list[str] = []
        async for ev in proxy.rpc_stream():
            events.append(ev)

        assert events == ["a", "b", "c"]
        breaker = pool.get_service_channel("state").breaker
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_stream_connection_error_invalidates_channel(self) -> None:
        """Mid-stream connection-class errors invalidate the channel,
        same as the unary path. A subsequent call gets a fresh channel.
        """
        stub_cls = _make_streaming_stub_class([
            ConnectionRefusedError("boom"),
            ["ok"],
        ])
        pool, proxy = _make_pool_for(stub_cls)

        with pytest.raises(UpstreamUnavailableError):
            async for _ in proxy.rpc_stream():
                pass

        events = [ev async for ev in proxy.rpc_stream()]
        assert events == ["ok"]
        # Two distinct channel instances — the first poisoned one was
        # invalidated and replaced.
        assert len(stub_cls.channels_seen) == 2  # type: ignore[attr-defined]
        assert stub_cls.channels_seen[0] is not stub_cls.channels_seen[1]  # type: ignore[attr-defined]
        await pool.close_all()

    @pytest.mark.asyncio
    async def test_stream_client_fault_does_not_poison_breaker(self) -> None:
        """A NOT_FOUND raised inside the stream must NOT trip the
        breaker — same neutral-success rule as for unary calls. Other
        callers should not be punished for one route's bad request."""
        from grpclib import GRPCError
        from grpclib.const import Status

        stub_cls = _make_streaming_stub_class([
            GRPCError(Status.NOT_FOUND, "missing"),
        ])
        pool, proxy = _make_pool_for(stub_cls)

        with pytest.raises(GRPCError):
            async for _ in proxy.rpc_stream():
                pass

        breaker = pool.get_service_channel("state").breaker
        assert breaker.fail_counter == 0
        assert breaker.current_state == "closed"
        await pool.close_all()


# ---------------------------------------------------------------------------
# The deadline, read off the wire rather than off a mock's kwargs.
#
# This proxy is the path EVERY unary RPC of the REST surface takes, and until
# AF-152 it built its stub as `stub_cls(channel)` — which betterproto
# constructs with `timeout=None`, i.e. no deadline at all. A half-open HTTP/2
# connection (peer restart, network flap, dropped keep-alive) therefore left
# the FastAPI request awaiting forever and the browser spinning.
#
# The class was named by a VARIABLE, so no search for `StateServiceStub(` could
# see it; that is why the audit's count of 79 sites missed the most expensive
# one. And a mocked-stub assertion could not have caught it either — the post
# mortem for 836b87d2 is exactly that story. So these tests drive the REAL
# betterproto stub over a fake Channel and read `Channel.request(timeout=)`,
# which is what actually goes on the wire.
# ---------------------------------------------------------------------------


class _WireStream:
    """The one stream betterproto's unary-unary path drives."""

    def __init__(self, response: object) -> None:
        self._response = response

    async def send_message(self, message: object, end: bool = False) -> None:  # noqa: FBT001, FBT002
        return None

    async def recv_message(self) -> object:
        return self._response


class _WireChannel:
    """A grpclib ``Channel`` stand-in that records every call's deadline."""

    def __init__(self, response: object) -> None:
        self._response = response
        self.timeouts: list[float | None] = []

    def request(  # noqa: PLR0913
        self,
        route: str,
        cardinality: object,
        request_type: object,
        response_type: object,
        *,
        timeout: float | None = None,
        deadline: object = None,
        metadata: object = None,
    ) -> object:
        self.timeouts.append(timeout)
        return self._stream()

    @contextlib.asynccontextmanager
    async def _stream(self) -> AsyncIterator[_WireStream]:
        yield _WireStream(self._response)

    def close(self) -> None:
        return None


def _pool_on(wire: _WireChannel) -> GRPCClientPool:
    """A pool whose one service hands out ``wire`` as its channel."""
    pool = GRPCClientPool()
    pool.get_service_channel("state")._channel = wire  # type: ignore[assignment]  # noqa: SLF001
    return pool


class TestTheDeadlineThatReachesTheWire:
    @pytest.mark.asyncio
    async def test_a_unary_call_carries_the_generic_deadline(self) -> None:
        """Not "the proxy passed something" — what the transport was told."""
        from ai_council_proto.ai_council.state.v1 import ListProjectsResponse
        from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S

        wire = _WireChannel(ListProjectsResponse())
        proxy = _HealingStubProxy(_pool_on(wire), "state", StateServiceStub)

        await proxy.list_projects(_ListProjectsRequest())

        assert wire.timeouts == [DEFAULT_GRPC_TIMEOUT_S], (
            "the RPC went out with no deadline, so a half-open connection hangs "
            "the request forever — the defect AF-152 closed"
        )
        assert wire.timeouts[0] is not None

    @pytest.mark.asyncio
    async def test_a_route_with_its_own_budget_still_overrides_it(self) -> None:
        """The generic default must not cap a call that declared a longer budget.

        Three REST routes legitimately outlive 120 s and say so per call. If the
        stub's default won instead, the fix for the hang would have become a new
        way to kill healthy work.
        """
        from ai_council_proto.ai_council.state.v1 import ListProjectsResponse

        wire = _WireChannel(ListProjectsResponse())
        proxy = _HealingStubProxy(_pool_on(wire), "state", StateServiceStub)

        await proxy.list_projects(_ListProjectsRequest(), timeout=570.0)

        assert wire.timeouts == [570.0]


class TestTheRefusalLeavesATrace:
    """An open breaker refuses calls; the refusal must reach the log.

    ``RuntimeError("Circuit breaker open for service …")`` is caught in 98
    places across 38 gateway files, every one of which answers 503 with the
    message in the BODY and writes nothing to the log. So the caller knew why
    and the server did not — measured live 2026-09-07, where a window of 503s
    on every knowledge write left no server-side trace at all, and the only
    clue was the 17 ms response time.

    The line is written where the error is BUILT, so all 98 catch sites are
    covered by one place. This test drives the real proxy, so removing that
    line fails here rather than in a review.
    """

    @pytest.mark.asyncio
    async def test_a_refused_call_names_the_service_and_the_rpc(self, caplog) -> None:
        import logging

        threshold = 5
        stub_cls = _make_stub_class(
            [GRPCError(GRPCStatus.UNAVAILABLE, "down", None) for _ in range(threshold)],
        )
        pool, proxy = _make_pool_for(stub_cls)
        breaker = pool.get_service_channel("state").breaker
        breaker.fail_max = threshold

        for _ in range(threshold - 1):
            with pytest.raises(GRPCError):
                await proxy.rpc()
        with pytest.raises(RuntimeError, match="Circuit breaker open"):
            await proxy.rpc()
        assert breaker.current_state == "open"

        # The call AFTER the breaker opened — the one a user experiences as a
        # 503 that never reached the peer.
        caplog.clear()
        with (
            caplog.at_level(logging.WARNING, logger="api_gateway.grpc_clients"),
            pytest.raises(RuntimeError, match="Circuit breaker open"),
        ):
            await proxy.rpc()

        refused = [r for r in caplog.records if "Circuit breaker open" in r.message]
        assert refused, "the 503 path logged nothing — the 2026-09-07 blind spot"
        # ``record.getMessage()``, never ``record.message % record.args``: caplog
        # already stores the FORMATTED string, so applying the args a second time
        # raises TypeError instead of failing the assertion it was meant to check.
        rendered = refused[0].getMessage()
        assert "state" in rendered
        # The RPC name is the half that turns "graph is refusing" into "graph is
        # refusing THIS", which is what told the live diagnosis that reads and
        # writes were failing on the same channel.
        assert "rpc" in rendered

        await pool.close_all()
