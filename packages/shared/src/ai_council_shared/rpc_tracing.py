"""A span on both sides of every inter-service gRPC call, joined into one trace.

WHAT THIS DOES NOT DO:

* It records nothing until the process installs a tracer provider (``telemetry.setup_tracing``).
  Before that every span here is OpenTelemetry's no-op, and a call pays a few function calls.
* A server handler that ends a call by sending trailers ITSELF, instead of raising, is recorded as
  OK on the server side: the wrapper only sees a normal return. betterproto servicers end every
  failure by raising, so no service in this repository does this; a grpclib-native service
  (``grpclib.health``) would. The CLIENT span is unaffected — it takes the status off the wire.
* Metadata is the only carrier. A channel built without ``create_channel`` starts no client span
  and sends no ``traceparent``, so the server span it reaches is the root of a new trace.

## Why the client span lives on the stream, not on grpclib's events

``SendRequest`` / ``RecvTrailingMetadata`` look like the smaller hook, but the second fires only
when an answer ARRIVES. A call that times out, is refused or loses its connection would never close
a span opened on the first — and those are the calls an operator most needs to see (the 80-second
``ResolveEntityFiles`` of 2026-09-15 was one). Every stub, betterproto's and grpclib's own, enters
the ``Stream`` that ``Channel.request`` returns as an async context manager, so its exit sees every
outcome, including the ones where nothing came back.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any, cast

from grpclib import GRPCError
from grpclib.client import Channel, Stream
from grpclib.const import Status as GRPCStatus
from opentelemetry import propagate, trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode

from ai_council_shared.blind_reading import outgoing_metadata

if TYPE_CHECKING:
    from types import TracebackType

_TRACER_NAME = "ai_council_shared.rpc_tracing"

#: The statuses that mean the SERVER failed. OpenTelemetry's gRPC conventions mark only these as an
#: error on a server span; NOT_FOUND, INVALID_ARGUMENT and the rest are the caller's fault, and
#: painting them red on the server buries real failures under every well-handled bad request. On
#: the client every non-OK status is an error — the call did not get what it asked for.
_SERVER_FAULT_STATUSES = frozenset({
    GRPCStatus.UNKNOWN,
    GRPCStatus.DEADLINE_EXCEEDED,
    GRPCStatus.UNIMPLEMENTED,
    GRPCStatus.INTERNAL,
    GRPCStatus.UNAVAILABLE,
    GRPCStatus.DATA_LOSS,
})


def _tracer() -> trace.Tracer:
    # Looked up per call, not at import: the provider is installed at service start, after this
    # module has long been imported, and a tracer taken before that would stay a no-op forever.
    return trace.get_tracer(_TRACER_NAME)


def _span_name(method: str) -> str:
    """``/pkg.Service/Method`` → ``pkg.Service/Method``, the conventional gRPC span name."""
    return method.lstrip("/")


def _finish(span: Span, exc: BaseException | None, *, server: bool) -> None:
    """Record how the call ended and close the span. The one place both sides decide status."""
    if exc is None:
        span.set_attribute("rpc.grpc.status_code", GRPCStatus.OK.value)
    elif isinstance(exc, GRPCError):
        span.set_attribute("rpc.grpc.status_code", exc.status.value)
        if not server or exc.status in _SERVER_FAULT_STATUSES:
            description = f"{exc.status.name}: {exc.message}" if exc.message else exc.status.name
            span.set_status(Status(StatusCode.ERROR, description))
    else:
        if server:
            # grpclib answers any exception that is not a GRPCError with UNKNOWN.
            span.set_attribute("rpc.grpc.status_code", GRPCStatus.UNKNOWN.value)
        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
    span.end()


def _metadata_pairs(metadata: object) -> list[tuple[str, Any]]:
    if metadata is None:
        return []
    if isinstance(metadata, Mapping):
        # A MultiDict's items() yields every pair, repeated keys included.
        return list(cast("Mapping[str, Any]", metadata).items())
    return list(cast("list[tuple[str, Any]]", metadata))


class _TracedStream:
    """The stream a stub enters, with the client span closed on every way out."""

    __slots__ = ("_span", "_stream")

    def __init__(self, stream: Stream[Any, Any], span: Span) -> None:
        self._stream = stream
        self._span = span

    async def __aenter__(self) -> Stream[Any, Any]:
        try:
            return await self._stream.__aenter__()
        except BaseException as exc:
            _finish(self._span, exc, server=False)
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await self._stream.__aexit__(exc_type, exc, tb)
        except BaseException as raised:
            _finish(self._span, raised, server=False)
            raise
        _finish(self._span, exc, server=False)

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 — the stream's own attributes, unchanged
        return getattr(self._stream, name)


class TracedChannel(Channel):
    """A ``Channel`` whose every call opens a client span and sends its ``traceparent``.

    Built only by ``grpc_client.create_channel``: that helper is the one way services open channels
    (ADR-022, gated), which is what makes the coverage complete by construction rather than by
    every call site remembering.
    """

    def request(  # type: ignore[override]
        self,
        name: str,
        cardinality: Any,  # noqa: ANN401 — grpclib's Cardinality, passed through untouched
        request_type: Any,  # noqa: ANN401
        reply_type: Any,  # noqa: ANN401
        *,
        timeout: float | None = None,
        deadline: Any = None,  # noqa: ANN401 — grpclib's Deadline
        metadata: Any = None,  # noqa: ANN401 — a mapping or pairs, as grpclib accepts
    ) -> Stream[Any, Any]:
        span = _tracer().start_span(
            _span_name(name),
            kind=SpanKind.CLIENT,
            attributes={"rpc.system": "grpc", "rpc.method": name},
        )
        try:
            carrier: dict[str, str] = {}
            propagate.inject(carrier, context=trace.set_span_in_context(span))
            # The reading posture rides the same carrier: this channel is the one every service
            # calls out through, so a blind request stays blind on every hop it takes.
            stream = super().request(
                name, cardinality, request_type, reply_type,
                timeout=timeout, deadline=deadline,
                metadata=[*_metadata_pairs(metadata), *carrier.items(), *outgoing_metadata()],
            )
        except BaseException as exc:
            _finish(span, exc, server=False)
            raise
        # Stubs only ever enter the result as an async context manager (``async with
        # channel.request(...) as stream``); the wrapper yields the real stream there.
        return cast("Stream[Any, Any]", _TracedStream(stream, span))


def trace_handler(
    method: str, func: Callable[[Any], Awaitable[Any]],
) -> Callable[[Any], Awaitable[Any]]:
    """Run a server handler inside a span that continues the caller's trace.

    The parent comes from the request metadata, which grpclib has decoded onto ``stream.metadata``
    before it calls the handler. The span is CURRENT while the handler runs, so every call the
    handler makes onward — through ``create_channel`` — becomes its child.
    """

    @functools.wraps(func)
    async def traced(stream: Any) -> Any:  # noqa: ANN401 — grpclib's server stream / any reply
        parent = propagate.extract(dict(stream.metadata or {}))
        span = _tracer().start_span(
            _span_name(method),
            context=parent,
            kind=SpanKind.SERVER,
            attributes={"rpc.system": "grpc", "rpc.method": method},
        )
        with trace.use_span(span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
            try:
                result = await func(stream)
            except BaseException as exc:
                _finish(span, exc, server=True)
                raise
        _finish(span, None, server=True)
        return result

    return traced
