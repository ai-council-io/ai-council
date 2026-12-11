"""A call from one service to another is ONE trace, however the call ends.

WHAT THIS DOES NOT DO: both ends run in one process over loopback, so it proves the wiring inside
the two helpers every service goes through — ``create_channel`` and ``serve_grpc`` — and nothing
about whether a given service calls them (``test_every_service_starts_tracing.py``) or whether the
spans reach Jaeger (the smoke leg). Streaming RPCs travel the same ``Channel.request`` path and are
not driven separately here.

## Why it exists — measured on production, 2026-09-15

``setup_telemetry()`` had had no caller since the initial commit, and Jaeger's OTLP receiver had
accepted 3 spans in 7 hours. A semantic search that spent 80 s inside graph-service could be timed
at the gateway and nowhere else: the question "which hop is slow" had no instrument.

The transport-failure case is the one a span-per-event design would lose. grpclib emits
``RecvTrailingMetadata`` only when an answer arrives, so a call that times out or is refused never
closes a span opened on ``SendRequest`` — exactly the calls an operator most needs to see.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from ai_council_shared.grpc_client import create_channel
from ai_council_shared.grpc_server import serve_grpc
from grpclib import GRPCError
from grpclib.const import Cardinality, Handler
from grpclib.const import Status as GRPCStatus
from grpclib.health.v1.health_grpc import HealthStub
from grpclib.health.v1.health_pb2 import HealthCheckRequest, HealthCheckResponse
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from tests.free_port import free_port

_METHOD = "/grpc.health.v1.Health/Check"
_SPAN_NAME = "grpc.health.v1.Health/Check"


class _StoreDownError(Exception):
    """A failure the service's exception mapper knows how to explain."""


class _Probe:
    """A service whose answer is chosen by the request, so each outcome is one call away.

    It speaks the health-check messages only so the client can be grpclib's own stub; the handler
    is ours, and it ends every failure by RAISING — the shape betterproto servicers have.
    """

    async def _check(self, stream: Any) -> None:  # noqa: ANN401 — grpclib's server stream
        request = await stream.recv_message()
        if request.service == "missing":
            raise GRPCError(GRPCStatus.NOT_FOUND, "no such service")
        if request.service == "boom":
            raise ValueError("the handler itself broke")
        if request.service == "store-down":
            raise _StoreDownError("connection refused")
        await stream.send_message(HealthCheckResponse(status=HealthCheckResponse.SERVING))

    def __mapping__(self) -> dict[str, Handler]:
        return {
            _METHOD: Handler(self._check, Cardinality.UNARY_UNARY, HealthCheckRequest, HealthCheckResponse),
        }


def _mapper(exc: BaseException) -> GRPCError | None:
    if isinstance(exc, _StoreDownError):
        return GRPCError(GRPCStatus.UNAVAILABLE, f"store down: {exc}")
    return None


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """Every span ended during the test, read from the GLOBAL provider the helpers use.

    The provider is process-wide and can be set once, so an SDK provider left by an earlier test is
    reused rather than replaced; the exporter is shut down afterwards and then records nothing.
    """
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter
    exporter.shutdown()


@contextlib.asynccontextmanager
async def _serving(*, exception_mapper: Any = None) -> AsyncIterator[int]:  # noqa: ANN401
    port = free_port()
    task = asyncio.create_task(
        serve_grpc([_Probe()], host="127.0.0.1", port=port, exception_mapper=exception_mapper),
    )
    for _ in range(100):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.02)
            continue
        writer.close()
        break
    try:
        yield port
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _call(port: int, service: str) -> None:
    channel = create_channel(f"127.0.0.1:{port}")
    try:
        await HealthStub(channel).Check(HealthCheckRequest(service=service), timeout=5)
    finally:
        channel.close()


