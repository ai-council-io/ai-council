"""Tracing bootstrap: one tracer provider per process, exporting to Jaeger over OTLP.

WHAT THIS DOES NOT DO:

* It creates no spans of its own. They come from the places a request crosses a boundary:
  ``ai_council_shared.rpc_tracing`` (both sides of every gRPC call), :func:`instrument_fastapi`
  (every HTTP request and WebSocket a service serves), Temporal's ``TracingInterceptor`` (workflow
  starts and activities) and, in mcp-server, the MCP SDK's own middleware (every MCP request).
* It records no request URL. A server span is named after the route the request matched
  (``GET /api/v1/conversations/shared/{token}``), carries that template where the URL would be, and
  no query string, so the ids a request named are not in the trace: find the request by its time in
  the service's access log. A request no route matched is recorded without a path. Exception
  messages are not scrubbed; they carry what a log line would.
* A router included with ``include_router(prefix=...)`` is named without that prefix: FastAPI 0.141
  keeps it outside the route. No router here is included that way (api-gateway: 0 of 62, 2026-09-15).
* Sampling is decided where a trace STARTS. The sampler is ``ParentBased``: a service continues
  whatever its caller decided and applies its own ratio only to requests that arrive with no trace.
  A ratio lowered on graph-service alone therefore thins nothing that api-gateway started.
* Spans leave the process in batches from memory. A process killed with SIGKILL loses the batch it
  had not sent yet; the SDK flushes on a normal exit, not on a kill.
* It configures no logging. The structlog setup that used to live here had no caller either, and was
  removed rather than switched on for seventeen services as a side effect of tracing.

## Why it looks like this — measured 2026-09-15

``setup_telemetry()`` had had no caller since the initial commit, and Jaeger's OTLP receiver on
production had accepted 3 spans in 7 hours. That function also ignored ``otel_enabled`` and
installed a new provider on every call, so wiring it in as it stood would have exported every span
once per call.

Once spans flowed on the local stack, two more defects showed, both in the stock
``FastAPIInstrumentor`` 0.60b1 (the version locked here), which this module therefore does not use.
Version 0.65b0 no longer raises on the partial match below, and still records URL values:

* It records the URL with its query string and redacts only cloud-signature parameters. Jaeger held
  4 WebSocket spans carrying the session JWT from ``?token=`` and an OAuth callback span carrying its
  ``code`` and ``state``, and Jaeger's UI has no authentication of its own.
* It finds the route by reading ``.path`` off each entry of ``app.routes``, where FastAPI 0.141 puts
  an ``_IncludedRouter`` that has none (62 of api-gateway's 67 entries). A route that matched was
  named by the concrete path (``/api/v1/ws/tasks/2ce67dd6-…``), and one that matched only partly raised
  ``AttributeError`` inside the middleware: a request with a method its route does not serve was
  answered 500 instead of 405 (``PUT /api/v1/auth/forge/gitlab/connection-health``,
  ``DELETE /api/v1/projects``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import FastAPI
    from opentelemetry.trace import Span
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from ai_council_shared.config import BaseServiceSettings

logger = logging.getLogger(__name__)

#: Paths that are never traced. Prometheus scrapes ``/metrics`` and the container runtime polls
#: ``/health/*`` every few seconds; traced, they would fill Jaeger's in-memory store (bounded at
#: 100 000 traces in 2.20) with probes and push the real requests out of it.
EXCLUDED_URLS = "/metrics,/health/.*"

#: What a request's path is recorded as when it matched no route. The path itself is not recorded:
#: one that matched nothing can hold anything the client typed into it.
UNMATCHED_ROUTE = "<unmatched route>"

#: The methods a span name may carry. Any other is named ``HTTP``: the method is whatever the client
#: sent, and Jaeger lists operations by span name.
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"})

#: The provider this process installed. A process has one; the dict only makes it replaceable in
#: tests without a ``global`` statement.
_INSTALLED: dict[str, TracerProvider] = {}


def setup_tracing(settings: BaseServiceSettings) -> TracerProvider | None:
    """Install this process's tracer provider, once, and return it.

    Returns ``None`` when ``otel_enabled`` is false: nothing is installed, and every span the
    instrumentation opens stays OpenTelemetry's no-op. A second call returns the provider the first
    one installed, whatever settings it is given — a second exporter would send every span twice.

    Call it from the process entry point (``main()``), not from an app factory: a factory is built
    by every test that exercises the app, and each would install an exporter aimed at a collector
    that is not there.
    """
    if not settings.otel_enabled:
        logger.info("Tracing is off for %s (otel_enabled=false)", settings.service_name)
        return None
    installed = _INSTALLED.get("provider")
    if installed is not None:
        return installed
    provider = TracerProvider(
        resource=Resource.create({"service.name": settings.service_name}),
        sampler=ParentBased(TraceIdRatioBased(settings.otel_sample_ratio)),
    )
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_endpoint, insecure=True)),
    )
    trace.set_tracer_provider(provider)
    _INSTALLED["provider"] = provider
    logger.info(
        "Tracing %s to %s (sample ratio %s)",
        settings.service_name, settings.otel_endpoint, settings.otel_sample_ratio,
    )
    return provider


def instrument_fastapi(app: FastAPI) -> None:
    """Open a server span for every request and WebSocket the app serves, except metrics and probes.

    The span is named after the route the request matched and keeps no value from its URL
    (:class:`_DescribeTheSpanByItsRoute`). The internal spans the instrumentation would open for each
    ASGI ``receive`` and ``send`` are not opened: nothing a cross-service trace is read for is in
    them, and they would triple what Jaeger keeps per request.

    Safe to call from an app factory: it adds middleware to THIS app and touches no global state.
    The spans resolve the tracer provider when a request arrives, so an app built before
    :func:`setup_tracing` runs is traced once it has. Call it after the app's other middleware is
    added, so that the server span encloses it.
    """
    # Imported here, not at module level: mcp-server imports this package and serves no app through it.
    from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware  # noqa: PLC0415
    from opentelemetry.util.http import parse_excluded_urls  # noqa: PLC0415

    # Starlette runs the middleware added LAST outermost, so this one runs inside the span opened next.
    app.add_middleware(_DescribeTheSpanByItsRoute)
    app.add_middleware(
        OpenTelemetryMiddleware,
        excluded_urls=parse_excluded_urls(EXCLUDED_URLS),
        default_span_details=_before_routing,
        exclude_spans=["receive", "send"],
    )


def _request_kind(scope: Mapping[str, Any]) -> str:
    if scope.get("type") == "websocket":
        return "WEBSOCKET"
    method = str(scope.get("method", "")).upper()
    return method if method in _METHODS else "HTTP"


def _before_routing(scope: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The span's name while the route is not known yet: the request's kind, and never its path."""
    return _request_kind(scope), {}


