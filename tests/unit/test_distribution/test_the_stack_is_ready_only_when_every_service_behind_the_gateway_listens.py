"""`stack_not_ready` (scripts/lib/stack-steps.sh): the stack is ready only when the gateway answers
AND every service it pools accepts a connection.

Measured on a clean VM (2026-12-01): `scripts/quickstart.sh` said "AI Council is up" because the
gateway answered, ten seconds before the orchestrator listened; Start Analysis in that window
answered 503. The gateway's own verdict cannot tell: /health/ready is HTTP 200 always, and right
after a start every breaker is CLOSED, so the body says "ok" with nothing listening.

The probe program is run here as the container runs it (`python3 -c <program> <ready url>`),
against a real HTTP server serving the gateway's body shape and real sockets: one that listens,
and a port nothing listens on, which refuses a connection the way a service still starting does.
"""

from __future__ import annotations

import json
import socket
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests.free_port import free_port

_STACK_STEPS = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "stack-steps.sh"


def _probe_program() -> str:
    done = subprocess.run(
        ["bash", "-c", f'source "{_STACK_STEPS}"; printf "%s" "$STACK_READY_PROBE"'],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert "socket.create_connection" in done.stdout, "stack-steps.sh carries no readiness probe"
    return done.stdout


@pytest.fixture
def listening() -> Iterator[int]:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield server.getsockname()[1]


@pytest.fixture
def refusing() -> int:
    """A port nothing listens on, so a connection to it is refused the way a starting service's is.

    From `free_port`, below the ephemeral range: a number learned by binding port 0 and released
    could be taken by another worker before the probe connects (KC-2.25).
    """
    return free_port()


def _serve(body: object) -> tuple[HTTPServer, str]:
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's own parameter name
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/health/ready"


def _run(url: str, *switched_off: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", "-c", _probe_program(), url, *switched_off], capture_output=True, text=True, timeout=30, check=False
    )


def _ready_body(peers: dict[str, int]) -> dict:
    """What the gateway serves moments after a start: "ok", every breaker closed."""
    return {
        "status": "ok",
        "services": {
            name: {"host": f"127.0.0.1:{port}", "circuit_state": "closed", "failure_count": 0}
            for name, port in peers.items()
        },
    }


def _probe(body: object, *switched_off: str) -> subprocess.CompletedProcess[str]:
    server, url = _serve(body)
    try:
        return _run(url, *switched_off)
    finally:
        server.shutdown()
        server.server_close()


def test_every_service_listening_is_ready(listening: int) -> None:
    result = _probe(_ready_body({"state": listening, "orchestrator": listening}))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == ""


def test_an_ok_body_with_a_service_not_listening_is_not_ready(listening: int, refusing: int) -> None:
    result = _probe(_ready_body({"state": listening, "orchestrator": refusing}))
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.split() == ["orchestrator"]


def _body_with_a_peer_at(peers: dict[str, int], name: str, host: str) -> dict:
    body = _ready_body(peers)
    body["services"][name] = {"host": host, "circuit_state": "closed", "failure_count": 0}
    return body


# A stack can leave services of its compose files switched off (an inactive profile — the open-tree
# leg's small stack, 2026-12-02): the gateway still pools them, and they can never listen there.
# The peer below has the address of such a service; the name resolves nowhere, as in that stack.
_SWITCHED_OFF_HOST = "forge-service.invalid:50059"


def test_a_peer_this_stack_does_not_run_is_not_waited_for(listening: int) -> None:
    body = _body_with_a_peer_at({"state": listening}, "forge", _SWITCHED_OFF_HOST)
    result = _probe(body, "forge-service.invalid")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == ""


def test_the_same_peer_is_waited_for_when_the_stack_runs_it(listening: int) -> None:
    body = _body_with_a_peer_at({"state": listening}, "forge", _SWITCHED_OFF_HOST)
    result = _probe(body)
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.split() == ["forge"]


def test_a_service_of_the_stack_that_does_not_listen_is_still_waited_for(listening: int, refusing: int) -> None:
    body = _body_with_a_peer_at({"state": listening, "orchestrator": refusing}, "forge", _SWITCHED_OFF_HOST)
    result = _probe(body, "forge-service.invalid")
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.split() == ["orchestrator"]


def test_a_gateway_whose_every_peer_is_switched_off_is_not_ready() -> None:
    body = _body_with_a_peer_at({}, "forge", _SWITCHED_OFF_HOST)
    result = _probe(body, "forge-service.invalid")
    assert result.returncode == 1
    assert result.stdout.startswith("api-gateway")


def test_a_gateway_that_names_no_service_is_not_ready() -> None:
    result = _probe({"status": "ok", "services": {}})
    assert result.returncode == 1
    assert "names no service" in result.stdout


def test_a_gateway_that_does_not_answer_is_not_ready(refusing: int) -> None:
    result = _run(f"http://127.0.0.1:{refusing}/health/ready")
    assert result.returncode == 1
    assert result.stdout.startswith("api-gateway")


def test_an_answer_that_is_not_json_is_not_ready() -> None:
    result = _probe(b"<html>502 Bad Gateway</html>")
    assert result.returncode == 1
    assert result.stdout.startswith("api-gateway")
