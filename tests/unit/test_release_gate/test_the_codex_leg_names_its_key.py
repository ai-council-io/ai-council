"""The key smoke leg 16zq mints is named as the leg, in Profile > API Keys, so a person can tell it
from a key of their own — and from one the leg failed to revoke.

The stand-in reads the name the way the route does: `create_api_key(request, name: str = "default")`
in `api_gateway/routes/profile.py` takes it from the query string, so a name sent in a JSON body is
dropped and the key is called "default".
"""
from __future__ import annotations

import importlib.util
import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

LEG = Path(__file__).resolve().parents[3] / "scripts" / "internal" / "codex_leg.py"


def _leg():  # noqa: ANN202 — a module loaded from a path
    # The leg runs as `python3 scripts/internal/codex_leg.py`, so its own directory is on the path for
    # the helpers beside it (leg_machine).
    if str(LEG.parent) not in sys.path:
        sys.path.insert(0, str(LEG.parent))
    spec = importlib.util.spec_from_file_location("codex_leg_under_test", LEG)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def origin() -> Iterator[tuple[str, list[str]]]:
    named: list[str] = []

    class Route(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — http.server's name
            url = urlsplit(self.path)
            assert url.path == "/api/v1/profile/api-keys", url.path
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            named.append(parse_qs(url.query).get("name", ["default"])[0])
            body = json.dumps({"id": "k-1", "name": named[-1], "key_prefix": "aic_test", "raw_key": "aic_test0"})
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — http.server's name
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Route)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", named
    finally:
        server.shutdown()


def test_the_leg_s_key_carries_the_leg_s_name(origin: tuple[str, list[str]]) -> None:
    url, named = origin
    minted = _leg()._mint(url, "session-token")
    assert named == ["smoke-codex-leg"], f"the route named the key {named}"
    assert minted["raw_key"] == "aic_test0"
