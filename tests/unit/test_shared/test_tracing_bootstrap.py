"""A service that starts tracing exports its spans once, under its own name, and only when allowed.

WHAT THIS DOES NOT DO: the OTLP exporter is replaced — it is the one boundary that leaves the
process — so nothing here proves a span reaches Jaeger (the smoke leg does) or that a service calls
``setup_tracing`` at all (``test_every_service_starts_tracing.py`` does). The request checks drive a
probe app built the way api-gateway is built, not api-gateway itself.

## Why it exists — measured on production, 2026-09-15

The bootstrap existed since the initial commit and had no caller; Jaeger held 3 spans after 7 hours.
It also ignored ``otel_enabled`` entirely and installed a fresh provider on every call, so wiring it
into seventeen entry points as it stood would have given the first process that called it twice a
second exporter and every span twice.

Once tracing ran on the local stack the same day, the stock FastAPI instrumentation showed two more
defects, both pinned below with a control each: Jaeger held 4 WebSocket spans carrying the session JWT
from ``?token=`` and an OAuth callback span carrying its ``code`` and ``state``; and on FastAPI 0.141
every request with a method its route does not serve was answered 500 instead of 405.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import pytest
from ai_council_shared.config import BaseServiceSettings
from ai_council_shared.telemetry import bootstrap
from fastapi import APIRouter, FastAPI, WebSocket
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.instrumentation._semconv import _OpenTelemetrySemanticConventionStability
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind
from opentelemetry.util._once import Once


class _FakeOtlpExporter(SpanExporter):
    """Stands in for ``OTLPSpanExporter``: records how it was built and what it was handed."""

    built: list[_FakeOtlpExporter] = []

    def __init__(self, *, endpoint: str, insecure: bool) -> None:
        self.endpoint = endpoint
        self.insecure = insecure
        self.spans: list[ReadableSpan] = []
        _FakeOtlpExporter.built.append(self)

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS


@pytest.fixture(autouse=True)
def _fresh_tracing_globals(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give each test an unset global provider and restore whatever was there before.

    OpenTelemetry lets a process set its provider once; resetting its two module globals is what
    the project's own test helpers do (``opentelemetry.test.globals_test.reset_trace_globals``),
    which is not installed here. The previous values are restored so a later test that already
    relies on an SDK provider keeps it.
    """
    saved_provider = trace._TRACER_PROVIDER  # noqa: SLF001
    saved_once = trace._TRACER_PROVIDER_SET_ONCE  # noqa: SLF001
    trace._TRACER_PROVIDER = None  # noqa: SLF001
    trace._TRACER_PROVIDER_SET_ONCE = Once()  # noqa: SLF001
    monkeypatch.setattr(bootstrap, "OTLPSpanExporter", _FakeOtlpExporter)
    monkeypatch.setattr(bootstrap, "_INSTALLED", {})
    _FakeOtlpExporter.built = []
    yield
    trace._TRACER_PROVIDER = saved_provider  # noqa: SLF001
    trace._TRACER_PROVIDER_SET_ONCE = saved_once  # noqa: SLF001


def _settings(**overrides: object) -> BaseServiceSettings:
    values: dict[str, object] = {
        "service_name": "svc-under-test",
        "otel_endpoint": "http://jaeger:4317",
        "otel_enabled": True,
    }
    values.update(overrides)
    return BaseServiceSettings(**values)  # type: ignore[arg-type]


def _flushed() -> list[ReadableSpan]:
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    provider.force_flush()
    return [span for exporter in _FakeOtlpExporter.built for span in exporter.spans]


def test_an_enabled_service_exports_under_its_own_name_to_its_endpoint() -> None:
    bootstrap.setup_tracing(_settings())

    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider), "no SDK provider was installed"
    assert provider.resource.attributes["service.name"] == "svc-under-test"
    assert [(e.endpoint, e.insecure) for e in _FakeOtlpExporter.built] == [("http://jaeger:4317", True)]

    trace.get_tracer("t").start_span("probe").end()
    assert [s.name for s in _flushed()] == ["probe"]


def test_a_second_call_does_not_add_a_second_exporter() -> None:
    """Every span would otherwise be exported once per call — twice as many traces, all duplicates."""
    first = bootstrap.setup_tracing(_settings())
    second = bootstrap.setup_tracing(_settings())

    assert first is second
    assert len(_FakeOtlpExporter.built) == 1
    trace.get_tracer("t").start_span("once").end()
    assert [s.name for s in _flushed()] == ["once"]


