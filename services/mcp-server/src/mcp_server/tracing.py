"""Tracing in mcp-server: the MCP SDK opens the spans; this module only names the service.

WHAT THIS DOES NOT DO:

* It opens no span of its own. mcp 2.0's ``OpenTelemetryMiddleware`` — first in every server's
  middleware list by default — opens a SERVER span per inbound message (``tools/call <tool>``,
  ``tools/list``, ``initialize``), continues a W3C context carried in the request's ``_meta``, and
  marks the span ERROR when a handler raises or a tool returns ``isError``. What mcp-server adds is
  the tracer provider those spans need (``server._bootstrap_tracing``); without one they are no-ops,
  which is how mcp-server ran until 2026-09-15. The SDK calls that middleware provisional until v2
  final, so a release that renames or drops it takes these spans with it —
  ``test_a_tool_call_is_a_trace_the_gateway_continues.py`` is what notices.
* A tool's exception reaches the span only as ``error.type=tool_error``: FastMCP turns the exception
  into an error result before the middleware sees it, so its class and message are in the log and the
  telemetry record, not in the trace.
* A request a tool makes joins the trace only through a client that propagates it: ``gateway_client``
  injects ``traceparent``; a service a tool reaches any other way starts a trace of its own.

## Why there is no wrapper here — measured on the local stack, 2026-09-15

The first cut wrapped every tool in a span of its own. The live trace of one ``list_projects`` call
then held two SERVER spans named ``tools/call list_projects``, one inside the other: the SDK's
(``otel.scope.name=mcp-python-sdk``) and ours. The wrapper was deleted rather than renamed — a second
span per call would only have restated the first.
"""

from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class McpServerSettings(BaseServiceSettings):
    """mcp-server has no settings object of its own; this names the service when the env does not.

    Everything tracing reads — ``otel_enabled``, ``otel_endpoint``, ``otel_sample_ratio`` — comes
    from the shared ``AI_COUNCIL_`` names, like every service whose prefix is the shared one.
    """

    service_name: str = "mcp-server"
