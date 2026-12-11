"""Tests for resilience patterns — circuit breaker, retry, timeout."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from ai_council_shared.resilience import (
    circuit_breaker,
    get_all_breakers,
    get_circuit_breaker,
    retry_with_backoff,
    with_timeout,
)


class TestCircuitBreaker:
    def test_get_circuit_breaker_creates_new(self):
        breaker = get_circuit_breaker("test_new")
        assert breaker.name == "test_new"

    def test_get_circuit_breaker_returns_same(self):
        b1 = get_circuit_breaker("test_same")
        b2 = get_circuit_breaker("test_same")
        assert b1 is b2

    def test_get_all_breakers(self):
        get_circuit_breaker("test_all_1")
        get_circuit_breaker("test_all_2")
        breakers = get_all_breakers()
        assert "test_all_1" in breakers
        assert "test_all_2" in breakers

    @pytest.mark.asyncio
    async def test_circuit_breaker_decorator_passes(self):
        @circuit_breaker("test_pass", fail_max=2, reset_timeout=1)
        async def always_succeeds():
            return 42

        result = await always_succeeds()
        assert result == 42

    @pytest.mark.asyncio
    async def test_circuit_breaker_decorator_opens_after_failures(self):
        import pybreaker

        call_count = 0

        @circuit_breaker("test_open", fail_max=2, reset_timeout=60)
        async def always_fails():
            nonlocal call_count
            call_count += 1
            raise ConnectionError("fail")

        # 1st call: fails normally (counter 1 < fail_max 2)
        with pytest.raises(ConnectionError):
            await always_fails()

        # 2nd call: reaches threshold → breaker opens, raises CircuitBreakerError
        with pytest.raises(pybreaker.CircuitBreakerError):
            await always_fails()

        # 3rd call: circuit already open, rejected without calling function
        with pytest.raises(pybreaker.CircuitBreakerError):
            await always_fails()

        # Function was actually called only twice (3rd was blocked by open circuit)
        assert call_count == 2


class TestOnlyAPeerFaultOpensTheBreaker:
    """A breaker must open on the PEER being broken, and on nothing else.

    Each case carries its control — the same shape with an exception that IS a
    peer fault — because a breaker that never opens would pass every one of the
    negative assertions on its own.
    """

    @pytest.mark.asyncio
    async def test_cancellation_does_not_count_against_the_peer(self):
        @circuit_breaker("test_cancel", fail_max=2, reset_timeout=60)
        async def cancelled():
            raise asyncio.CancelledError

        for _ in range(4):
            with pytest.raises(asyncio.CancelledError):
                await cancelled()

        breaker = get_circuit_breaker("test_cancel")
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0

    @pytest.mark.asyncio
    async def test_keyboard_interrupt_does_not_count_against_the_peer(self):
        @circuit_breaker("test_kbint", fail_max=2, reset_timeout=60)
        async def interrupted():
            raise KeyboardInterrupt

        for _ in range(4):
            with pytest.raises(KeyboardInterrupt):
                await interrupted()

        assert get_circuit_breaker("test_kbint").current_state == "closed"

    @pytest.mark.asyncio
    async def test_client_fault_grpc_status_does_not_open_the_breaker(self):
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        @circuit_breaker("test_client_fault", fail_max=2, reset_timeout=60)
        async def not_found():
            raise GRPCError(GRPCStatus.NOT_FOUND, "no such row")

        for _ in range(4):
            with pytest.raises(GRPCError):
                await not_found()

        breaker = get_circuit_breaker("test_client_fault")
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0

    @pytest.mark.asyncio
    async def test_control_an_upstream_grpc_status_still_opens_the_breaker(self):
        """The control for the case above: a breaker that opened for nothing
        would pass every negative assertion in this class."""
        import pybreaker
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        @circuit_breaker("test_upstream_fault", fail_max=2, reset_timeout=60)
        async def unavailable():
            raise GRPCError(GRPCStatus.UNAVAILABLE, "peer down")

        with pytest.raises(GRPCError):
            await unavailable()
        with pytest.raises(pybreaker.CircuitBreakerError):
            await unavailable()

        assert get_circuit_breaker("test_upstream_fault").current_state == "open"

    @pytest.mark.asyncio
    async def test_a_success_after_an_excluded_error_is_still_a_success(self):
        """An excluded exception must not leave the breaker mid-call: pybreaker
        reserves state in ``before_call`` and the wrapper has to release it."""
        calls = 0

        @circuit_breaker("test_excluded_then_ok", fail_max=2, reset_timeout=60)
        async def flaky():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise asyncio.CancelledError
            return "ok"

        with pytest.raises(asyncio.CancelledError):
            await flaky()
        assert await flaky() == "ok"


class TestRetryWithBackoff:
    @pytest.mark.asyncio
    async def test_retry_succeeds_eventually(self):
        attempts = 0

        @retry_with_backoff(max_attempts=3, min_wait=0.01, max_wait=0.1, retry_on=(ValueError,))
        async def fails_twice():
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise ValueError("not yet")
            return "ok"

        result = await fails_twice()
        assert result == "ok"
        assert attempts == 3

    @pytest.mark.asyncio
    async def test_retry_exhausted_raises(self):
        @retry_with_backoff(max_attempts=2, min_wait=0.01, max_wait=0.1, retry_on=(ValueError,))
        async def always_fails():
            raise ValueError("always")

        with pytest.raises(ValueError, match="always"):
            await always_fails()

    @pytest.mark.asyncio
    async def test_retry_if_predicate_only_retries_when_true(self):
        attempts = 0

        def is_retryable(exc: BaseException) -> bool:
            return isinstance(exc, ValueError) and "transient" in str(exc)

        @retry_with_backoff(
            max_attempts=3,
            min_wait=0.01,
            max_wait=0.1,
            retry_if=is_retryable,
        )
        async def transient_then_persistent():
            nonlocal attempts
            attempts += 1
            if attempts < 2:
                raise ValueError("transient blip")
            raise ValueError("persistent failure")

        # Predicate matches the first error -> retry. Second error
        # fails the predicate -> raised immediately, no further attempts.
        with pytest.raises(ValueError, match="persistent failure"):
            await transient_then_persistent()
        assert attempts == 2

    @pytest.mark.asyncio
    async def test_retry_if_takes_precedence_over_retry_on(self):
        # When both are passed, predicate wins. Verifies wiring is
        # correct, not that callers should pass both.
        attempts = 0

        @retry_with_backoff(
            max_attempts=3,
            min_wait=0.01,
            max_wait=0.1,
            retry_on=(KeyError,),  # would NOT match ValueError
            retry_if=lambda _exc: True,  # predicate says retry everything
        )
        async def always_value_error():
            nonlocal attempts
            attempts += 1
            raise ValueError("any")

        with pytest.raises(ValueError, match="any"):
            await always_value_error()
        assert attempts == 3


class TestWithTimeout:
    @pytest.mark.asyncio
    async def test_timeout_succeeds(self):
        @with_timeout(1.0)
        async def fast_op():
            return "fast"

        result = await fast_op()
        assert result == "fast"

    @pytest.mark.asyncio
    async def test_timeout_raises(self):
        @with_timeout(0.01)
        async def slow_op():
            await asyncio.sleep(10)

        with pytest.raises(asyncio.TimeoutError):
            await slow_op()


class TestBreakerTransitionsAreVisible:
    """A breaker that opens must say so in the log.

    ADR-032 dropped the hand-written breaker (which logged
    ``Circuit breaker OPEN: N failures``) for pybreaker and registered no
    listener in its place. Nobody noticed, because nothing FAILS when a
    breaker is silent — it fails much later, when someone reads twelve hours
    of log looking for the reason every write returned 503 and finds not one
    line about a breaker (2026-09-07).

    Pinned here rather than in the gateway: the listener is registered on the
    shared registry, so this covers every breaker in every service.
    """

    @pytest.mark.asyncio
    async def test_opening_names_the_breaker_and_the_failure_count(self, caplog):
        import logging

        @circuit_breaker("test_open_is_logged", fail_max=2, reset_timeout=60)
        async def always_fails():
            raise ConnectionError("fail")

        with caplog.at_level(logging.INFO, logger="ai_council_shared.resilience"):
            for _ in range(2):
                with contextlib.suppress(Exception):
                    await always_fails()

        opened = [r for r in caplog.records if "OPEN" in r.message]
        assert opened, "a breaker opened and the log says nothing — the 2026-09-07 blind spot"
        assert opened[0].levelno == logging.WARNING
        # The name matters as much as the event: a gateway pools fifteen
        # channels, and "a breaker opened" without WHICH one sends the reader
        # to the wrong service.
        # ``record.getMessage()``, never ``record.message % record.args``: caplog
        # already stores the FORMATTED string, so applying the args a second time
        # raises TypeError instead of failing the assertion it was meant to check.
        rendered = opened[0].getMessage()
        assert "test_open_is_logged" in rendered
        assert "2 failures" in rendered

    def test_closing_an_already_closed_breaker_says_nothing(self, caplog):
        """``CircuitBreaker.close()`` notifies unconditionally, and test
        fixtures call it between cases. A no-op transition that logs would
        bury the one that matters.
        """
        import logging

        breaker = get_circuit_breaker("test_noop_close_is_quiet")
        assert breaker.current_state == "closed"

        with caplog.at_level(logging.INFO, logger="ai_council_shared.resilience"):
            breaker.close()

        assert [r for r in caplog.records if "Circuit breaker" in r.message] == []


class TestTheHalfOpenProbeIsTheRealCall:
    """pybreaker's ``before_call`` is a PRECHECK in every state but one.

    In OPEN (pybreaker 1.4.1) it half-opens the breaker and then EXECUTES the
    guarded callable itself — ``self._breaker.call(func, *args)``. On a
    coroutine function that call produces a coroutine object and nothing else:
    the peer is never touched, ``_handle_success`` fires on the object's mere
    creation, and the breaker CLOSES on evidence it never gathered. The
    abandoned object then surfaces as ``RuntimeWarning: coroutine ... was never
    awaited`` at whatever moment the collector happens to run — which is how
    this was found, as an unraisable landing on an unrelated test.

    The discriminating input is a trial call that FAILS after the timeout has
    elapsed: with the phantom probe the breaker is already closed by the time
    the real failure arrives, so it counts as failure 1 of ``fail_max`` and the
    breaker stays CLOSED; with a precheck that runs nothing, the failure lands
    on the half-open state and re-opens the breaker at once.
    """

    @pytest.mark.asyncio
    async def test_a_failed_trial_call_reopens_the_breaker(self):
        import pybreaker

        @circuit_breaker("test_trial_fails", fail_max=2, reset_timeout=0.05)
        async def always_down():
            raise ConnectionRefusedError("peer down")

        breaker = get_circuit_breaker("test_trial_fails")
        with pytest.raises(ConnectionRefusedError):
            await always_down()
        with pytest.raises(pybreaker.CircuitBreakerError):
            await always_down()
        assert breaker.current_state == "open"

        await asyncio.sleep(0.1)

        # The trial call reaches the peer and fails. A half-open breaker
        # re-opens on the FIRST failure; a breaker closed behind our back
        # would merely count it.
        with pytest.raises(pybreaker.CircuitBreakerError):
            await always_down()
        assert breaker.current_state == "open"

    @pytest.mark.asyncio
    async def test_control_a_successful_trial_call_still_closes_the_breaker(self):
        """The control for the case above: a precheck that never let anything
        through would pass every assertion there and break recovery."""
        import pybreaker

        healthy = False

        @circuit_breaker("test_trial_recovers", fail_max=2, reset_timeout=0.05)
        async def flaky():
            if not healthy:
                raise ConnectionRefusedError("peer down")
            return "ok"

        breaker = get_circuit_breaker("test_trial_recovers")
        with pytest.raises(ConnectionRefusedError):
            await flaky()
        with pytest.raises(pybreaker.CircuitBreakerError):
            await flaky()
        assert breaker.current_state == "open"

        await asyncio.sleep(0.1)
        healthy = True

        assert await flaky() == "ok"
        assert breaker.current_state == "closed"
        assert breaker.fail_counter == 0

    @pytest.mark.asyncio
    async def test_the_recovery_attempt_abandons_no_coroutine(self):
        import gc
        import warnings


        @circuit_breaker("test_trial_no_ghost", fail_max=2, reset_timeout=0.05)
        async def flaky():
            return "ok"

        breaker = get_circuit_breaker("test_trial_no_ghost")
        breaker.open()
        assert breaker.current_state == "open"

        await asyncio.sleep(0.1)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            assert await flaky() == "ok"
            gc.collect()

        ghosts = [w for w in caught if "never awaited" in str(w.message)]
        assert not ghosts, f"the probe created a coroutine nobody awaited: {ghosts}"


def test_an_open_breaker_is_told_apart_from_a_failed_call() -> None:
    """A refusal of a call never made is not a failure of one that was (ADR-162)."""
    import pybreaker  # noqa: PLC0415
    from ai_council_shared.resilience import is_circuit_open  # noqa: PLC0415

    assert is_circuit_open(pybreaker.CircuitBreakerError("open"))
    assert not is_circuit_open(ConnectionRefusedError())
    assert not is_circuit_open(RuntimeError("Circuit breaker open for service state"))
