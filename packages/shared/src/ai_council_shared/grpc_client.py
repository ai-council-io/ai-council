"""Utilities for creating grpclib clients (betterproto stubs)."""
from __future__ import annotations

import asyncio
import inspect
import logging
import math
import os
import socket
from collections.abc import Awaitable, Callable
from typing import Final, TypeVar

from grpclib import GRPCError
from grpclib.client import Channel
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import StreamTerminatedError
from grpclib.protocol import H2Protocol

from ai_council_shared.rpc_tracing import TracedChannel

logger = logging.getLogger(__name__)

T = TypeVar("T")
R = TypeVar("R")


def _default_grpc_timeout() -> float | None:
    """Default per-call deadline (seconds) for unary inter-service gRPC calls.

    grpclib/betterproto apply NO deadline by default, so a half-open HTTP/2
    connection (peer restart, network flap, dropped keep-alive) leaves an
    ``await stub.method(...)`` hanging forever — the symptom that froze L3
    storage for ~1h before Temporal's heartbeat timeout could recover it.

    A finite default turns that infinite hang into a fast ``DEADLINE_EXCEEDED``
    that the caller's retry / Temporal can act on. Generous (120 s) so a large
    legitimate write (e.g. a 2000-row ``batch_upsert`` MERGE into Neo4j) is
    never cut short. Override via ``AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S`` (set to
    ``0`` / empty to disable). Streaming RPCs must opt out explicitly by
    passing ``timeout=None`` to :func:`create_stub`.
    """
    raw = os.environ.get("AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S", "120").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return 120.0
    return value if value > 0 else None


DEFAULT_GRPC_TIMEOUT_S: float | None = _default_grpc_timeout()

# Head-room added on top of a server-side budget when deriving a transport
# deadline from it. Covers request/response serialisation, the queueing the
# server does before it starts its own clock, and clock skew between the two
# processes — so the SERVER's timeout is always the one that fires first and
# the caller gets the server's specific error instead of a bare transport
# DEADLINE_EXCEEDED.
TRANSPORT_DEADLINE_MARGIN_S: Final[float] = 30.0


def deadline_for_budget(budget_seconds: float | int | None) -> float | None:
    """Transport deadline for an RPC that carries its own time budget.

    Some RPCs tell the server how long it may take (``DispatchToAgent``'s
    ``timeout_seconds``, a scan's wall-clock allowance, …). For those the
    generic :data:`DEFAULT_GRPC_TIMEOUT_S` is not a safety net but a bug: it
    is a SECOND, shorter deadline that kills a perfectly healthy operation
    before the server can answer, and the caller cannot tell that from a real
    hang. A budgeted call must outlive its own budget.

    Returns ``budget + TRANSPORT_DEADLINE_MARGIN_S``, or the generic default
    when there is no budget to derive from (``0`` / ``None`` — the wire
    default for "server picks"). Never returns something shorter than the
    generic default, so adding a budget can only ever relax the deadline.
    """
    if not budget_seconds or budget_seconds <= 0:
        return DEFAULT_GRPC_TIMEOUT_S
    derived = float(budget_seconds) + TRANSPORT_DEADLINE_MARGIN_S
    if DEFAULT_GRPC_TIMEOUT_S is None:
        return derived
    return max(derived, DEFAULT_GRPC_TIMEOUT_S)


def parse_address(address: str) -> tuple[str, int]:
    """Parse an address string 'host:port' into a (host, port) tuple."""
    parts = address.rsplit(":", 1)
    if len(parts) != 2:
        raise ValueError(f"Invalid address: {address}, expected 'host:port'")
    return parts[0], int(parts[1])


def create_channel(address: str, *, peer_wait_s: float = 0.0) -> Channel:
    """Create a grpclib Channel from a 'host:port' string.

    The channel is a :class:`~ai_council_shared.rpc_tracing.TracedChannel`: every call through it
    opens a client span and carries ``traceparent`` to the server. This helper being the only way
    channels are opened is what makes that coverage complete.

    A positive ``peer_wait_s`` lets the channel retry refused connections within one window
    per outage. This only retries opening the connection. The RPC keeps its own deadline.
    """
    host, port = parse_address(address)
    if not math.isfinite(peer_wait_s) or peer_wait_s < 0:
        raise ValueError("peer_wait_s must be finite and non-negative")
    if peer_wait_s:
        return _RestartWaitingChannel(host, port, peer_wait_s)
    return TracedChannel(host=host, port=port)


