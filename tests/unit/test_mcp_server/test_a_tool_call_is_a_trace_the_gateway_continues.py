"""An MCP tool call is ONE server span — the SDK's — and the api-gateway request it makes continues it.

WHAT THIS DOES NOT DO: it drives the real SDK dispatcher over its in-memory JSON-RPC transport, not
the streamable-HTTP transport production serves; the span comes from the dispatcher's middleware,
which both transports go through. It builds a probe server rather than importing mcp-server's own
(importing ``mcp_server.server`` rewrites the tool registry), so it says nothing about which tools
that server registers, and it proves nothing about the gateway reading the header — the smoke leg
16t does.

## Why it exists — measured on the local stack, 2026-09-15

Tracing had never started in mcp-server, so the SDK's spans were no-ops. The first repair ALSO wrapped
every tool in a span of its own, and a live trace of one ``list_projects`` call held two SERVER spans
named ``tools/call list_projects``, one inside the other. mcp-server now relies on the SDK's span, and
this file pins that it exists, that there is exactly one, that a failing tool marks it, and that the
request a tool sends onward joins it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp_server.gateway_client import _AuthenticatedClientBase
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

_SDK_SCOPE = "mcp-python-sdk"


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter
    exporter.shutdown()


def _gateway(seen: dict[str, str]) -> _AuthenticatedClientBase:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={})

    client = _AuthenticatedClientBase(base_url="http://api-gateway:8000")
    client._client = httpx.AsyncClient(  # noqa: SLF001 — the transport is the boundary under test
        base_url="http://api-gateway:8000", transport=httpx.MockTransport(handler),
    )
    return client


async def _call(server: MCPServer, tool: str, arguments: dict[str, Any]) -> Any:  # noqa: ANN401
    # "legacy" is the initialize handshake over JSON-RPC framing — the path production's clients take
    # through the dispatcher and its middleware. The other modes dispatch in-process directly.
    async with Client(server, mode="legacy") as client:
        return await client.call_tool(tool, arguments)


def _tool_spans(exporter: InMemorySpanExporter, tool: str) -> list[ReadableSpan]:
    return [
        span for span in exporter.get_finished_spans()
        if span.kind is SpanKind.SERVER and span.name == f"tools/call {tool}"
    ]


@pytest.mark.asyncio
async def test_a_tool_call_is_one_server_span_and_the_sdk_opens_it(spans: InMemorySpanExporter) -> None:
    server = MCPServer("tracing-probe")

    @server.tool()
    async def search_code(query: str) -> str:
        return f"answer for {query}"

    result = await _call(server, "search_code", {"query": "resolver"})

    assert not result.is_error
    found = _tool_spans(spans, "search_code")
    assert len(found) == 1, [(s.name, s.instrumentation_scope and s.instrumentation_scope.name) for s in found]
    span = found[0]
    assert span.instrumentation_scope is not None and span.instrumentation_scope.name == _SDK_SCOPE
    assert span.attributes is not None and span.attributes["gen_ai.tool.name"] == "search_code"
    assert span.status.status_code is not StatusCode.ERROR


@pytest.mark.asyncio
async def test_a_second_span_around_a_tool_is_visible_to_that_count(spans: InMemorySpanExporter) -> None:
    """CONTROL: the count above must be able to see the duplicate mcp-server's first repair produced."""
    server = MCPServer("tracing-probe")
    tracer = trace.get_tracer("a-wrapper-of-our-own")

    @server.tool()
    async def search_code(query: str) -> str:
        with tracer.start_as_current_span("tools/call search_code", kind=SpanKind.SERVER):
            return f"answer for {query}"

    await _call(server, "search_code", {"query": "resolver"})

    assert len(_tool_spans(spans, "search_code")) == 2


@pytest.mark.asyncio
async def test_a_failing_tool_marks_the_sdk_span_as_an_error(spans: InMemorySpanExporter) -> None:
    server = MCPServer("tracing-probe")

    @server.tool()
    async def semantic_search(query: str) -> str:
        raise RuntimeError(f"AI Council gateway timed out (semantic-search for {query!r})")

    result = await _call(server, "semantic_search", {"query": "resolver"})

    assert result.is_error, "the tool failure did not reach the caller as an error result"
    (span,) = _tool_spans(spans, "semantic_search")
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes is not None and span.attributes["error.type"] == "tool_error"


@pytest.mark.asyncio
async def test_the_gateway_request_a_tool_makes_continues_the_sdk_span(spans: InMemorySpanExporter) -> None:
    seen: dict[str, str] = {}
    gateway = _gateway(seen)
    server = MCPServer("tracing-probe")

    @server.tool()
    async def list_projects() -> str:
        await gateway._request("GET", "/api/v1/projects", headers={"Authorization": "Bearer t"})  # noqa: SLF001
        return "ok"

    await _call(server, "list_projects", {})

    (span,) = _tool_spans(spans, "list_projects")
    assert "traceparent" in seen, "the gateway request left without the tool call's trace"
    _, trace_id, parent_id, _ = seen["traceparent"].split("-")
    context = span.context
    assert context is not None
    assert trace_id == format(context.trace_id, "032x")
    assert parent_id == format(context.span_id, "016x")


@pytest.mark.asyncio
async def test_a_request_made_outside_any_span_carries_no_invented_trace(
    spans: InMemorySpanExporter,
) -> None:
    """CONTROL: the header above must come from the span, not from the client adding one always."""
    seen: dict[str, str] = {}
    await _gateway(seen)._request("GET", "/api/v1/projects", headers={"Authorization": "Bearer t"})  # noqa: SLF001

    assert "traceparent" not in seen
    assert spans.get_finished_spans() == ()
