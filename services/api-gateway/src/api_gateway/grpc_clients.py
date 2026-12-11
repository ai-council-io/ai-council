"""gRPC client pool for api-gateway.

Each downstream service is reached through a long-lived
:class:`ServiceChannel` whose cached :class:`grpclib.client.Channel`
is rebuilt automatically when an RPC raises a transport-class error
(see :func:`ai_council_shared.grpc_client.is_connection_error`).
The pool exposes one typed property per service that returns a
:class:`_HealingStubProxy` cast to the real stub type — call sites
keep the familiar ``pool.state.list_developer_v_ms(req)`` shape.

Why a proxy rather than a context manager
-----------------------------------------
A previous version returned a real stub from each property and asked
routes to call ``pool.record_failure(...)`` / ``record_success(...)``
manually after every RPC. Only one route file actually did that, so
the breaker counts were inconsistent and — worse — the cached
:class:`Channel` was never invalidated on connection-class failure.
A poisoned channel kept returning ``GRPCError(UNKNOWN, "Missing
content-type header", ...)`` indefinitely after a downstream restart;
the breaker bounced OPEN ↔ HALF_OPEN forever (post-mortem 2026-05-01,
ADR-023). The proxy makes both behaviours uniform across all 30+
routes without per-route migration: every RPC is automatically
classified, the breaker is fed correctly, and the channel is rebuilt
the moment a transport error appears.

The breaker itself is a shared :class:`pybreaker.CircuitBreaker`
keyed by ``"gateway.<service>"`` (process singleton through
:func:`ai_council_shared.resilience.get_circuit_breaker`).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Mapping
from typing import Any, Generic, TypeVar, cast

import pybreaker
from ai_council_proto.ai_council.agent_gateway.v1 import AgentGatewayServiceStub
from ai_council_proto.ai_council.authz.v1 import AuthzServiceStub
from ai_council_proto.ai_council.forge.v1 import ForgeServiceStub
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_proto.ai_council.orchestrator.v1 import OrchestratorServiceStub
from ai_council_proto.ai_council.parser.v1 import ParserServiceStub
from ai_council_proto.ai_council.rag.v1 import RagServiceStub
from ai_council_proto.ai_council.review.v1 import ReviewServiceStub
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_proto.ai_council.task_workspace.v1 import TaskWorkspaceServiceStub
from ai_council_proto.ai_council.telemetry.v1 import TelemetryServiceStub
from ai_council_proto.ai_council.ticketing.v1 import TicketingServiceStub
from ai_council_proto.ai_council.vector.v1 import VectorServiceStub
from ai_council_shared.extensions import ExtensionContractError
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_channel,
    is_connection_error,
    is_upstream_fault,
    never_sent,
    stub_for_channel,
)
from ai_council_shared.resilience import breaker_precheck, get_all_breakers, get_circuit_breaker
from grpclib import GRPCError
from grpclib.client import Channel

from api_gateway.config import settings
from api_gateway.middleware.peer_wait import PEER_WAIT_S

logger = logging.getLogger(__name__)


T = TypeVar("T")

#: Strong references to in-flight channel-close tasks. ``asyncio`` keeps only a
#: weak reference to a running task, so a fire-and-forget ``create_task`` whose
#: result nobody holds may be garbage-collected before it ever runs — the close
#: silently never happens. Entries remove themselves on completion.
_CLOSING: set[asyncio.Task[None]] = set()


class ServiceChannel:
    """Long-lived, self-healing gRPC channel to one downstream service.

    Holds a single grpclib :class:`Channel` that is rebuilt on
    transport-level failure. Breaker state is delegated to a shared
    :class:`pybreaker.CircuitBreaker`.
    """

    __slots__ = ("name", "host", "breaker", "refusing_since", "_channel")

    def __init__(
        self,
        name: str,
        host: str,
        breaker: pybreaker.CircuitBreaker,
    ) -> None:
        self.name = name
        self.host = host
        self.breaker = breaker
        # Monotonic time of the first refused connection of the current outage; None once the
        # peer answers. A waiting caller's allowance counts from here (_PeerWait).
        self.refusing_since: float | None = None
        self._channel: Channel | None = None

    def get_channel(self) -> Channel:
        """Return the cached channel, opening one lazily on first use."""
        if self._channel is None:
            self._channel = create_channel(self.host)
        return self._channel

    def invalidate(self) -> None:
        """Drop the cached channel; the next ``get_channel`` rebuilds.

        Synchronous on purpose — the proxy invalidates from inside the
        per-call exception handler, which would otherwise have to
        manage two await points (RPC + close) per call. The actual
        socket close is fire-and-forget, but the task is kept in
        :data:`_CLOSING` until it finishes: asyncio holds only a weak
        reference to a running task, so a bare ``create_task`` can be
        collected mid-flight and the close never runs. That is what
        produced ``ERROR:asyncio:Unclosed connection: Channel('graph-
        service', 50052, ...)`` after a downstream blip — the slot was
        already nulled, so nothing else held the channel either.
        """
        channel, self._channel = self._channel, None
        if channel is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Sync test path: no event loop. The Channel constructor
            # required one, so reaching here means the test already
            # tore down its loop. Drop the reference and let GC
            # reclaim the socket.
            logger.debug(
                "ServiceChannel(%s).invalidate: no running loop",
                self.name,
            )
            return
        task = loop.create_task(close_channel_safely(channel))
        _CLOSING.add(task)
        task.add_done_callback(_CLOSING.discard)

    async def close(self) -> None:
        """Close the cached channel awaitably (used at shutdown)."""
        channel, self._channel = self._channel, None
        await close_channel_safely(channel)


def _handle_breaker_error(
    breaker: pybreaker.CircuitBreaker,
    exc: BaseException,
) -> None:
    """Count a failure in pybreaker's state machine — and only count it.

    pybreaker's public async helper ``call_async`` depends on tornado;
    the project standardised on the state-API path used by
    :func:`ai_council_shared.resilience.circuit_breaker`. Same private
    method here keeps the two call sites consistent.

    ``reraise=False``: pybreaker re-raises the counted exception by default, which made
    the caller's own ``raise`` unreachable and left the proxy unable to report an
    unreachable peer as anything but the raw transport error. The caller raises what it
    means. A failure that trips the breaker still raises ``CircuitBreakerError`` here.
    """
    breaker.state._handle_error(exc, reraise=False)  # noqa: SLF001 — see docstring


def _handle_breaker_success(breaker: pybreaker.CircuitBreaker) -> None:
    breaker.state._handle_success()  # noqa: SLF001 — see _handle_breaker_error


class UpstreamUnavailableError(RuntimeError):
    """``service`` cannot take this call right now: its breaker is open, or it did not answer.

    Two forms, one meaning for the caller — "not now, and not your fault":

    * breaker open (no ``cause``): refused before reaching the peer;
      ``"Circuit breaker open for service X"``, the text route code has always matched;
    * transport failure (``cause`` is the connection-class error, also chained as
      ``__cause__``): ``"Service X could not be reached (ConnectionRefusedError)"``.
      ``transport_failure`` is True. ``never_sent`` says the call never left (refused, or the
      name did not resolve): ``grpc_retry`` does not repeat that form, and a caller that
      declared a wait has already waited ``waited_s`` for it (``_PeerWait``).

    A ``RuntimeError`` still, because about a hundred route catch sites turn that into a
    503 by hand — and they keep working. What the type adds is that ``main.create_app``
    answers it once, for every route. Measured 2026-09-17 on the dev stand: a deploy
    restarted state-service; a route with no catch (``PUT /admin/system-config/{key}``)
    answered 500 on the open breaker, and every route answered 500 while the peer was
    down and the breaker not yet open, because the raw transport error reached handlers
    that catch only ``GRPCError``.

    What this does NOT decide: whether a WRITE may be retried. The gateway never retries
    one; a caller that knows its write is idempotent (the SonarQube one-shot's PUT) does.
    """

    def __init__(
        self, service: str, rpc: str, *, cause: BaseException | None = None, waited_s: float = 0.0,
    ) -> None:
        if cause is None:
            message = f"Circuit breaker open for service {service}"
        else:
            message = f"Service {service} could not be reached ({type(cause).__name__})"
            if waited_s:
                message += f"; waited {waited_s:.1f} s for it"
        super().__init__(message)
        self.service = service
        self.rpc = rpc
        self.transport_failure = cause is not None
        self.never_sent = cause is not None and never_sent(cause)
        self.waited_s = waited_s


def _breaker_open_error(service: str, rpc: str) -> UpstreamUnavailableError:
    """Build the ``RuntimeError`` route code turns into a 503 — and LOG it.

    Route code catches this in 98 places across 38 files and answers 503 with
    ``str(exc)`` in the body, and **not one of those catch sites logs**. So the
    server side of an open breaker was invisible: the caller was told
    "Circuit breaker open for service graph" while the gateway's own log said
    nothing whatsoever (measured on the live installation 2026-09-07, where a
    window of 503s on every knowledge write left no server-side trace).

    Logged HERE, at the one point that knows both the service and the RPC,
    instead of at 98 catch sites that know neither — and the convention
    "log the cause before degrading to a generic error status" is satisfied
    for every one of them by this single line.
    """
    logger.warning(
        "Circuit breaker open for service %s — %s refused without reaching the peer",
        service,
        rpc,
    )
    return UpstreamUnavailableError(service, rpc)


def _record_failure_or_open(
    breaker: pybreaker.CircuitBreaker,
    exc: BaseException,
    service: str,
    rpc: str,
) -> None:
    """Record a failure; if it tipped the breaker into OPEN, translate
    pybreaker's :class:`CircuitBreakerError` into the public
    ``RuntimeError("Circuit breaker open for service …")`` contract
    that route code already handles as 503. The original failure is
    chained as ``__cause__`` so post-mortem logs keep the actual
    transport / upstream error visible.
    """
    try:
        _handle_breaker_error(breaker, exc)
    except pybreaker.CircuitBreakerError as breaker_exc:
        raise _breaker_open_error(service, rpc) from breaker_exc


def _admit(breaker: pybreaker.CircuitBreaker, service: str, rpc: str) -> None:
    """Refuse the call while the breaker is open.

    `breaker_precheck` rather than pybreaker's own `state.before_call`, which in the OPEN state
    half-opens and then CALLS the guarded function — on a coroutine function that only builds a
    coroutine nobody awaits, so the breaker closed on a probe that never reached the peer.
    """
    try:
        breaker_precheck(breaker)
    except pybreaker.CircuitBreakerError as exc:
        raise _breaker_open_error(service, rpc) from exc


def _count_transport_failure(
    breaker: pybreaker.CircuitBreaker, exc: BaseException, service: str, rpc: str,
) -> None:
    """Feed a transport failure to the breaker — all but a refused connection.

    A refusal comes back in under a millisecond from a peer that is not listening yet: a breaker
    opened on refusals saves nothing and goes on refusing for its reset timeout after the peer is
    up. Not counted, and not a success either: the count of real failures stays as it was. A name
    that does not resolve IS counted — every attempt costs the resolver's timeout. Measurements:
    defect b1646087 in the knowledge base.
    """
    if isinstance(exc, ConnectionRefusedError):
        return
    _record_failure_or_open(breaker, exc, service, rpc)


class _PeerWait:
    """What one call may still spend waiting for its peer to listen, as its caller declared.

    The allowance counts from when the PEER began refusing (``ServiceChannel.refusing_since``),
    not from this call: a peer down for longer than the allowance is refused at once, so an outage
    costs a waiting caller one allowance, not one per call. Only a call that never left is sent
    again (``never_sent``). A name that does not resolve is waited for as well, but every attempt
    then costs the resolver's own timeout.
    """

    _FIRST_STEP_S = 0.1
    _LONGEST_STEP_S = 1.0

    def __init__(self, svc: ServiceChannel, allowance_s: float) -> None:
        self._svc = svc
        self._allowance_s = allowance_s
        self._step_s = self._FIRST_STEP_S
        self._began: float | None = None

    @property
    def spent_s(self) -> float:
        return 0.0 if self._began is None else time.monotonic() - self._began

    async def again(self, exc: BaseException, service: str, rpc: str) -> bool:
        """Wait a step and say True if the call may be sent again; False hands the failure on."""
        if not never_sent(exc):
            return False
        now = time.monotonic()
        if self._svc.refusing_since is None:
            self._svc.refusing_since = now
        remaining = self._svc.refusing_since + self._allowance_s - now
        if remaining <= 0:
            return False
        if self._began is None:
            self._began = now
            logger.info(
                "Service %s refused %s (%s); waiting up to %.1f s for it, as the caller asked",
                service, rpc, type(exc).__name__, remaining,
            )
        await asyncio.sleep(min(self._step_s, remaining))
        self._step_s = min(self._step_s * 2, self._LONGEST_STEP_S)
        return True

    def answered(self, service: str, rpc: str) -> None:
        self._svc.refusing_since = None
        if self._began is not None:
            logger.info("Service %s answered %s after %.1f s of waiting", service, rpc, self.spent_s)


def _settle_failure(svc: ServiceChannel, exc: BaseException, service: str, rpc: str, waited_s: float) -> None:
    """Classify a failed unary call: raise the public refusal, or return for the caller to re-raise.

    Order matters. Connection-class symptoms also surface as GRPCError(UNKNOWN, "Missing
    content-type header", ...) — that path needs invalidation before it is taken for an
    upstream fault.
    """
    breaker = svc.breaker
    if isinstance(exc, GRPCError):
        svc.refusing_since = None  # the peer answered, so it was listening
    if is_connection_error(exc):
        svc.invalidate()
        logger.warning("gRPC transport error on %s; channel invalidated (%s)", service, type(exc).__name__)
        _count_transport_failure(breaker, exc, service, rpc)
        raise UpstreamUnavailableError(service, rpc, cause=exc, waited_s=waited_s) from exc
    if isinstance(exc, GRPCError) and is_upstream_fault(exc):
        _record_failure_or_open(breaker, exc, service, rpc)
        return
    # Client-fault GRPCError (NOT_FOUND, INVALID_ARGUMENT, UNAUTHENTICATED, ...) or any unrelated
    # exception — do NOT poison the breaker: other callers should not be punished for one route
    # handing in a bad request. A neutral success releases a half-open probe.
    _handle_breaker_success(breaker)


class _HealingStubProxy(Generic[T]):
    """Drop-in replacement for a betterproto stub that classifies
    errors via shared helpers and self-heals the cached channel.

    Per RPC call:

    1. Open-circuit precheck — :func:`breaker_precheck` raises
       :class:`pybreaker.CircuitBreakerError` when the breaker is
       OPEN. We translate that into ``RuntimeError`` so the public
       error contract matches what route code already handles.
    2. Lazy-create stub from the current channel.
    3. Await the RPC. A call that never left (``never_sent``) is sent again
       while the caller's declared wait lasts (``_PeerWait``,
       ``X-AI-Council-Peer-Wait``); a caller that declared none is refused at once.
    4. **Connection-class error** (``is_connection_error``) →
       invalidate channel, count failure (not for a refused connection:
       ``_count_transport_failure``), reraise as ``UpstreamUnavailableError``.
    5. **Upstream-fault GRPCError** (``is_upstream_fault``) → count
       failure, reraise. Channel kept (server problem, not transport).
    6. **Client-fault GRPCError** (NOT_FOUND, INVALID_ARGUMENT,
       UNAUTHENTICATED, …) → reraise without poisoning the breaker.
    7. **Success** → count success.
    """

    __slots__ = ("_pool", "_service", "_stub_cls")

    def __init__(
        self,
        pool: GRPCClientPool,
        service: str,
        stub_cls: type[T],
    ) -> None:
        self._pool = pool
        self._service = service
        self._stub_cls = stub_cls

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 — proxy returns bound coroutine factory
        if name.startswith("_"):
            raise AttributeError(name)

        pool = self._pool
        service = self._service
        stub_cls = self._stub_cls

        # Server-streaming RPCs are emitted by betterproto as
        # ``async def ... yield`` (async generator functions). The unary
        # wrapper below ``await``s the method, which would crash with
        # ``object async_generator can't be used in 'await' expression``
        # — and worse, return a coroutine that the call site then tries
        # to ``async for`` over (TypeError: 'async for' requires an
        # object with __aiter__ method, got coroutine). The dispatch is
        # decided once per attribute lookup based on the unbound class
        # method's kind, so the per-call overhead stays a single getattr
        # plus the pre-existing breaker bookkeeping.
        cls_method = getattr(stub_cls, name, None)
        if cls_method is not None and inspect.isasyncgenfunction(cls_method):
            return _make_streaming_call(pool, service, stub_cls, name)

        async def call(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — forwards stub method's types
            svc = pool.get_service_channel(service)
            breaker = svc.breaker
            _admit(breaker, service, name)
            for listener in breaker.listeners:
                listener.before_call(breaker, call, *args, **kwargs)

            wait = _PeerWait(svc, PEER_WAIT_S.get())
            while True:
                # Built through the shared helper so the stub carries a deadline.
                # Bare `stub_cls(channel)` is what betterproto builds with
                # `timeout=None` — no deadline at all — and this proxy is the path
                # EVERY unary RPC of the REST surface takes, so a half-open HTTP/2
                # connection (peer restart, network flap) left the request hanging
                # forever and the UI spinning (AF-152). A route that legitimately
                # outlives the generic default still overrides it per call with
                # `timeout=deadline_for_budget(...)`, which betterproto resolves
                # ahead of the stub's value.
                #
                # The generic default cannot cut a healthy request short here,
                # because every caller of this surface already declares a SHORTER
                # cap of its own: nginx gives `/api/` 60 s, and mcp-server's HTTP
                # client 60 s. The three routes allowed past that say so explicitly
                # — the agent ops and import-knowledge carry a per-call
                # `deadline_for_budget(...)` and a scoped nginx timeout to match.
                stub = stub_for_channel(stub_cls, svc.get_channel())
                try:
                    result = await getattr(stub, name)(*args, **kwargs)
                except BaseException as exc:
                    if await wait.again(exc, service, name):
                        _admit(breaker, service, name)
                        continue
                    _settle_failure(svc, exc, service, name, wait.spent_s)
                    raise
                wait.answered(service, name)
                _handle_breaker_success(breaker)
                return result

        return call


def _make_streaming_call(
    pool: GRPCClientPool,
    service: str,
    stub_cls: type,
    name: str,
) -> Any:  # noqa: ANN401 — returns an async generator function bound to (pool, service, name)
    """Build the server-streaming counterpart of the unary ``call`` closure.

    Same breaker + channel-healing semantics as the unary path, but
    yields each ``PromptEvent`` (or whatever the stream produces) as
    it arrives so call sites can use the natural
    ``async for x in proxy.method(req)`` pattern.

    Error classification mirrors the unary branch — connection errors
    invalidate the channel and count against the breaker (a refused one
    excepted, ``_count_transport_failure``); upstream faults trip only the
    breaker; client faults / mid-stream cancellations are neutral so they
    don't punish unrelated callers. Never waits for a restarting peer: a
    stream's consumer outlives any one attempt and reconnects on its own.
    """

    async def call_stream(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — async generator
        svc = pool.get_service_channel(service)
        breaker = svc.breaker
        _admit(breaker, service, name)
        for listener in breaker.listeners:
            listener.before_call(breaker, call_stream, *args, **kwargs)

        # timeout=None, said out loud: this branch serves server-streaming RPCs
        # (StreamPromptEvents, WatchTaskDiff) that stay open for the life of a
        # workspace turn. The generic default is a stub-level deadline and would
        # cut the live stream at 120 s.
        stub = stub_for_channel(stub_cls, svc.get_channel(), timeout=None)
        method = getattr(stub, name)
        try:
            async for event in method(*args, **kwargs):
                yield event
        except BaseException as exc:
            if is_connection_error(exc):
                svc.invalidate()
                logger.warning(
                    "gRPC transport error on %s (stream); channel invalidated (%s)",
                    service, type(exc).__name__,
                )
                _count_transport_failure(breaker, exc, service, name)
                raise UpstreamUnavailableError(service, name, cause=exc) from exc
            if isinstance(exc, GRPCError) and is_upstream_fault(exc):
                _record_failure_or_open(breaker, exc, service, name)
                raise
            _handle_breaker_success(breaker)
            raise
        else:
            _handle_breaker_success(breaker)

    return call_stream


class GRPCClientPool:
    """Pool of long-lived, self-healing gRPC channels to all internal services."""

    _BREAKER_PREFIX = "gateway"

    _SERVICE_HOSTS_GETTER = staticmethod(
        lambda: {
            "state": settings.state_service_host,
            "orchestrator": settings.orchestrator_host,
            "rag": settings.rag_service_host,
            "parser": settings.parser_service_host,
            "graph": settings.graph_service_host,
            "vector": settings.vector_service_host,
            "telemetry": settings.telemetry_service_host,
            "forge": settings.forge_service_host,
            "review": settings.review_service_host,
            "ticketing": settings.ticketing_service_host,
            "agent_gateway": settings.agent_gateway_host,
            "task_workspace": settings.task_workspace_service_host,
            "authz": settings.authz_service_host,
        },
    )

    def __init__(self, extension_hosts: Mapping[str, str] | None = None) -> None:
        """Open the gateway's own peers and the ones its extension names (ADR-230).

        ``extension_hosts`` is `GatewayExtension.grpc_services()`; a name the pool already has
        is an `ExtensionContractError`, so an extension cannot re-point an open peer.
        """
        hosts = dict(self._SERVICE_HOSTS_GETTER())
        taken = sorted(set(hosts) & set(extension_hosts or {}))
        if taken:
            raise ExtensionContractError(f"the gateway extension names open peers of the pool: {', '.join(taken)}")
        hosts.update(extension_hosts or {})
        cb_kwargs = {
            "fail_max": settings.circuit_breaker_threshold,
            "reset_timeout": settings.circuit_breaker_timeout,
        }
        # ``get_circuit_breaker`` is a process-singleton-by-name, so
        # the same gateway process always sees the same breaker
        # instance per service. Tests that need a clean slate call
        # :func:`reset_pool_breakers`.
        self._channels: dict[str, ServiceChannel] = {
            name: ServiceChannel(
                name=name,
                host=host,
                breaker=get_circuit_breaker(f"{self._BREAKER_PREFIX}.{name}", **cb_kwargs),
            )
            for name, host in hosts.items()
        }

    def get_service_channel(self, name: str) -> ServiceChannel:
        """Look up the :class:`ServiceChannel` for *name*."""
        try:
            return self._channels[name]
        except KeyError as exc:
            raise KeyError(f"Unknown service: {name}") from exc

    def stub(self, name: str, stub_class: type[T]) -> T:
        """The self-healing stub of the peer *name* — how an extension's routes reach its peers."""
        self.get_service_channel(name)
        return cast("T", _HealingStubProxy(self, name, stub_class))

    @property
    def state(self) -> StateServiceStub:
        return cast(
            "StateServiceStub",
            _HealingStubProxy(self, "state", StateServiceStub),
        )

    @property
    def authz(self) -> AuthzServiceStub:
        return cast(
            "AuthzServiceStub",
            _HealingStubProxy(self, "authz", AuthzServiceStub),
        )

    @property
    def orchestrator(self) -> OrchestratorServiceStub:
        return cast(
            "OrchestratorServiceStub",
            _HealingStubProxy(self, "orchestrator", OrchestratorServiceStub),
        )

    @property
    def rag(self) -> RagServiceStub:
        return cast("RagServiceStub", _HealingStubProxy(self, "rag", RagServiceStub))

    @property
    def parser(self) -> ParserServiceStub:
        return cast(
            "ParserServiceStub",
            _HealingStubProxy(self, "parser", ParserServiceStub),
        )

    @property
    def review(self) -> ReviewServiceStub:
        return cast(
            "ReviewServiceStub",
            _HealingStubProxy(self, "review", ReviewServiceStub),
        )

    @property
    def graph(self) -> GraphServiceStub:
        return cast(
            "GraphServiceStub",
            _HealingStubProxy(self, "graph", GraphServiceStub),
        )

    @property
    def vector(self) -> VectorServiceStub:
        return cast(
            "VectorServiceStub",
            _HealingStubProxy(self, "vector", VectorServiceStub),
        )

    @property
    def task_workspace(self) -> TaskWorkspaceServiceStub:
        return cast(
            "TaskWorkspaceServiceStub",
            _HealingStubProxy(self, "task_workspace", TaskWorkspaceServiceStub),
        )

    @property
    def telemetry(self) -> TelemetryServiceStub:
        return cast(
            "TelemetryServiceStub",
            _HealingStubProxy(self, "telemetry", TelemetryServiceStub),
        )

    @property
    def forge(self) -> ForgeServiceStub:
        return cast(
            "ForgeServiceStub",
            _HealingStubProxy(self, "forge", ForgeServiceStub),
        )

    @property
    def ticketing(self) -> TicketingServiceStub:
        return cast(
            "TicketingServiceStub",
            _HealingStubProxy(self, "ticketing", TicketingServiceStub),
        )

    @property
    def agent_gateway(self) -> AgentGatewayServiceStub:
        return cast(
            "AgentGatewayServiceStub",
            _HealingStubProxy(self, "agent_gateway", AgentGatewayServiceStub),
        )

    async def close_all(self) -> None:
        for name, svc in self._channels.items():
            await svc.close()
            logger.info("gRPC channel closed: %s", name)

    def get_status(self) -> dict[str, Any]:
        """Return per-service breaker state for ``/health/ready``.

        ``circuit_state`` follows pybreaker's ``current_state`` literal
        (``"closed"``, ``"open"``, ``"half-open"``); ``failure_count``
        is the live pybreaker counter.
        """
        return {
            name: {
                "host": svc.host,
                "circuit_state": svc.breaker.current_state,
                "failure_count": svc.breaker.fail_counter,
            }
            for name, svc in self._channels.items()
        }


def reset_pool_breakers() -> None:
    """Test helper — reset every ``gateway.*`` breaker to CLOSED.

    Production code never calls this; pytest fixtures invoke it
    between cases so a previous test's failures don't leak into the
    next one.
    """
    # Every `gateway.*` breaker of the registry, not the open peers alone: an extension's
    # channels have their breakers there too.
    prefix = f"{GRPCClientPool._BREAKER_PREFIX}."  # noqa: SLF001 — test helper
    for name, breaker in get_all_breakers().items():
        if name.startswith(prefix):
            breaker.close()