def test_a_disabled_service_installs_nothing() -> None:
    assert bootstrap.setup_tracing(_settings(otel_enabled=False)) is None

    assert not isinstance(trace.get_tracer_provider(), TracerProvider)
    assert _FakeOtlpExporter.built == []


def test_the_sample_ratio_is_the_settings_value_and_follows_the_caller() -> None:
    """ParentBased: a service continues its caller's decision, and samples only its own roots."""
    bootstrap.setup_tracing(_settings(otel_sample_ratio=0.25))

    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    description = provider.sampler.get_description()
    assert description.startswith("ParentBased"), description
    assert "0.25" in description, description


def test_the_default_sample_ratio_keeps_every_trace() -> None:
    assert BaseServiceSettings().otel_sample_ratio == 1.0


def test_an_http_request_is_a_server_span_and_probes_are_not() -> None:
    """Prometheus scrapes and container probes arrive every few seconds; tracing them would bury
    every real request in the in-memory store Jaeger keeps."""
    bootstrap.setup_tracing(_settings())
    app = FastAPI()

    @app.get("/api/v1/thing")
    async def thing() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics() -> str:
        return ""

    bootstrap.instrument_fastapi(app)
    with TestClient(app) as client:
        for path in ("/api/v1/thing", "/health/live", "/metrics"):
            assert client.get(path).status_code == 200

    servers = [s for s in _flushed() if s.kind is SpanKind.SERVER]
    assert [s.name for s in servers] == ["GET /api/v1/thing"]


#: Values standing in for credentials. Each is unique, so a leak names the one that escaped.
_CREDENTIALS = {
    "oauth code": "code-8f3a61d0",
    "oauth state": "state-2c9e04b7",
    "share token": "share-77d1b9e3",
    "session jwt": "jwt-5e0f2a4c",
    "stray path": "stray-91ac33f5",
}

_HTTP_CONVENTIONS = pytest.mark.parametrize(
    "opt_in", ["", "http/dup"], ids=["default-http-conventions", "with-stable-http-conventions"],
)


def _use_http_conventions(monkeypatch: pytest.MonkeyPatch, opt_in: str) -> None:
    """The default conventions record the URL as ``http.url`` and ``http.target``; opting in to the
    stable ones as well adds ``url.path`` and ``url.query``. The instrumentation reads the choice once
    per process, so the flag that remembers it is reset here and restored after the test."""
    monkeypatch.setenv("OTEL_SEMCONV_STABILITY_OPT_IN", opt_in)
    monkeypatch.setattr(_OpenTelemetrySemanticConventionStability, "_initialized", False)
    monkeypatch.setattr(_OpenTelemetrySemanticConventionStability, "_OTEL_SEMCONV_STABILITY_SIGNAL_MAPPING", {})


def _app_built_like_the_gateway() -> FastAPI:
    """Routers that carry their own prefix, included into the app — the shape api-gateway has (61 of its
    62 routers, 2026-09-15) and the one FastAPI 0.141 represents with ``_IncludedRouter``.

    The routes are the shapes in which a credential reaches a URL there: an OAuth callback (``code``
    and ``state`` in the query), a share link (the token IS a path segment) and the task WebSocket
    (``?token=<jwt>``, because a browser cannot set a header on a WebSocket).
    """
    forge = APIRouter(prefix="/api/v1/auth/forge")
    conversations = APIRouter(prefix="/api/v1/conversations")
    sockets = APIRouter(prefix="/api/v1/ws")

    @forge.get("/{provider}/callback")
    async def callback(provider: str, code: str = "", state: str = "") -> dict[str, str]:
        return {"provider": provider, "received": str(bool(code and state))}

    @conversations.get("/shared/{token}")
    async def shared(token: str) -> dict[str, int]:
        return {"length": len(token)}

    @sockets.websocket("/tasks/{task_id}")
    async def task_ws(websocket: WebSocket, task_id: str) -> None:
        await websocket.accept()
        await websocket.send_json({"type": "auth_ok", "task": task_id})
        await websocket.close()

    app = FastAPI()
    for router in (forge, conversations, sockets):
        app.include_router(router)
    return app


def _send_credentials_through(app: FastAPI) -> None:
    sent = _CREDENTIALS
    with TestClient(app) as client:
        callback = f"/api/v1/auth/forge/gitlab/callback?code={sent['oauth code']}&state={sent['oauth state']}"
        assert client.get(callback).status_code == 200
        assert client.get(f"/api/v1/conversations/shared/{sent['share token']}").status_code == 200
        with client.websocket_connect(f"/api/v1/ws/tasks/t-1?token={sent['session jwt']}") as ws:
            assert ws.receive_json()["type"] == "auth_ok"
        assert client.get(f"/api/v1/nothing-here/{sent['stray path']}").status_code == 404


