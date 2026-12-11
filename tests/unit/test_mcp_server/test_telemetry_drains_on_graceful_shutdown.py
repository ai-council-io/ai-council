"""The telemetry drain must be reachable on a graceful stop (audit AF-190).

Why this file exists at all: the drain used to hang on ``atexit`` only, and
``atexit`` does not run on SIGTERM — which is what ``docker stop`` sends. So the
``ingest_gap`` ledger, whose entire job is to report that events were lost, was
itself discarded on every ordinary container restart. Measured 2026-08-26 with
controls (uvicorn+SIGTERM: no; uvicorn+SIGINT: yes; bare process+SIGTERM: no).

Why a SUBPROCESS: importing ``mcp_server.server`` is not a read. It runs
``apply_profile()`` at import time, which calls ``remove_tool()`` for everything
the active profile excludes — so an in-process import both measures a filtered
server and leaves that crippled server behind for every later test in the same
pytest session. The registry-reading tooling in this repository takes the same
precaution.

The seam driven here is the real one: the app built by the real ``MCPServer``
instance, exercised through the ASGI lifespan protocol that uvicorn itself runs
on a graceful stop. Nothing about the drain is faked except the drain's own
target, which is what the assertion is about.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

_DRIVER = textwrap.dedent(
    """
    import ast, asyncio, json, sys

    import mcp_server.server as server
    import mcp_server.telemetry as telemetry

    calls = []

    async def _fake_shutdown():
        calls.append("drained")

    telemetry.shutdown = _fake_shutdown

    async def main():
        app = server.mcp.streamable_http_app()
        inbox = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
        after_startup = {"seen": None}
        sent = []

        async def receive():
            msg = inbox.pop(0)
            if msg["type"] == "lifespan.shutdown":
                # CONTROL: read the counter at the moment startup is complete and
                # shutdown has not been asked for yet. A drain that ran here would
                # be a drain on startup, which is a different defect wearing the
                # same green.
                after_startup["seen"] = len(calls)
            return msg

        async def send(message):
            sent.append(message["type"])

        await app({"type": "lifespan"}, receive, send)
        return {
            "drains_total": len(calls),
            "drains_after_startup_before_shutdown": after_startup["seen"],
            "lifespan_messages": sent,
            "has_lifespan_kwarg": server.mcp._mcp_server.lifespan is not None
            if hasattr(server.mcp, "_mcp_server")
            else None,
            # NOT `"atexit" in source`: this module's own docstrings explain the
            # atexit fallback at length, so a substring check stays GREEN after the
            # call is deleted. Measured — mutation M3 passed exactly that way.
            # Read the call, not the prose.
            "atexit_register_calls": sum(
                1
                for node in ast.walk(ast.parse(open(server.__file__).read()))
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "register"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "atexit"
            ),
        }

    print("RESULT " + json.dumps(asyncio.run(main())))
    """,
)


def _run_driver() -> dict[str, object]:
    env = dict(os.environ)
    env["AI_COUNCIL_MCP_TOOL_PROFILE"] = "all"
    env["AI_COUNCIL_TELEMETRY_ENABLED"] = "false"
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _DRIVER],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )
    line = next(
        (ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")),
        None,
    )
    if line is None:
        pytest.fail(
            "driver produced no RESULT line.\n"
            f"exit={proc.returncode}\nstdout:\n{proc.stdout[-3000:]}\n"
            f"stderr:\n{proc.stderr[-3000:]}",
        )
    return json.loads(line[len("RESULT ") :])


@pytest.fixture(scope="module")
def driver_result() -> dict[str, object]:
    return _run_driver()


def test_the_lifespan_shutdown_drains_telemetry(driver_result: dict[str, object]) -> None:
    """A graceful stop must reach the drain — this is the whole of AF-190."""
    assert driver_result["drains_total"] == 1, (
        "the ASGI lifespan shutdown did not reach telemetry.shutdown(); on the HTTP "
        "transports this is the ONLY path SIGTERM can travel, so a gap ledger held "
        "in memory dies on every docker stop"
    )


def test_the_drain_does_not_run_on_startup(driver_result: dict[str, object]) -> None:
    """Control: a drain during startup would pass the test above for a wrong reason."""
    assert driver_result["drains_after_startup_before_shutdown"] == 0, (
        "telemetry was drained during lifespan STARTUP; the assertion above would "
        "then be green while shutdown remained unreachable"
    )


def test_the_lifespan_protocol_completed(driver_result: dict[str, object]) -> None:
    """Control: the app must have accepted both halves, or nothing was exercised."""
    assert driver_result["lifespan_messages"] == [
        "lifespan.startup.complete",
        "lifespan.shutdown.complete",
    ], driver_result["lifespan_messages"]


def test_atexit_remains_for_stdio(driver_result: dict[str, object]) -> None:
    """stdio has no ASGI lifespan, so the atexit fallback may not be deleted."""
    assert driver_result["atexit_register_calls"] == 1, (
        "atexit.register is no longer CALLED in server.py; stdio transport has no "
        "ASGI lifespan, so it would then have no drain at all"
    )
