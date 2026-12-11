"""The tool-contract leg (16d) reads what a client reads, and reddens exactly what broke.

The leg asks a RUNNING mcp-server's `tools/list` the questions the unit gate asks a server it builds
itself (ADR-140): does every description fit what Claude Code delivers, does every parameter carry
its documentation in the schema. Here it runs — the real file, `source`d under the smoke's own
`set -euo pipefail` — against a stub that speaks the MCP handshake and serves THE REAL SERVER'S OWN
LISTING, read off the real start-up passes by `tests/unit/test_mcp_server/mcp_roster.py`. A listing
written by hand here would be this file's belief about the server; the producer's is the server.

Each scenario breaks one thing, and asserts both that its marker fails and that its neighbours do
not — red from an adjacent guard reads identically:

    served as the server publishes it         three PASS                           the control
    one description one unit past the cap     FAIL tool-contract[descriptions-fit]
    past the cap only when counted as a       FAIL tool-contract[descriptions-fit]  a code-point
      JavaScript string counts (UTF-16)                                            count misses it
    one property without its description      FAIL tool-contract[parameters-described]
    the listing of the same server with the   FAIL tool-contract[parameters-described]
      contract pass skipped                    and tool-contract[descriptions-fit]
    nothing listening / an empty listing      FAIL tool-contract[listed]; the rest NOT judged
    a remote gate with no SMOKE_MCP_URL       a declared skip — no PASS, no FAIL

The cap is not restated here: the leg reads `CLIENT_DESCRIPTION_CAP` from the server's source, and
one test pins that it does, at exactly the cap and one past it.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import textwrap
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from mcp_server.tool_contract import CLIENT_DESCRIPTION_CAP

from tests.free_port import free_port
from tests.unit.test_mcp_server.mcp_roster import served_tools

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "tool-contract-leg.sh"


class _McpStub:
    """Answers the three requests the leg sends, with a listing a test sets."""

    def __init__(self) -> None:
        self.tools: list[dict[str, Any]] = []
        self.methods: list[str] = []


def _handler(stub: _McpStub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            method = str(body.get("method", ""))
            stub.methods.append(method)
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result: dict[str, Any] = {
                    "protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "stub", "version": "0"},
                }
            else:
                result = {"tools": stub.tools}
            message = {"jsonrpc": "2.0", "id": body.get("id"), "result": result}
            data = f"event: message\ndata: {json.dumps(message)}\n\n".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Mcp-Session-Id", "stub-session")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


@pytest.fixture
def stub() -> Iterator[tuple[_McpStub, str]]:
    state = _McpStub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}/mcp"
    server.shutdown()
    server.server_close()


def _run(
    *, url: str | None, base: str = "http://localhost:8000", env: dict[str, str] | None = None,
) -> str:
    """Source the real leg under the smoke's own shell options; return what it printed."""
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE={base}
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        source {LEG}
        tool_contract_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {
        key: value for key, value in os.environ.items()
        if key not in {"SMOKE_MCP_URL", "SMOKE_TOOL_CONTRACT_CAP", "SMOKE_TOOL_CONTRACT_MIN_TOOLS"}
    }
    if url is not None:
        environment["SMOKE_MCP_URL"] = url
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def _served() -> list[dict[str, Any]]:
    return copy.deepcopy(served_tools())


def _first_with_parameters(tools: list[dict[str, Any]]) -> dict[str, Any]:
    return next(t for t in tools if (t.get("inputSchema") or {}).get("properties"))


def test_the_server_s_own_listing_passes_all_three(stub: tuple[_McpStub, str]) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    state, url = stub
    state.tools = _served()

    out = _run(url=url)

    assert "PASS  tool-contract[listed]" in out, out
    assert "PASS  tool-contract[descriptions-fit]" in out, out
    assert "PASS  tool-contract[parameters-described]" in out, out
    assert "TOTALS pass=3 fail=0 warn=0" in out, out
    assert "exit=0" in out, out
    assert state.methods == ["initialize", "notifications/initialized", "tools/list"]


def test_a_description_one_unit_past_the_cap_reddens_only_descriptions_fit(
    stub: tuple[_McpStub, str],
) -> None:
    state, url = stub
    tools = _served()
    tools[0]["description"] = "x" * (CLIENT_DESCRIPTION_CAP + 1)
    state.tools = tools

    out = _run(url=url)

    assert "FAIL  tool-contract[descriptions-fit]" in out, out
    assert f"{tools[0]['name']}={CLIENT_DESCRIPTION_CAP + 1}" in out, out
    assert "PASS  tool-contract[listed]" in out, out
    assert "PASS  tool-contract[parameters-described]" in out, out
    assert "exit=0" in out, out


def test_the_cap_is_the_server_s_own_constant(stub: tuple[_McpStub, str]) -> None:
    """At exactly the cap it fits; the leg reads the number instead of restating it."""
    state, url = stub
    tools = _served()
    tools[0]["description"] = "x" * CLIENT_DESCRIPTION_CAP
    state.tools = tools

    out = _run(url=url)

    assert "PASS  tool-contract[descriptions-fit]" in out, out
    assert f"fits the {CLIENT_DESCRIPTION_CAP} characters" in out, out


