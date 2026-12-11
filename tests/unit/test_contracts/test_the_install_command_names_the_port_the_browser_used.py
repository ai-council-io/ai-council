"""The install command on Profile → API Keys names the address the person reached AI Council at, port included.

The gateway builds the command from the request's forwarded host (`api_gateway.origin`), and the
request reaches it through the ui container's nginx, which decides what that host is. nginx's
`$host` drops the port: a Council published on `127.0.0.1:18080` handed out a command fetching
`http://127.0.0.1/install-hooks.sh` — another server, or nothing.

The test reads the headers the real `location ^~ /api/` block sets, evaluates them for one
browser request the way nginx does, and hands them to the gateway's own builder.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from api_gateway.origin import council_origin
from api_gateway.routes.profile import _hooks_install_command
from starlette.requests import Request

REPO = Path(__file__).resolve().parents[3]
NGINX = REPO / "ui" / "nginx-server-common.conf"


def _api_block() -> str:
    text = NGINX.read_text()
    start = text.index("location ^~ /api/ {")
    depth, at = 0, start
    for at in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[at], 0)
        if depth == 0 and text[at] == "}":
            break
    return text[start:at]


def _headers_nginx_sends(host_header: str) -> list[tuple[bytes, bytes]]:
    """The `proxy_set_header` lines of the block, evaluated for a browser that sent `Host: host_header`."""
    variables = {
        "$http_host": host_header,
        "$host": host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header,
        "$scheme": "http",
        "$remote_addr": "172.18.0.1",
        "$proxy_add_x_forwarded_for": "172.18.0.1",
    }
    sent = []
    for name, value in re.findall(r"^\s*proxy_set_header\s+(\S+)\s+(\S+?);", _api_block(), re.MULTILINE):
        evaluated = variables[value] if value in variables else value.strip('"')
        sent.append((name.lower().encode(), evaluated.encode()))
    return sent


def _command_for(host_header: str) -> str:
    request = Request({"type": "http", "method": "POST", "path": "/api/v1/profile/api-keys",
                       "headers": _headers_nginx_sends(host_header), "query_string": b""})
    scheme, host = council_origin(request, SimpleNamespace(ui_base_url=""))  # type: ignore[arg-type]
    return _hooks_install_command("aic_x", scheme=scheme, host=host)


def test_a_council_on_another_port_hands_out_that_port() -> None:
    command = _command_for("127.0.0.1:18080")

    assert "curl -fsSL http://127.0.0.1:18080/install-hooks.sh" in command, command
    assert "AI_COUNCIL_URL=http://127.0.0.1:18080 " in command, command


def test_a_council_on_the_default_port_is_unchanged() -> None:
    """Control: a browser on the standard port sends no port, and the command names none."""
    command = _command_for("council.example.com")

    assert "curl -fsSL https://council.example.com/install-hooks.sh" in command, command
