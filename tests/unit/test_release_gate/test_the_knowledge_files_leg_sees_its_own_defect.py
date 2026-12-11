"""Smoke leg 16zn must go red when the bridge sends something other than the file on disk.

The leg (`scripts/internal/knowledge-files-leg.sh`, its driver `knowledge_files_leg.py`) runs the
stdio bridge — this tree's hook program, `council-hooks mcp-bridge` — against a RUNNING mcp-server
and judges three dry runs of `store_knowledge_files` (ADR-225). In the release gate it meets the
stand's server; the offline stub fixture of `test_the_smoke_fails_when_the_product_is_broken.py` has
no MCP endpoint, so the leg only warns there and none of its markers can be reddened from that file.

So the leg is driven here: a real bash `source`, the real function, the real driver, the real bridge,
and the REAL mcp-server app (`mcp_server.server.mcp`, its streamable HTTP transport with the body
limit `main()` gives it) served on a loopback port. Only the project lookup stands in — a dry run
without a target asks the gateway nothing else — so every word the leg judges (`received="checked"`,
the sha256, `body_bytes`, `forbidden-name`, `Nothing was written`) is produced by the server's own
code rather than by a fixture that agrees with the driver.

## The mutation

    knowledge-files[read-by-the-bridge]   what reaches the server is a version of ok.json that is not
                                          the one on disk, with a digest consistent with what was sent —
                                          so the server accepts it, and only the comparison with the
                                          bytes on disk can tell

It is armed between the bridge and the server — a proxy that rewrites ok.json in the call on its way
(`_StaleOk`) — because the bridge is a compiled program, and to the leg a bridge that sends the wrong
version and a wire that changes it on the way are the same evidence. The two neighbours must stay green
under it: red from an adjacent guard reads identically to red from the one under test.

What this does not reach: the walls past mcp-server (gateway, graph-service, Neo4j) — a dry run never
crosses them, in the gate either.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import subprocess
import textwrap
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn
from mcp_server.server import http_run_options, mcp
from mcp_server.tools import knowledge_files_tool as kft

from tests.council_hooks_program import program
from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEGS = REPO / "scripts" / "internal"
LEG = LEGS / "knowledge-files-leg.sh"

_MARKERS = (
    "knowledge-files[read-by-the-bridge]",
    "knowledge-files[ten-times-crosses]",
    "knowledge-files[refused-by-name]",
)



async def _project_as_named(name: str) -> str:
    return name


@pytest.fixture(scope="module")
def server_url() -> Iterator[str]:
    """The real mcp-server app on a loopback port, with the body limit `main()` configures."""
    looked_up = kft.resolve_project
    kft.resolve_project = _project_as_named  # type: ignore[assignment]
    port = free_port()
    options = http_run_options()
    app = mcp.streamable_http_app(
        streamable_http_path=options["streamable_http_path"],
        max_request_body_size=options["max_request_body_size"],
    )
    # `ws="none"`: MCP's streamable HTTP needs no websockets, and loading uvicorn's implementation
    # only imports the deprecated `websockets.legacy`.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", ws="none"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "the mcp-server app did not start within 30 s"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        kft.resolve_project = looked_up  # type: ignore[assignment]


def _stale(meta: object) -> None:
    """ok.json in the files of a call, made a version the disk does not have, its digest to match."""
    if isinstance(meta, dict):
        if str(meta.get("shown", "")).endswith("ok.json") and isinstance(meta.get("text"), str):
            meta["text"] += "stale\n"
            data = meta["text"].encode("utf-8")
            meta["sha256"] = hashlib.sha256(data).hexdigest()
            meta["bytes"] = len(data)
        for value in meta.values():
            _stale(value)
    elif isinstance(meta, list):
        for value in meta:
            _stale(value)


class _StaleOk(BaseHTTPRequestHandler):
    """Forwards to the server, rewriting ok.json in the files a `store_knowledge_files` call carries."""

    upstream = ""

    def _forward(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        try:
            message = json.loads(body)
        except ValueError:
            message = None
        if isinstance(message, dict) and isinstance(message.get("params"), dict):
            _stale(message["params"].get("_meta"))
            body = json.dumps(message).encode("utf-8")
        target = urlsplit(self.upstream)
        connection = http.client.HTTPConnection(target.hostname or "127.0.0.1", target.port, timeout=120)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")}
        connection.request(self.command, target.path, body=body or None, headers=headers)
        answer = connection.getresponse()
        payload = answer.read()
        self.send_response(answer.status)
        for name, value in answer.getheaders():
            if name.lower() not in ("content-length", "transfer-encoding", "connection"):
                self.send_header(name, value)
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        connection.close()

    do_POST = do_GET = do_DELETE = _forward  # noqa: N815 — BaseHTTPRequestHandler's contract

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches the base class
        return


@pytest.fixture
def stale_ok_url(server_url: str) -> Iterator[str]:
    """The server's address behind a proxy that hands it a version of ok.json that is not on disk."""
    handler = type("_StaleOkHere", (_StaleOk,), {"upstream": server_url})
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{proxy.server_port}{urlsplit(server_url).path}"
    finally:
        proxy.shutdown()


def _run_leg(tmp_path: Path, url: str) -> str:
    """Source the real leg against the server; return everything it printed."""
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN: $*"; }}
        SCRIPT_DIR={LEGS}
        export SMOKE_MCP_URL={url}
        TOKEN=aic_test
        PROJECT_ID=project-smoke-test
        export SMOKE_HOOK_PROGRAM={program()}
        source {LEG}
        knowledge_files_leg
        echo "TOTAL PASS=$PASS FAIL=$FAIL"
        """))
    result = subprocess.run(  # noqa: S603 — fixed argv: bash and a script this test wrote
        ["bash", str(driver)], capture_output=True, text=True, timeout=240, cwd=tmp_path, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_the_live_shape_passes(server_url: str, tmp_path: Path) -> None:
    """The control: the tree's own bridge against the real server passes all three."""
    out = _run_leg(tmp_path, server_url)

    for marker in _MARKERS:
        assert f"PASS  {marker}" in out, out
    assert "TOTAL PASS=3 FAIL=0" in out, out


def test_a_stale_file_reaching_the_server_reddens_exactly_read_by_the_bridge(
    stale_ok_url: str, tmp_path: Path,
) -> None:
    out = _run_leg(tmp_path, stale_ok_url)

    assert "FAIL  knowledge-files[read-by-the-bridge]" in out, out
    assert "PASS  knowledge-files[ten-times-crosses]" in out, out
    assert "PASS  knowledge-files[refused-by-name]" in out, out
    assert "TOTAL PASS=2 FAIL=1" in out, out
