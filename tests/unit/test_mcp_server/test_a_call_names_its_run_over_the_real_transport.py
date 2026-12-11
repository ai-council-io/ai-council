"""Who started the client, and who named its session — carried onto the event over the REAL transport.

MCP Live counted every caller as one population, so "found nothing 56 %" described a ticket
distiller rather than the people using the product, and an unattributed call could not say
whether a bridge was missing or a spawner had forgotten to name its run (migration 024). Both
facts arrive as request headers; this drives the actual SDK app — `streamable_http_app()` with
`RequestCaptureMiddleware` — and builds the event exactly as production does: the context
provider from `mcp_server.telemetry.wrap` and the event builder from the shared middleware.

The headers a spawner sends are taken from `render_user_mcp_config` itself, not typed here, so a
renderer that stopped declaring its kind would fail this test rather than a fixture agreeing
with it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from ai_council_shared.mcp_config import (
    RUN_KIND_HEADER,
    SERVER_NAME,
    SESSION_ID_HEADER,
    SESSION_SOURCE_ABSENT,
    SESSION_SOURCE_HEADER,
    render_user_mcp_config,
)
from ai_council_shared.telemetry.mcp_middleware import _build_event
from mcp.server.mcpserver import MCPServer
from mcp_server.incoming import RequestCaptureMiddleware
from mcp_server.telemetry.context import TelemetryContextProvider
from mcp_server.telemetry.wrap import _make_context_provider
from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY

_MODERN_PROTOCOL = "2026-07-28"


def _app() -> Any:
    """The real server app with one tool that reports what its telemetry event would carry."""
    server = MCPServer("test-council", middleware=[RequestCaptureMiddleware()])
    provide = _make_context_provider(TelemetryContextProvider())

    @server.tool()
    def what_the_event_says() -> str:
        """Build this call's telemetry event the production way and report its marks."""
        event = _build_event(
            tool_name="what_the_event_says",
            ctx=provide(),
            started_at=0.0,
            duration_ms=0,
            success=True,
            error_type="",
            request_size_bytes=0,
            response_size_bytes=0,
            input_tokens=0,
            output_tokens=0,
            args_hash="",
            fingerprint={},
        )
        return json.dumps({
            "session_id": event.session_id,  # type: ignore[attr-defined]
            "session_source": event.session_source,  # type: ignore[attr-defined]
            "run_kind": event.run_kind,  # type: ignore[attr-defined]
        })

    return server.streamable_http_app()


@asynccontextmanager
async def _client() -> AsyncIterator[httpx.AsyncClient]:
    app = _app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        # Loopback WITH a port: the SDK's DNS-rebinding guard allows `127.0.0.1:*` only.
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8080",
        ) as client:
            yield client


def _tool_text(resp: httpx.Response) -> str:
    raw = resp.text
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        raw = next(
            line[len("data:"):].strip() for line in raw.splitlines() if line.startswith("data:")
        )
    return str(json.loads(raw)["result"]["content"][0]["text"])


async def _event_marks(headers: dict[str, str]) -> dict[str, str]:
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "what_the_event_says",
            "arguments": {},
            "_meta": {
                PROTOCOL_VERSION_META_KEY: _MODERN_PROTOCOL,
                CLIENT_CAPABILITIES_META_KEY: {},
            },
        },
    }
    async with _client() as client:
        resp = await client.post(
            "/mcp",
            json=body,
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "mcp-protocol-version": _MODERN_PROTOCOL,
                "mcp-method": "tools/call",
                "mcp-name": "what_the_event_says",
                **headers,
            },
        )
    assert resp.status_code == 200, resp.text
    return json.loads(_tool_text(resp))


def _spawner_headers(run_kind: Any, session_id: str = "") -> dict[str, str]:  # noqa: ANN401
    """What a spawner's rendered config would send, minus the bearer this test has no use for."""
    rendered = render_user_mcp_config("http://127.0.0.1:8080/mcp", "t", session_id, run_kind=run_kind)
    headers = dict(rendered["mcpServers"][SERVER_NAME]["headers"])
    headers.pop("Authorization")
    return headers


@pytest.mark.asyncio
class TestTheEventCarriesWhatTheCallerDeclared:
    async def test_a_job_names_its_run_and_its_kind(self) -> None:
        marks = await _event_marks(_spawner_headers("job", "ticket-distill-7"))
        assert marks == {
            "session_id": "ticket-distill-7",
            "session_source": "spawner",
            "run_kind": "job",
        }

    async def test_a_person_s_client_through_the_bridge(self) -> None:
        """The bridge's three headers, as `council-hooks mcp-bridge` sends them on every request."""
        marks = await _event_marks({
            SESSION_ID_HEADER: "0a1b",
            SESSION_SOURCE_HEADER: "hook",
            RUN_KIND_HEADER: "interactive",
        })
        assert marks == {"session_id": "0a1b", "session_source": "hook", "run_kind": "interactive"}

    async def test_a_bridge_without_its_marker_says_none_and_still_says_who_it_is(self) -> None:
        marks = await _event_marks({SESSION_SOURCE_HEADER: "none", RUN_KIND_HEADER: "interactive"})
        assert marks == {"session_id": "", "session_source": "none", "run_kind": "interactive"}

    async def test_a_spawner_that_names_no_run_still_declares_its_kind(self) -> None:
        """No session, no source header — but the kind is there, which is what names the repair."""
        marks = await _event_marks(_spawner_headers("chat"))
        assert marks == {"session_id": "", "session_source": SESSION_SOURCE_ABSENT, "run_kind": "chat"}

    async def test_a_client_that_says_nothing_is_absent_not_a_person(self) -> None:
        """The pre-bridge interactive registration, or any direct HTTP client.

        `absent` is stamped by the server, because only it can see that the header never came;
        the kind stays empty — "not declared" — and is never guessed as `interactive`.
        """
        marks = await _event_marks({})
        assert marks == {"session_id": "", "session_source": SESSION_SOURCE_ABSENT, "run_kind": ""}

    async def test_a_kind_outside_the_set_travels_as_declared(self) -> None:
        """Judged once, where it is stored (telemetry ingest), so the log there can name it."""
        marks = await _event_marks({RUN_KIND_HEADER: "nightly"})
        assert marks["run_kind"] == "nightly"