def _one(exporter: InMemorySpanExporter, kind: SpanKind) -> ReadableSpan:
    finished = exporter.get_finished_spans()
    found = [s for s in finished if s.kind is kind]
    assert len(found) == 1, f"expected one {kind.name} span, got {[(s.name, s.kind.name) for s in finished]}"
    return found[0]


@pytest.mark.asyncio
async def test_the_server_span_is_a_child_of_the_client_span_under_the_caller(
    spans: InMemorySpanExporter,
) -> None:
    async with _serving() as port:
        with trace.get_tracer("test").start_as_current_span("caller") as caller:
            await _call(port, "")

    client, server = _one(spans, SpanKind.CLIENT), _one(spans, SpanKind.SERVER)
    client_ctx, server_ctx, caller_ctx = client.context, server.context, caller.get_span_context()
    assert client_ctx is not None and server_ctx is not None
    assert client.name == server.name == _SPAN_NAME
    assert client.parent is not None and client.parent.span_id == caller_ctx.span_id
    assert server.parent is not None and server.parent.span_id == client_ctx.span_id, (
        "the server did not continue the client's trace — traceparent was not carried in metadata"
    )
    assert server_ctx.trace_id == caller_ctx.trace_id
    assert client.attributes is not None and client.attributes["rpc.grpc.status_code"] == 0
    assert client.status.status_code is not StatusCode.ERROR


@pytest.mark.asyncio
async def test_a_caller_fault_status_is_an_error_for_the_client_and_not_for_the_server(
    spans: InMemorySpanExporter,
) -> None:
    """OpenTelemetry's gRPC conventions: NOT_FOUND is the CALLER's problem, so only its span is red."""
    async with _serving() as port:
        with pytest.raises(GRPCError):
            await _call(port, "missing")

    client, server = _one(spans, SpanKind.CLIENT), _one(spans, SpanKind.SERVER)
    for span in (client, server):
        assert span.attributes is not None and span.attributes["rpc.grpc.status_code"] == GRPCStatus.NOT_FOUND.value
    assert client.status.status_code is StatusCode.ERROR
    assert server.status.status_code is not StatusCode.ERROR


@pytest.mark.asyncio
async def test_a_broken_handler_is_an_error_on_both_sides_with_its_cause(
    spans: InMemorySpanExporter,
) -> None:
    async with _serving() as port:
        with pytest.raises(GRPCError):
            await _call(port, "boom")

    client, server = _one(spans, SpanKind.CLIENT), _one(spans, SpanKind.SERVER)
    assert client.status.status_code is StatusCode.ERROR
    assert server.status.status_code is StatusCode.ERROR
    assert server.attributes is not None and server.attributes["rpc.grpc.status_code"] == GRPCStatus.UNKNOWN.value
    assert any(
        e.name == "exception" and e.attributes and e.attributes.get("exception.type") == "ValueError"
        for e in server.events
    ), "the server span must carry the exception that broke the handler"


@pytest.mark.asyncio
async def test_the_server_span_reports_the_status_the_exception_mapper_chose(
    spans: InMemorySpanExporter,
) -> None:
    """Tracing wraps OUTSIDE the mapper: a span inside it would record UNKNOWN for a known cause."""
    async with _serving(exception_mapper=_mapper) as port:
        with pytest.raises(GRPCError):
            await _call(port, "store-down")

    server = _one(spans, SpanKind.SERVER)
    assert server.attributes is not None and server.attributes["rpc.grpc.status_code"] == GRPCStatus.UNAVAILABLE.value
    assert server.status.status_code is StatusCode.ERROR


@pytest.mark.asyncio
async def test_a_call_that_never_reaches_a_server_still_ends_its_span(
    spans: InMemorySpanExporter,
) -> None:
    port = free_port()  # nothing listens here
    with pytest.raises(OSError):
        await _call(port, "")

    client = _one(spans, SpanKind.CLIENT)
    assert client.status.status_code is StatusCode.ERROR
    assert any(e.name == "exception" for e in client.events)