def stub_for_channel(
    stub_class: type[T],
    channel: Channel,
    *,
    timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
) -> T:
    """Attach a betterproto stub to a channel that ALREADY exists.

    The other half of :func:`create_stub`, for callers that own the channel's
    lifetime themselves — a pool that keeps long-lived, self-healing channels
    per service (``api_gateway.grpc_clients.GRPCClientPool``) cannot let a
    factory open one per call.

    It exists because its absence was a hole, not a gap in convenience.
    ``create_stub`` was the only sanctioned way to build a stub AND it insists
    on creating the channel, so a caller holding a pooled channel had no
    correct option at all and fell back to ``stub_class(channel)`` — which
    betterproto builds with ``timeout=None``, i.e. no deadline whatsoever. That
    is how every unary RPC behind the api-gateway pool — the whole REST surface
    of the product — came to have no deadline while the convention that forbids
    it was in force and gated (AF-152).

    Deadline semantics are identical to :func:`create_stub`; see its docstring
    for the four cases and the warning about ``timeout=None``.

    Args:
        stub_class: A *ServiceStub class from proto-gen.
        channel: A channel the CALLER owns and closes.
        timeout: Default per-call deadline (seconds) for every RPC made through
            this stub.

    Returns:
        The stub. The channel is untouched — closing it stays the caller's job.
    """
    return stub_class(channel, timeout=timeout)  # type: ignore[call-arg]


def create_stub(
    stub_class: type[T],
    address: str,
    *,
    timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
    peer_wait_s: float = 0.0,
) -> tuple[T, Channel]:
    """Factory: create a betterproto Stub + Channel.

    Args:
        stub_class: A *ServiceStub class from proto-gen.
        address: Address in 'host:port' format.
        peer_wait_s: Optional connection retry window. See :func:`create_channel`.
        timeout: Default per-call deadline (seconds) applied to every RPC made
            through the stub unless the individual call overrides it. Defaults
            to :data:`DEFAULT_GRPC_TIMEOUT_S` so unary calls cannot hang forever
            on a half-open connection. Three cases:

            * **Plain unary call** — take the default.
            * **Server-/bidi-streaming call** (ParseProject, WatchTaskDiff,
              ControlChannel, …) — pass ``timeout=None``; a stub-level
              deadline would cut the long-lived stream short.
            * **Call that carries its own time budget** (DispatchToAgent's
              ``timeout_seconds``, a long graph maintenance write, …) — derive
              the deadline from that budget via :func:`deadline_for_budget`,
              either here or per-call. The generic default is SHORTER than
              such budgets and would kill the operation mid-flight while the
              server is still legitimately working.

    .. warning::

        "No deadline" is expressible ONLY here, at construction. A per-call
        ``stub.method(req, timeout=None)`` does **not** disable the deadline:
        betterproto resolves it as ``self.timeout if timeout is None else
        timeout`` (``ServiceStub.__resolve_request_kwargs``), i.e. ``None``
        means "inherit the stub's default" — which is
        :data:`DEFAULT_GRPC_TIMEOUT_S` unless this factory was told otherwise.

        This is not hypothetical. ``dispatch_agent`` computed ``None`` for an
        armed workspace turn, passed it per-call, and every such dispatch went
        out with ``grpc-timeout: 120s``; the gateway's server-side deadline
        wrapper cut the stream at ~119 s and two live turns parked on a human
        question died after ~36 min of retries (2026-08-18, tasks 836b87d2 /
        b3e3e78c). Note what would NOT have caught it: the value was a
        variable, so a lint on the literal ``timeout=None`` sees nothing, and
        a unit test asserting on a mocked stub's kwargs sees the ``None`` it
        expects. Only the EFFECTIVE deadline — what reaches
        ``Channel.request`` — is evidence.

    Returns:
        (stub, channel) -- stub for RPC calls, channel for closing.
    """
    channel = create_channel(address, peer_wait_s=peer_wait_s)
    return stub_for_channel(stub_class, channel, timeout=timeout), channel