def _escaped(spans: Sequence[ReadableSpan]) -> dict[str, list[str]]:
    """Which credential appears where. Every span name and every attribute VALUE is searched, so an
    attribute a later instrumentation version adds is searched too."""
    found: dict[str, list[str]] = {}
    for span in spans:
        places = [("name", span.name), *((key, str(value)) for key, value in (span.attributes or {}).items())]
        for label, secret in _CREDENTIALS.items():
            found_here = [f"{span.name!r} {key}" for key, value in places if secret in value]
            if found_here:
                found.setdefault(label, []).extend(found_here)
    return found


@_HTTP_CONVENTIONS
def test_no_value_a_url_carried_reaches_a_span(monkeypatch: pytest.MonkeyPatch, opt_in: str) -> None:
    """A span is named after its route, carries the template where the URL was, and nothing else of it."""
    _use_http_conventions(monkeypatch, opt_in)
    bootstrap.setup_tracing(_settings())
    app = _app_built_like_the_gateway()
    bootstrap.instrument_fastapi(app)

    _send_credentials_through(app)

    spans = _flushed()
    assert _escaped(spans) == {}
    servers = {s.name: s.attributes or {} for s in spans if s.kind is SpanKind.SERVER}
    assert sorted(servers) == [
        "GET",
        "GET /api/v1/auth/forge/{provider}/callback",
        "GET /api/v1/conversations/shared/{token}",
        "WEBSOCKET /api/v1/ws/tasks/{task_id}",
    ]
    callback = servers["GET /api/v1/auth/forge/{provider}/callback"]
    assert callback["http.route"] == "/api/v1/auth/forge/{provider}/callback"
    assert callback["http.target"] == "/api/v1/auth/forge/{provider}/callback"
    assert callback["http.url"] == "http://testserver/api/v1/auth/forge/{provider}/callback"
    assert servers["WEBSOCKET /api/v1/ws/tasks/{task_id}"]["http.url"] == "ws://testserver/api/v1/ws/tasks/{task_id}"
    assert servers["GET"]["http.target"] == bootstrap.UNMATCHED_ROUTE


@_HTTP_CONVENTIONS
def test_the_stock_instrumentation_records_every_one_of_them(monkeypatch: pytest.MonkeyPatch, opt_in: str) -> None:
    """CONTROL: the input above must be one on which a span can leak, under both conventions."""
    _use_http_conventions(monkeypatch, opt_in)
    bootstrap.setup_tracing(_settings())
    app = _app_built_like_the_gateway()
    FastAPIInstrumentor.instrument_app(app, excluded_urls=bootstrap.EXCLUDED_URLS)

    _send_credentials_through(app)

    spans = _flushed()
    assert sorted(_escaped(spans)) == sorted(_CREDENTIALS)
    stable_attributes = any("url.path" in (s.attributes or {}) for s in spans)
    assert stable_attributes is (opt_in == "http/dup"), "the conventions switch did not take effect"


def test_a_method_the_route_does_not_serve_is_still_answered_405() -> None:
    bootstrap.setup_tracing(_settings())
    app = _app_built_like_the_gateway()
    bootstrap.instrument_fastapi(app)

    response = TestClient(app, raise_server_exceptions=False).post("/api/v1/conversations/shared/x")

    assert response.status_code == 405
    (server,) = [s for s in _flushed() if s.kind is SpanKind.SERVER]
    assert server.name == "POST /api/v1/conversations/shared/{token}"


def test_the_stock_instrumentation_answers_it_500() -> None:
    """CONTROL, and one reason ``instrument_fastapi`` does not use ``FastAPIInstrumentor``: on this app
    shape version 0.60b1 (the locked one) reads ``.path`` off FastAPI 0.141's ``_IncludedRouter``, which
    has none, and raises. Measured the same day on 0.65b0: it answers 405 there, so this goes red on that
    upgrade — the moment to reconsider. The other reason, URL values in spans, was still there on 0.65b0.
    """
    bootstrap.setup_tracing(_settings())
    app = _app_built_like_the_gateway()
    FastAPIInstrumentor.instrument_app(app, excluded_urls=bootstrap.EXCLUDED_URLS)

    response = TestClient(app, raise_server_exceptions=False).post("/api/v1/conversations/shared/x")

    assert response.status_code == 500
