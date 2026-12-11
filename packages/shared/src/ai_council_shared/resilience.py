"""Resilience patterns — circuit breaker, retry, timeout decorators."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

import pybreaker
from grpclib import GRPCError
from tenacity import (
    retry,
    retry_if_exception,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from ai_council_shared.grpc_client import is_upstream_fault

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

# Registry of circuit breakers for monitoring
_breakers: dict[str, pybreaker.CircuitBreaker] = {}


class _BreakerStateLogger(pybreaker.CircuitBreakerListener):
    """Write a line whenever a breaker changes state.

    ADR-032 replaced the hand-written breaker — which logged
    ``Circuit breaker OPEN: N failures`` as it tripped — with pybreaker, and
    registered nothing in its place. From then on a breaker could open, fail
    every call on its channel for ``reset_timeout`` seconds and close again
    without writing a single line. Measured on the live installation
    2026-09-07: a ~30 s window in which every knowledge WRITE returned 503 left
    **no trace at all** in twelve hours of gateway log, and the only evidence
    the breaker had been involved was that those 503s came back in 17 ms —
    too fast to have reached the peer.

    Registered on the registry rather than at each call site, so it covers
    every breaker in every service: the registry is the one place all of them
    pass through, and a breaker added next month is covered without anyone
    remembering this file exists.
    """

    def state_change(
        self,
        cb: pybreaker.CircuitBreaker,
        old_state: pybreaker.CircuitBreakerState | None,
        new_state: pybreaker.CircuitBreakerState,
    ) -> None:
        old = old_state.name if old_state is not None else "none"
        if old == new_state.name:
            # ``CircuitBreaker.close()`` notifies unconditionally, and test
            # fixtures call it between cases. Nothing moved; say nothing —
            # otherwise the signal that matters drowns in its own no-ops.
            return
        if new_state.name == pybreaker.STATE_OPEN:
            logger.warning(
                "Circuit breaker %s OPEN after %d failures — every call on it now "
                "fails fast for %.0fs without reaching the peer (was %s)",
                cb.name,
                cb.fail_counter,
                cb.reset_timeout,
                old,
            )
        else:
            logger.info(
                "Circuit breaker %s %s (was %s)",
                cb.name,
                new_state.name.upper(),
                old,
            )


#: One shared instance — the listener holds no state, and pybreaker keeps its
#: own list per breaker.
_STATE_LOGGER = _BreakerStateLogger()

#: Raised by the *caller's* own lifecycle, never by the peer: a cancelled task,
#: Ctrl-C, an interpreter shutdown. Each is a ``BaseException``, so a breaker
#: that counts every ``BaseException`` counts these too.
_NOT_THE_PEER_S_FAULT: tuple[type[BaseException], ...] = (
    asyncio.CancelledError,
    KeyboardInterrupt,
    SystemExit,
)


def _says_nothing_about_the_peer(exc: BaseException) -> bool:
    """True when ``exc`` is no evidence that the peer is unhealthy.

    **What this does NOT do:** it cannot tell a client fault from a peer fault
    for anything but gRPC. An HTTP 404 from an external API and a psycopg
    ``UniqueViolation`` are both business outcomes and both still count against
    their breaker — those call sites raise plain ``Exception`` subclasses that
    carry no status this function could read. Widening it means giving those
    clients a typed error first, not adding guesses here.

    Two families are recognised:

    * the caller's own lifecycle (:data:`_NOT_THE_PEER_S_FAULT`) — a turn that
      was cancelled says nothing about the service it was talking to;
    * a client-fault gRPC status (NOT_FOUND, INVALID_ARGUMENT, UNAUTHENTICATED,
      …) — the peer answered, and answered correctly. ``is_upstream_fault`` is
      the single definition of that split, shared with api-gateway's healing
      stub pool rather than restated here.
    """
    if isinstance(exc, _NOT_THE_PEER_S_FAULT):
        return True
    return isinstance(exc, GRPCError) and not is_upstream_fault(exc)


def get_circuit_breaker(
    name: str,
    *,
    fail_max: int = 5,
    reset_timeout: float = 30.0,
) -> pybreaker.CircuitBreaker:
    """Get or create a circuit breaker by name."""
    if name not in _breakers:
        _breakers[name] = pybreaker.CircuitBreaker(
            fail_max=fail_max,
            reset_timeout=reset_timeout,
            name=name,
            listeners=[_STATE_LOGGER],
            exclude=[_says_nothing_about_the_peer],
        )
    return _breakers[name]


def get_all_breakers() -> dict[str, pybreaker.CircuitBreaker]:
    """All registered circuit breakers (for metrics)."""
    return dict(_breakers)


def breaker_precheck(breaker: pybreaker.CircuitBreaker) -> None:
    """Decide whether an async call may proceed — WITHOUT running it.

    What this does not do: it does not execute the guarded callable, and that
    is the whole of it. pybreaker's ``CircuitBreakerState.before_call`` is a
    no-op precheck in CLOSED and HALF-OPEN, and in OPEN (pybreaker 1.4.1) it is
    not a precheck at all — it half-opens the breaker and then CALLS the
    guarded function itself::

        self._breaker.half_open()
        return self._breaker.call(func, *args, **kwargs)

    On a coroutine function that produces a coroutine object and nothing else.
    The peer is never touched, ``_handle_success`` fires on the object's mere
    creation, and the breaker CLOSES on evidence it never gathered — so the
    real call that follows lands on a closed breaker, and a failure counts as
    one of ``fail_max`` instead of re-opening at once. The abandoned coroutine
    surfaces separately as ``RuntimeWarning: coroutine ... was never awaited``,
    at whatever moment the collector runs, which is how it was found: as an
    unraisable landing on an unrelated test.

    So: raise when the circuit is open and its timeout has not elapsed, move it
    to half-open when the timeout has, and stay out of the way otherwise. The
    caller's own ``_handle_success`` / ``_handle_error`` then decides recovery
    on the REAL call, which is what a half-open trial is for.

    Blind spot, by construction: the state is read and then written without
    holding the breaker's lock, so two concurrent callers can both take the
    half-open transition and both probe. pybreaker's own ``before_call`` has
    the same race and the cost is one extra request against a peer that is
    already being retried, so it is not worth serialising every call to close.
    """
    if breaker.current_state != pybreaker.STATE_OPEN:
        return

    # No public reader for this: the breaker exposes `current_state` but not
    # when it entered it. Same private-API bargain as `_handle_error` below.
    opened_at = breaker._state_storage.opened_at  # noqa: SLF001 — see above
    if opened_at is not None:
        elapses_at = opened_at + timedelta(seconds=breaker.reset_timeout)
        if datetime.now(UTC) < elapses_at:
            msg = "Timeout not elapsed yet, circuit breaker still open"
            raise pybreaker.CircuitBreakerError(msg)

    # Notifies the state listeners, so the open -> half-open move stays visible
    # in the log exactly as it was when pybreaker made it.
    breaker.half_open()


def is_circuit_open(exc: BaseException) -> bool:
    """Whether ``exc`` is a breaker refusing a call it never made.

    The one distinction a caller can act on: an open breaker means the request was
    NOT sent, while a transport failure cannot say whether it landed. Exposed so a
    service can tell the two apart without importing pybreaker itself.
    """
    return isinstance(exc, pybreaker.CircuitBreakerError)


def circuit_breaker(
    name: str,
    *,
    fail_max: int = 5,
    reset_timeout: float = 30.0,
) -> Callable[[F], F]:
    """Circuit breaker decorator for async functions.

    Example:
        @circuit_breaker("neo4j")
        async def query_graph(cypher: str) -> list:
            ...
    """
    breaker = get_circuit_breaker(name, fail_max=fail_max, reset_timeout=reset_timeout)

    def decorator(func: F) -> F:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — transparent decorator forwards caller's types
            # pybreaker.call_async depends on tornado -- use state API instead.
            # `breaker.state` is re-read after the precheck and at each use
            # below rather than captured once: the precheck can move the
            # breaker from OPEN to HALF-OPEN, and a state object captured
            # before that transition dispatches `on_failure` / `on_success` on
            # the state the call did not run in.
            breaker_precheck(breaker)
            for listener in breaker.listeners:
                listener.before_call(breaker, func, *args, **kwargs)
            try:
                result = await func(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 — see below
                # BaseException on purpose, and it is the WIDTH that is load
                # bearing: ``before_call`` has already reserved state on the
                # breaker (in half-open, the single trial slot), so a
                # ``CancelledError`` escaping past here would leave that
                # reservation dangling. What must not happen is counting the
                # cancellation as a peer failure — that is handled by the
                # breaker's ``exclude`` list, where an excluded exception is
                # routed through ``_handle_success`` and re-raised untouched.
                #
                # Known consequence, stated here because it is invisible from
                # the call site: an excluded exception raised while the breaker
                # is HALF-OPEN closes it, so a cancelled trial call reads as a
                # recovered peer. Deliberate — the same trade-off api-gateway's
                # stub pool makes — because the alternative is a breaker that
                # stays open on evidence it never gathered.
                breaker.state._handle_error(exc)  # noqa: SLF001 — no public async API; see the comment above
                raise  # unreachable while pybreaker re-raises, and the guarantee if it stops
            breaker.state._handle_success()  # noqa: SLF001 — see above
            return result

        return wrapper  # type: ignore[return-value]

    return decorator


def retry_with_backoff(
    *,
    max_attempts: int = 3,
    min_wait: float = 1.0,
    max_wait: float = 30.0,
    retry_on: tuple[type[Exception], ...] = (Exception,),
    retry_if: Callable[[BaseException], bool] | None = None,
) -> Callable[[F], F]:
    """Retry decorator with exponential backoff.

    Args:
        max_attempts: Total attempts (including the first call).
        min_wait: Initial backoff multiplier in seconds.
        max_wait: Cap on backoff in seconds.
        retry_on: Exception types eligible for retry. Used only when
            ``retry_if`` is ``None``.
        retry_if: Predicate over the raised exception. When provided,
            takes precedence over ``retry_on`` — useful when retry
            eligibility depends on attributes of the exception (e.g.
            gRPC status code) rather than its type alone.

    Example (type-based)::

        @retry_with_backoff(max_attempts=3, retry_on=(ConnectionError,))
        async def connect_to_db():
            ...

    Example (predicate)::

        @retry_with_backoff(
            max_attempts=3,
            retry_if=is_upstream_fault_or_connection_error,
        )
        async def call_state():
            ...
    """

    retry_strategy = (
        retry_if_exception(retry_if)
        if retry_if is not None
        else retry_if_exception_type(retry_on)
    )

    def decorator(func: F) -> F:
        return retry(  # type: ignore[return-value]
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=min_wait, max=max_wait),
            retry=retry_strategy,
            reraise=True,
        )(func)

    return decorator


def with_timeout(seconds: float) -> Callable[[F], F]:
    """Timeout decorator for async functions.

    Example:
        @with_timeout(10.0)
        async def slow_operation():
            ...
    """

    def decorator(func: F) -> F:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — transparent decorator forwards caller's types
            return await asyncio.wait_for(func(*args, **kwargs), timeout=seconds)

        return wrapper  # type: ignore[return-value]

    return decorator
