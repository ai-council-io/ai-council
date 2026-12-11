"""The render-report sender as the tests drive it since HK-3.1: the hook program's
`knowledge-render-report`, against a stand-in Council that records what it was sent.

The bash sender these tests were written for posted through `curl`, so a stand-in `curl` on PATH
recorded the bodies. The program has its own HTTP client, so the stand-in is a server: it appends
each body it is POSTed to `sink` — one line each, as the stand-in `curl` did — and answers 200, or
422 for a body carrying `refuse`, the refusal a `curl -sf` stand-in spelt as exit 22.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.council_hooks_program import program

REPO = Path(__file__).resolve().parents[3]
#: Where the sender's behaviour is written now, for the tests that read its text.
SENDER_SOURCE = REPO / "council-hooks" / "src" / "hooks" / "knowledge_render_report.rs"


def sink_url(sink: Path, *, record_body: bool = True, refuse: str | None = None) -> str:
    """A stand-in Council for one test, serving until the process ends; its URL."""

    class _Sink(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            with sink.open("a", encoding="utf-8") as out:
                out.write((body.rstrip("\n") if record_body else self.path) + "\n")
            refused = refuse is not None and refuse in body
            answer = json.dumps({"status": "refused" if refused else "accepted"}).encode()
            self.send_response(422 if refused else 200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - http.server's signature
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Sink)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def sender_argv() -> list[str]:
    return [str(program()), "--agent", "claude-code", "knowledge-render-report"]


def run_sender(session_id: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """The sender on a Stop of `session_id`, under `env`'s state root and with a HOME of its own."""
    home = Path(env["AI_COUNCIL_STATE_ROOT"]).parent / "sender-home"
    home.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(  # noqa: S603
        sender_argv(),
        input=json.dumps({"session_id": session_id, "hook_event_name": "Stop"}),
        capture_output=True, text=True, check=False, env={**os.environ, **env, "HOME": str(home)},
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[:400]
    return done