# Connection-class transport errors. Recovery = drop and rebuild the
# channel; do NOT treat as a server-side fault.
CONNECTION_ERROR_TYPES: tuple[type[BaseException], ...] = (
    ConnectionRefusedError,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    StreamTerminatedError,
    TimeoutError,
    # The peer's NAME did not resolve. In compose that is a stopped or recreated container
    # (EAI_AGAIN, "Try again") — measured 2026-09-17 while state-service was down, when the
    # error went unclassified: no channel rebuild, no breaker count, a raw 500 at the gateway.
    socket.gaierror,
)

# The subset of the above that fails before a byte of the call has left: nobody listened at the
# address, or the address did not resolve. grpclib opens the connection in ``send_request``
# before it writes the request headers, so such a call may be sent again without duplicating it.
NEVER_SENT_ERROR_TYPES: tuple[type[BaseException], ...] = (
    ConnectionRefusedError,
    socket.gaierror,
)

# When grpclib receives a non-gRPC HTTP/2 response (typical after a
# server restart while a client still holds the old HTTP/2 connection),
# it raises GRPCError(UNKNOWN, "Missing content-type header", ...).
# This is a transport-class symptom, not a real server fault, so we
# match it by message and treat it like the OSError family above.
_MISSING_CONTENT_TYPE = "Missing content-type header"

# Server-side faults worth tripping a circuit breaker / retrying for.
_UPSTREAM_FAULT_STATUSES: frozenset[GRPCStatus] = frozenset(
    {
        GRPCStatus.UNAVAILABLE,
        GRPCStatus.UNKNOWN,
        GRPCStatus.DEADLINE_EXCEEDED,
        GRPCStatus.INTERNAL,
        GRPCStatus.RESOURCE_EXHAUSTED,
    },
)


def is_connection_error(exc: BaseException) -> bool:
    """True if ``exc`` is a transport-level failure that requires
    rebuilding the gRPC channel (HTTP/2 GOAWAY, refused connect,
    reset, etc.).

    Callers typically respond by closing the channel and creating a
    new one before retrying. Connection errors should be counted as
    breaker failures because the same poisoned channel will keep
    returning them until rebuilt.
    """
    if isinstance(exc, CONNECTION_ERROR_TYPES):
        return True
    if isinstance(exc, GRPCError) and exc.status == GRPCStatus.UNKNOWN:
        # grpclib raises this when the response is HTTP/2 but not
        # gRPC — e.g. when the peer was just restarted and the cached
        # HTTP/2 stream returns a non-gRPC response.
        message = str(exc.message or "")
        if _MISSING_CONTENT_TYPE in message:
            return True
    return False


def never_sent(exc: BaseException) -> bool:
    """True if the call failed before any of it reached the peer (see ``NEVER_SENT_ERROR_TYPES``).

    A reset connection or a broken stream is not in the set: the request may already have arrived.
    """
    return isinstance(exc, NEVER_SENT_ERROR_TYPES)


class _RestartWaitingChannel(TracedChannel):
    """Wait for a restarting peer while grpclib holds its connection lock.

    The wait runs before request headers, inside the original RPC deadline. A successful
    connection resets the window. An established stream or a server failure is never retried.
    """

    def __init__(self, host: str, port: int, peer_wait_s: float) -> None:
        super().__init__(host=host, port=port)
        self._peer_wait_s = peer_wait_s
        self._refusing_since: float | None = None

    async def _create_connection(self) -> H2Protocol:
        try:
            protocol = await super()._create_connection()
        except OSError as exc:
            if not never_sent(exc):
                raise
            protocol = await self._wait_for_peer(exc)
        self._refusing_since = None
        return protocol

    async def _wait_for_peer(self, refusal: OSError) -> H2Protocol:
        now = asyncio.get_running_loop().time()
        if self._refusing_since is None:
            self._refusing_since = now
        deadline = self._refusing_since + self._peer_wait_s
        if deadline <= now:
            raise refusal

        delay = 0.1
        window = asyncio.timeout_at(deadline)
        try:
            async with window:
                while True:
                    await asyncio.sleep(delay)
                    try:
                        return await super()._create_connection()
                    except OSError as exc:
                        if not never_sent(exc):
                            raise
                        refusal = exc
                    delay = min(delay * 2, 1.0)
        except TimeoutError:
            if not window.expired():
                raise
        raise refusal


