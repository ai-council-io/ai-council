"""After 30 minutes of silence a session must still find the branch ITS tree reported.

## The defect, measured on production 2026-09-17 (read-only)

`SessionBoundaryDetector` closes a session after `heartbeat_timeout` of silence and, when the
same client calls again, opens a NEW telemetry session named `<id>-resumed-N`. That rename is a
telemetry decision — it keeps `agent_session` rows bounded by real pauses — and it was leaking
into a different question: which branch the caller's working tree is on. The knowledge tools
asked the gateway for the branch of the RENAMED id, which no hook ever reported under, so the
session lookup always missed and fell through to the per-project bucket — where two checkouts on
different branches made every write a refusal:

    mcp_tool_call rows under `<uuid>-resumed-N`   32 calls   18 refused "Two different branches"
    mcp_tool_call rows under the real uuid         49 calls    0 refused

## What this drives

The real server app (the SDK's streamable-HTTP app with `RequestCaptureMiddleware`), the real
telemetry wrapping (`wrap_all_tools`) around the real `list_knowledge` tool, a real
`SessionBoundaryDetector` whose timeout is zero, and the real gateway client — only its HTTP
transport is replaced, so what is asserted is the query string that would reach api-gateway.

The telemetry side is asserted too, and it is the CONTROL: if the detector had not renamed the
session, the gateway seeing the root id would prove nothing.

A subprocess, because importing `mcp_server.server` applies the active tool profile and deletes
tools from the registry (knowledge/note/7036fb8422fa4f90863fdec24991028e).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from typing import Any

import pytest

_DRIVER = textwrap.dedent(
    """
    import asyncio, json
    from datetime import timedelta

    import httpx

    import mcp_server.client as client_module
    import mcp_server.server as server
    from ai_council_shared.mcp_config import SESSION_ID_HEADER, SESSION_SOURCE_HEADER, TREE_HEADER
    from mcp_server.gateway_client import AsyncHTTPClient
    from mcp_server.telemetry.context import TelemetryContextProvider
    from mcp_server.telemetry.session import SessionBoundaryDetector
    from mcp_server.telemetry.wrap import wrap_all_tools
    from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY

    PID = "11111111-2222-3333-4444-555555555555"
    ROOT = "8d1f3c2a-0000-4000-8000-00000000c0de"
    TREE = "0123456789abcdef"

    branch_asks = []

    def gateway(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/auth/whoami"):
            return httpx.Response(200, json={
                "user_id": "u-1", "user_email": "dev@example.test", "company_id": "c-1",
            })
        if path.endswith("/session-branch"):
            branch_asks.append(dict(request.url.params))
            return httpx.Response(200, json={
                "branch": "feat/own-tree", "observed_at": 1, "age_seconds": 5,
                "source": "session", "candidates": ["feat/own-tree"],
            })
        if path.endswith("/knowledge"):
            return httpx.Response(200, json={"entries": [], "total": 0, "has_more": False})
        if path.endswith("/session-projects"):
            return httpx.Response(200, json={"projects": [PID], "source": "session"})
        if path.endswith("/projects"):
            return httpx.Response(200, json={"projects": [{"id": PID, "name": "big-crm"}]})
        return httpx.Response(599, json={"unexpected": path})

    gw = AsyncHTTPClient(base_url="http://gateway.test")
    gw._client = httpx.AsyncClient(
        base_url="http://gateway.test", transport=httpx.MockTransport(gateway),
    )
    client_module._client = gw

    class Recorder:
        def __init__(self):
            self.events = []

        def enqueue(self, event):
            self.events.append(event)

    recorder = Recorder()
    detector = SessionBoundaryDetector(None, heartbeat_timeout=timedelta(0))
    wrap_all_tools(
        server.mcp,
        context_provider=TelemetryContextProvider(),
        dispatcher=recorder,
        session_detector=detector,
    )
    # The production bootstrap, not the wrapper function: calling it directly would keep passing
    # on a server.py that had stopped calling it.
    server._bootstrap_project_scope()

    async def call(client, arguments=None):
        body = {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {
                "name": "list_knowledge",
                "arguments": {"project": PID} if arguments is None else arguments,
                "_meta": {PROTOCOL_VERSION_META_KEY: "2026-07-28", CLIENT_CAPABILITIES_META_KEY: {}},
            },
        }
        resp = await client.post("/mcp", json=body, headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "mcp-method": "tools/call",
            "mcp-name": "list_knowledge",
            "mcp-protocol-version": "2026-07-28",
            "Authorization": "Bearer aic_test",
            SESSION_ID_HEADER: ROOT,
            SESSION_SOURCE_HEADER: "hook",
            TREE_HEADER: TREE,
        })
        return resp

    async def main():
        app = server.mcp.streamable_http_app()
        statuses = []
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8080") as client:
                statuses.append((await call(client)).status_code)
                # Silence longer than the timeout (zero): the next call reopens the session.
                await detector.force_scan()
                statuses.append((await call(client)).status_code)
                unnamed = await call(client, arguments={})
                statuses.append(unnamed.status_code)
        return {
            "statuses": statuses,
            "unnamed_answer": unnamed.text,
            "event_projects": [
                e.project_id for e in recorder.events if e.tool_name == "list_knowledge"
            ],
            "branch_asks": branch_asks,
            "telemetry_session_ids": [
                e.session_id for e in recorder.events if e.tool_name == "list_knowledge"
            ],
            "root": ROOT,
            "tree": TREE,
        }

    print("RESULT " + json.dumps(asyncio.run(main())))
    """,
)


def _run_driver() -> dict[str, Any]:
    env = dict(os.environ)
    env["AI_COUNCIL_MCP_TOOL_PROFILE"] = "all"
    env["AI_COUNCIL_TELEMETRY_ENABLED"] = "false"
    proc = subprocess.run(  # noqa: S603 — our own interpreter running our own driver
        [sys.executable, "-c", _DRIVER],
        capture_output=True, text=True, env=env, timeout=180, check=False,
    )
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
    if line is None:
        pytest.fail(
            "driver produced no RESULT line.\n"
            f"exit={proc.returncode}\nstdout:\n{proc.stdout[-3000:]}\n"
            f"stderr:\n{proc.stderr[-3000:]}",
        )
    return json.loads(line[len("RESULT "):])


@pytest.fixture(scope="module")
def driven() -> dict[str, Any]:
    return _run_driver()


def test_every_call_was_served(driven: dict[str, Any]) -> None:
    assert driven["statuses"] == [200, 200, 200], driven


def test_telemetry_did_rename_the_resumed_session(driven: dict[str, Any]) -> None:
    """The control. Without the rename the assertion below would pass on the broken code."""
    root = driven["root"]
    assert driven["telemetry_session_ids"][:2] == [root, f"{root}-resumed-1"], (
        "the detector did not open a resumed telemetry session, so this file no longer "
        "reproduces the production shape and the next test proves nothing"
    )


def test_the_branch_is_asked_for_the_session_the_caller_named(driven: dict[str, Any]) -> None:
    root = driven["root"]
    asked = [ask.get("session_id") for ask in driven["branch_asks"]]
    assert asked[:2] == [root, root], (
        f"the gateway was asked about {asked}. A `-resumed-N` id is a telemetry row name: no "
        "hook ever reports a branch under it, so the session lookup misses and the write falls "
        "through to the per-project bucket, where a second checkout turns it into a refusal "
        "(production 2026-09-17: 18 of 32 calls under such ids refused, 0 of 49 under real ones)"
    )


def test_the_tree_the_bridge_named_travels_with_the_question(driven: dict[str, Any]) -> None:
    """The session bridge names the tree the client started in; the gateway needs it to find the
    branch of THAT tree when the session itself has not reported one yet."""
    trees = [ask.get("tree") for ask in driven["branch_asks"]]
    assert trees[:2] == [driven["tree"], driven["tree"]], trees


def test_a_call_without_a_project_says_which_project_it_used(driven: dict[str, Any]) -> None:
    """Through the production bootstrap: the scope wraps the telemetry chain, so the answer carries
    the notice AND the event carries the project — the ordering is the property."""
    answer = str(driven["unnamed_answer"])
    assert "project_derived" in answer and "big-crm" in answer, answer[-600:]
    assert driven["event_projects"] == ["11111111-2222-3333-4444-555555555555"] * 3, (
        "every call's telemetry event names the project it resolved — named twice, derived once"
    )


def test_main_scopes_the_project_outside_the_telemetry_wrap() -> None:
    """The driver above calls the bootstraps in the right order itself; `main()` must too.

    Wrapped the other way round, the scope is reset before the telemetry event is built, and every
    event goes back to an empty `project_id` with nothing failing.
    """
    import ast
    from pathlib import Path

    server = Path(__file__).resolve().parents[3] / "services/mcp-server/src/mcp_server/server.py"
    main = next(
        node for node in ast.walk(ast.parse(server.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    calls = [
        stmt.value.func.id for stmt in main.body
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
        and isinstance(stmt.value.func, ast.Name)
    ]
    assert "_bootstrap_telemetry" in calls and "_bootstrap_project_scope" in calls, calls
    assert calls.index("_bootstrap_telemetry") < calls.index("_bootstrap_project_scope") < calls.index(
        "_init_mode_manager",
    ), calls
