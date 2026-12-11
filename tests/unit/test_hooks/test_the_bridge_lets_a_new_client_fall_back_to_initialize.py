"""A client of the MCP revision 2026-07-28 opens with ``server/discover`` and falls back to ``initialize`` when
the server does not know it. Over HTTP the server says so with 400, 404 or 405 — the stand's mcp-server answers
400, as it answers every request on a transport that has not shaken hands — and over stdio with JSON-RPC -32601,
"Method not found". Goose 1.61.1 and Crush 0.104.0 drop a stdio server that answers their discovery anything
else (measured 2026-12-04, HK-7.43: through the bridge both lost Council, while over HTTP both had it), so the
bridge carries the server's HTTP signal into the client's own transport.

The real bridge runs as a subprocess against ``test_mcp_bridge``'s stand-in server, made to refuse an
unshaken request with 400 as mcp-server does (``require_session``).

What it does not cover: a server that knows ``server/discover`` — its answer goes to the client as it is.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.unit.test_hooks.test_mcp_bridge import (  # noqa: F401 — recorder is the fixture both tests take
    _call,
    _run_bridge,
    recorder,
)

METHOD_NOT_FOUND = -32601
NOT_REACHED = -32001


def _discover(message_id: int) -> str:
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "goose-cli", "version": "1.61.1"}}
    return json.dumps({"jsonrpc": "2.0", "id": message_id, "method": "server/discover", "params": {"_meta": meta}})


def _initialize(message_id: int) -> str:
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "goose-cli"}}
    return json.dumps({"jsonrpc": "2.0", "id": message_id, "method": "initialize", "params": params})


def _replies(out: list[str]) -> dict[Any, dict]:
    return {message.get("id"): message for message in map(json.loads, out) if "id" in message}


def test_a_discovery_the_server_does_not_know_is_answered_as_an_unknown_method(
    recorder: Any, tmp_path: Path,  # noqa: ANN401, F811 — the imported fixture
) -> None:
    recorder.require_session = True
    (tmp_path / "markers").mkdir()
    out = _run_bridge(recorder.url, [_discover(0), _initialize(1)], marker_dir=tmp_path / "markers")
    replies = _replies(out)
    assert replies[0].get("error", {}).get("code") == METHOD_NOT_FOUND, out
    assert "server/discover" in replies[0]["error"]["message"], out
    assert "result" in replies[1], "the client's fallback, initialize, reaches Council"


def test_any_other_request_the_server_refuses_is_still_not_reached(
    recorder: Any, tmp_path: Path,  # noqa: ANN401, F811 — the imported fixture
) -> None:
    """Control: only the discovery is carried across; a refused call keeps its cause."""
    recorder.require_session = True
    (tmp_path / "markers").mkdir()
    out = _run_bridge(recorder.url, [_call(0)], marker_dir=tmp_path / "markers")
    reply = _replies(out)[0]
    assert reply.get("error", {}).get("code") == NOT_REACHED, out
    assert "HTTP Error 400" in reply["error"]["message"], out