def is_upstream_fault(exc: GRPCError) -> bool:
    """True if ``exc`` indicates a *server-side* problem worth
    tripping a circuit breaker for (UNAVAILABLE, INTERNAL, etc.).

    False for client-fault statuses (NOT_FOUND, INVALID_ARGUMENT,
    UNAUTHENTICATED, PERMISSION_DENIED, …): those are normal RPC
    outcomes that should not poison the breaker for the *next*
    caller.
    """
    return exc.status in _UPSTREAM_FAULT_STATUSES


def is_upstream_fault_or_connection_error(exc: BaseException) -> bool:
    """Combined predicate for tenacity ``retry_if`` — True if the
    error is either a transport-level connection failure or a
    server-side fault. Use this on idempotent reads where a single
    short retry can hide a downstream blip from the user without
    risking dangerous duplicate writes.
    """
    if is_connection_error(exc):
        return True
    return isinstance(exc, GRPCError) and is_upstream_fault(exc)


async def close_channel_safely(channel: Channel | None) -> None:
    """Close a grpclib :class:`Channel` regardless of whether
    ``close()`` is sync or async in the installed grpclib version.

    Newer grpclib returns a coroutine from ``close()``; older
    versions close synchronously and return ``None``. Both paths are
    safe to await on; this helper hides the version difference at
    one call site (rather than re-implementing the duck-type at
    every channel teardown across services).

    Errors during close are logged and swallowed — a failure to
    close a poisoned channel must not block the next request from
    creating a fresh one.
    """
    if channel is None:
        return
    try:
        result = channel.close()
    except Exception:
        logger.exception("close_channel_safely: synchronous close failed")
        return
    if inspect.isawaitable(result):
        try:
            await result  # type: ignore[func-returns-value]
        except Exception:
            logger.exception("close_channel_safely: asynchronous close failed")


async def one_shot_call(
    stub_class: type[T],
    address: str,
    call: Callable[[T], Awaitable[R]],
    *,
    timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
) -> R:
    """Open a channel for ONE RPC, make the call, close the channel.

    Fifteen classes named ``_OneShot*Stub`` across three services carried these same four
    lines — create the stub with the deadline on the CONSTRUCTOR, call, close in ``finally``.
    They existed because callers are typed against a Protocol and need an injectable object,
    which is a real requirement; what did not need repeating is the invariant inside.

    The cost of the repetition is on record rather than assumed: one defect —
    a per-call ``timeout=None`` that betterproto reads as "inherit the stub's default" — was
    fixed in twelve of them, one at a time (AF-152). A thirteenth copy written afterwards
    would have carried it back, and nothing would have said so.

    So this is the missing primitive, in the sense AF-152 recorded: a caller who has to invent
    the shape will invent it slightly differently every time, and a gate can only catch
    recurrences if there is something correct to point at. `_OneShotGraphStub` in
    task-workspace-service had already arrived at exactly this helper — privately, for one
    file. This is that helper, one level up.

    The deadline goes on the stub because that is the ONLY place ``None`` can mean "no
    deadline at all"; per call it means "inherit", and the inherited value used to be ``None``
    too (post-mortem 836b87d2 / b3e3e78c: every armed turn went out with ``grpc-timeout: 120s``
    and died at 119 s, fourteen times).

    The channel is closed in ``finally`` through :func:`close_channel_safely`, which absorbs
    the sync/async difference between grpclib versions — twelve inline copies of that
    duck-type were the other half of the same audit.
    """
    stub, channel = create_stub(stub_class, address, timeout=timeout)
    try:
        return await call(stub)
    finally:
        await close_channel_safely(channel)