def test_the_documented_knob_reddens_descriptions_fit(stub: tuple[_McpStub, str]) -> None:
    """The leg's header names SMOKE_TOOL_CONTRACT_CAP=100 as the way to see it red; so it must be."""
    state, url = stub
    state.tools = _served()

    out = _run(url=url, env={"SMOKE_TOOL_CONTRACT_CAP": "100"})

    assert "FAIL  tool-contract[descriptions-fit]" in out, out
    assert "over the 100 characters" in out, out
    assert "PASS  tool-contract[listed]" in out, out
    assert "PASS  tool-contract[parameters-described]" in out, out


def test_an_unreadable_cap_fails_descriptions_fit_and_still_judges_the_rest(
    stub: tuple[_McpStub, str],
) -> None:
    """No cap to judge by is a FAIL, never a pass — and it says nothing about the other two.

    Whether tools/list answers and whether parameters carry descriptions do not depend on the cap,
    so a gate that could not read it still owes those two verdicts.
    """
    state, url = stub
    state.tools = _served()

    out = _run(url=url, env={"SMOKE_TOOL_CONTRACT_CAP": "unreadable"})

    assert "FAIL  tool-contract[descriptions-fit]" in out, out
    assert "no cap to judge by" in out, out
    assert "PASS  tool-contract[listed]" in out, out
    assert "PASS  tool-contract[parameters-described]" in out, out
    assert "TOTALS pass=2 fail=1 warn=0" in out, out


def test_the_length_is_counted_as_a_javascript_string_counts(
    stub: tuple[_McpStub, str],
) -> None:
    """Claude Code measures a JavaScript string: UTF-16 code units, so an emoji counts twice.

    A description of cap/2 + 1 emoji is under the cap in code points and over it as the client
    counts — the input on which a `len()`-based leg answers wrongly.
    """
    state, url = stub
    tools = _served()
    emoji = CLIENT_DESCRIPTION_CAP // 2 + 1
    tools[0]["description"] = "\N{GRINNING FACE}" * emoji
    state.tools = tools

    out = _run(url=url)

    assert "FAIL  tool-contract[descriptions-fit]" in out, out
    assert f"{tools[0]['name']}={emoji * 2}" in out, out


def test_a_parameter_without_its_description_reddens_only_parameters_described(
    stub: tuple[_McpStub, str],
) -> None:
    state, url = stub
    tools = _served()
    target = _first_with_parameters(tools)
    parameter = next(iter(target["inputSchema"]["properties"]))
    target["inputSchema"]["properties"][parameter].pop("description", None)
    state.tools = tools

    out = _run(url=url)

    assert "FAIL  tool-contract[parameters-described]" in out, out
    assert f"{target['name']}.{parameter}" in out, out
    assert "PASS  tool-contract[listed]" in out, out
    assert "PASS  tool-contract[descriptions-fit]" in out, out


def test_a_server_without_the_contract_pass_is_caught() -> None:
    """The regression the leg exists for, produced by the real server with one pass skipped.

    No hand edit: the same start-up the unit gate runs, minus `_bootstrap_tool_contract`. That
    server documents its parameters only in its descriptions, and some of those are past the cap.
    """
    tools = copy.deepcopy(served_tools(contract=False))
    state = _McpStub()
    state.tools = tools
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out = _run(url=f"http://127.0.0.1:{server.server_address[1]}/mcp")
    finally:
        server.shutdown()
        server.server_close()

    assert "PASS  tool-contract[listed]" in out, out
    assert "FAIL  tool-contract[parameters-described]" in out, out
    assert "descriptions still carrying Args:" in out, out
    assert "FAIL  tool-contract[descriptions-fit]" in out, out


def test_nothing_listening_reddens_listed_and_judges_nothing_else() -> None:
    out = _run(url=f"http://127.0.0.1:{free_port()}/mcp")

    assert "FAIL  tool-contract[listed]" in out, out
    assert "were NOT judged" in out, out
    assert "tool-contract[descriptions-fit]:" not in out, out
    assert "tool-contract[parameters-described]:" not in out, out
    assert "TOTALS pass=0 fail=1 warn=0" in out, out
    assert "exit=0" in out, out


def test_an_empty_listing_reddens_listed(stub: tuple[_McpStub, str]) -> None:
    state, url = stub
    state.tools = []

    out = _run(url=url)

    assert "FAIL  tool-contract[listed]" in out, out
    assert "gave 0 tool(s)" in out, out
    assert "TOTALS pass=0 fail=1 warn=0" in out, out


def test_a_remote_gate_without_an_mcp_url_declares_its_skip() -> None:
    """The MCP port of a remote install is configuration the gate cannot guess."""
    out = _run(url=None, base="https://council.example.com")

    assert "WARN  tool contract leg skipped" in out, out
    assert "UNVERIFIED" in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert "exit=0" in out, out
