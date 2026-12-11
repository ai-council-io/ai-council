"""Section 16q must name the verdict its evidence supports, and its evidence must be real.

The leg (``scripts/internal/chat-mcp-leg.sh``) runs the chat's MCP road for real — installer,
the bridge's writer, ``claude``, a recording proxy — which no unit suite can host. What CAN
be pinned offline is the part that decides red from green: ``_chat_mcp_verdict``.

Its inputs come from two producers, and neither is typed by hand where it matters:

* the rendered config comes from the real ``render_user_mcp_config`` — except the one shape
  that broke production on 2026-09-13, which the fixed renderer can no longer produce and
  which is therefore copied from what was measured on the production host on 2026-09-14;
* the recorder log comes from the real recorder (``_mcp_attr_recorder``) run against a fake
  upstream, so the fields the verdict reads (``session``, ``method``, ``tools``) are the
  fields the recorder actually writes — a fixture typed by the verdict's author could not
  contradict that author.
"""
from __future__ import annotations

import json
import subprocess
import textwrap
import threading
import time
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from ai_council_shared.mcp_config import SESSION_ID_HEADER, render_user_mcp_config

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "chat-mcp-leg.sh"
RECORDER_LEG = REPO / "scripts" / "internal" / "mcp-attribution-leg.sh"

WS = "smoke-chat-a-1234-5678"
#: The bridge's endpoint in the leg — its recorder, an address no registration names.
ENDPOINT = "http://127.0.0.1:23456/mcp"

#: What the bridge wrote for every production chat from 2026-09-13 until the hotfix —
#: measured in ~/.local/state/ai-council-bridge/mcp/ on the production host.
PRODUCTION_BREAKAGE = {"mcpServers": {"ai-council": {
    "type": "stdio",
    "url": "http://localhost:8090/mcp",
    "headers": {"Authorization": "Bearer x", SESSION_ID_HEADER: WS},
}}}


def _run_verdict(tmp_path: Path, config: Path, seen: Path, endpoint: str) -> str:
    """Call the real function in the real file."""
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        source {LEG}
        _chat_mcp_verdict {config} {seen} {WS!r} {endpoint!r}
    """))
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,  # noqa: S607
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


def _verdict(tmp_path: Path, rendered: dict, rows: list[dict], endpoint: str = ENDPOINT) -> str:
    config = tmp_path / "rendered.json"
    config.write_text(json.dumps(rendered))
    seen = tmp_path / "seen.jsonl"
    seen.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return _run_verdict(tmp_path, config, seen, endpoint)


def _launchable() -> dict:
    return render_user_mcp_config(ENDPOINT, "t", session_id=WS, run_kind="chat")


class TestTheRenderedFileDecidesFirst:
    """Verdicts that need no client — and so go red even where ``claude`` cannot run."""

    def test_the_config_that_broke_production_is_unlaunchable(self, tmp_path: Path) -> None:
        rows = [{"method": "tools/list", "session": WS, "source": "", "tools": 55}]
        out = _verdict(tmp_path, PRODUCTION_BREAKAGE, rows)
        # Even beside a recorder log that looks healthy: the file alone condemns it.
        assert out.split()[0] == "unlaunchable", out
        assert "stdio" in out, out

    def test_a_launchable_config_pointing_elsewhere_is_misdirected(self, tmp_path: Path) -> None:
        # What a bridge that read the host's registration renders in this leg: the registered
        # mcp-server address instead of its own endpoint (2026-10-01).
        rendered = render_user_mcp_config("http://localhost:8090/mcp", "t", session_id=WS, run_kind="chat")
        out = _verdict(tmp_path, rendered, [])
        assert out.split()[0] == "misdirected", out
        assert "localhost:8090/mcp" in out, out

    def test_a_missing_config_is_unlaunchable_not_a_crash(self, tmp_path: Path) -> None:
        out = _run_verdict(
            tmp_path, tmp_path / "absent.json", tmp_path / "absent.jsonl", ENDPOINT,
        )
        assert out.split()[0] == "unlaunchable", out


class TestTheServerDecidesTheRest:
    def test_no_request_naming_the_session_is_unreached(self, tmp_path: Path) -> None:
        rows = [
            {"method": "initialize", "session": "", "source": ""},
            {"method": "tools/list", "session": "someone-else", "source": "", "tools": 55},
        ]
        out = _verdict(tmp_path, _launchable(), rows)
        # Tools reaching the server under ANOTHER session prove nothing about this config.
        assert out.split()[0] == "unreached", out

    def test_reaching_the_server_without_a_tool_list_is_no_tools(self, tmp_path: Path) -> None:
        rows = [
            {"method": "initialize", "session": WS, "source": ""},
            {"method": "tools/list", "session": WS, "source": "", "tools": None},
        ]
        out = _verdict(tmp_path, _launchable(), rows)
        assert out.split()[0] == "no-tools", out

    def test_an_empty_tool_list_is_no_tools(self, tmp_path: Path) -> None:
        rows = [{"method": "tools/list", "session": WS, "source": "", "tools": 0}]
        assert _verdict(tmp_path, _launchable(), rows).split()[0] == "no-tools"


@pytest.fixture
def fake_upstream() -> Iterator[str]:
    """An mcp-server stand-in answering tools/list with two tools, as an event stream —
    the transport the real server answers a streamable-HTTP client with."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's contract
            request = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
            result: dict[str, object] = {"protocolVersion": "2025-11-25"}
            if request.get("method") == "tools/list":
                result = {"tools": [{"name": "list_projects"}, {"name": "get_knowledge"}]}
            message = json.dumps({"jsonrpc": "2.0", "id": request.get("id"), "result": result})
            body = f"event: message\ndata: {message}\n\n".encode()
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/mcp"
    server.shutdown()


def test_the_recorder_writes_what_the_verdict_reads(tmp_path: Path, fake_upstream: str) -> None:
    """The producer check: the real recorder, real requests, then the real verdict."""
    extract = subprocess.run(  # noqa: S603
        ["bash", "-c", f"source {RECORDER_LEG} && _mcp_attr_recorder"],  # noqa: S607
        capture_output=True, text=True, timeout=60, check=True,
    )
    script = tmp_path / "recorder.py"
    script.write_text(extract.stdout)
    port = free_port()
    log = tmp_path / "seen.jsonl"
    recorder = subprocess.Popen(  # noqa: S603
        ["python3", str(script), fake_upstream, str(log)],  # noqa: S607
        env={"RECORDER_PORT": str(port), "PATH": "/usr/bin:/bin:/usr/local/bin"},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for method in ("initialize", "tools/list"):
            request = urllib.request.Request(  # noqa: S310 — a loopback URL this test built
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method}).encode(),
                headers={"content-type": "application/json", SESSION_ID_HEADER: WS},
                method="POST",
            )
            for _ in range(50):  # the proxy needs a moment to bind
                try:
                    urllib.request.urlopen(request, timeout=10).read()  # noqa: S310
                    break
                except OSError:
                    time.sleep(0.1)
    finally:
        recorder.terminate()
        recorder.wait(timeout=10)

    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    assert [r["method"] for r in rows] == ["initialize", "tools/list"], rows
    assert rows[1]["session"] == WS and rows[1]["tools"] == 2, rows
    assert "tools" not in rows[0], "only a tools/list answer is counted"

    out = _verdict(tmp_path, _launchable(), rows)
    assert out.split()[:2] == ["reached", "2"], out