class _DescribeTheSpanByItsRoute:
    """ASGI middleware that names the server span after its route and overwrites the URL it recorded.

    It runs inside ``OpenTelemetryMiddleware``, where that span is current. The route is known only
    after routing, and an HTTP request's span ends with the last body its response sends, so the span
    is described at the response's FIRST message — or on the way out, for a request that raised before
    sending one.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        span = trace.get_current_span()
        described = False

        async def send_described(message: Message) -> None:
            nonlocal described
            if not described:
                described = True
                _describe_by_route(span, scope)
            await send(message)

        try:
            await self.app(scope, receive, send_described)
        finally:
            if not described:
                _describe_by_route(span, scope)


def _describe_by_route(span: Span, scope: Mapping[str, Any]) -> None:
    """Name the span after the route template the request matched, and put the template where the URL was.

    A URL is the one place a credential arrives that no header rule reaches: the task WebSocket takes
    its JWT as ``?token=`` because a browser cannot set a header on a WebSocket, an OAuth callback gets
    ``code`` and ``state``, and a share link IS its token. Deciding per parameter which value is secret
    would be a list somebody has to remember, so no value from the URL is kept.

    An attribute can be overwritten but not removed: ``http.target`` and ``url.path`` become the
    template, ``http.url`` and ``url.full`` keep their scheme and host around it, ``url.query`` becomes
    empty. The keys are those of both generations of the HTTP semantic conventions; one a later
    instrumentation version adds is caught by the test that searches every attribute VALUE for a
    credential.
    """
    recorded = getattr(span, "attributes", None)
    if not span.is_recording() or recorded is None:
        return
    template = getattr(scope.get("route"), "path_format", None)
    matched = isinstance(template, str)
    if matched:
        span.update_name(f"{_request_kind(scope)} {template}")
        span.set_attribute("http.route", template)
    for key in ("http.target", "url.path"):
        if key in recorded:
            span.set_attribute(key, template if matched else UNMATCHED_ROUTE)
    for key in ("http.url", "url.full"):
        value = recorded.get(key)
        if isinstance(value, str):
            parts = urlsplit(value)
            span.set_attribute(key, urlunsplit((parts.scheme, parts.netloc, template if matched else "", "", "")))
    if "url.query" in recorded:
        span.set_attribute("url.query", "")
