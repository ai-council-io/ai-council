"""The install command on Profile → API Keys names the address the person reached AI Council at — host, port and scheme.

The gateway builds the command from the request's forwarded host and proto
(`api_gateway.origin`), and the request reaches it through the ui container's nginx, which
decides what those are. nginx's `$host` drops the port: a Council published on
`127.0.0.1:18080` handed out a command fetching `http://127.0.0.1/install-hooks.sh` — another
server, or nothing. And the gateway used to ignore the scheme nginx measured, guessing `https`
for every non-loopback host: an install without TLS opened by IP handed out a command that
fetched `https://10.0.0.5/install-hooks.sh` on port 443, where nothing listens
(defect a9c287d6).

The test reads the headers the real `location ^~ /api/` block sets — and the `map` in
`ui/nginx.conf` that feeds it — evaluates them for one browser request the way nginx does, and
hands them to the gateway's own builder.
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
NGINX_CONF = REPO / "ui" / "nginx.conf"


def _api_block() -> str:
    text = NGINX.read_text()
    start = text.index("location ^~ /api/ {")
    depth, at = 0, start
    for at in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[at], 0)
        if depth == 0 and text[at] == "}":
            break
    return text[start:at]


def _edge_proto_map() -> dict[str, str]:
    """The `map $http_x_forwarded_proto $ai_council_forwarded_proto` block of `ui/nginx.conf`."""
    match = re.search(
        r"map\s+\$http_x_forwarded_proto\s+\$ai_council_forwarded_proto\s*\{(?P<body>[^}]*)\}",
        NGINX_CONF.read_text(),
        re.S,
    )
    assert match, (
        "ui/nginx.conf no longer maps the edge's X-Forwarded-Proto to $ai_council_forwarded_proto; "
        "the /api/ block's header would then be undefined"
    )
    return {
        key.strip('"'): value.strip('"')
        for key, value in re.findall(r"^\s*(\S+)\s+(\S+);", match["body"], re.MULTILINE)
    }


def _headers_nginx_sends(host_header: str, *, scheme: str, edge_proto: str = "") -> list[tuple[bytes, bytes]]:
    """The `proxy_set_header` lines of the block, evaluated for one browser request.

    `scheme` is nginx's own `$scheme` — the vhost the connection arrived on. `edge_proto` is
    what a TLS-terminating proxy in front sent in `X-Forwarded-Proto`; empty when the browser
    reached nginx directly.
    """
    mapping = _edge_proto_map()
    forwarded = mapping.get(edge_proto, mapping["default"])
    variables = {
        "$http_host": host_header,
        "$host": host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header,
        "$scheme": scheme,
        "$http_x_forwarded_proto": edge_proto,
        "$ai_council_forwarded_proto": scheme if forwarded == "$scheme" else forwarded,
        "$remote_addr": "172.18.0.1",
        "$proxy_add_x_forwarded_for": "172.18.0.1",
    }
    sent = []
    for name, value in re.findall(r"^\s*proxy_set_header\s+(\S+)\s+(\S+?);", _api_block(), re.MULTILINE):
        evaluated = variables[value] if value in variables else value.strip('"')
        sent.append((name.lower().encode(), evaluated.encode()))
    return sent


def _command_for(host_header: str, *, scheme: str, edge_proto: str = "") -> str:
    request = Request({"type": "http", "method": "POST", "path": "/api/v1/profile/api-keys",
                       "headers": _headers_nginx_sends(host_header, scheme=scheme, edge_proto=edge_proto),
                       "query_string": b""})
    got_scheme, host = council_origin(request, SimpleNamespace(ui_base_url=""))  # type: ignore[arg-type]
    return _hooks_install_command("aic_x", scheme=got_scheme, host=host)


def test_a_council_on_another_port_hands_out_that_port() -> None:
    command = _command_for("127.0.0.1:18080", scheme="http")

    assert "curl -fsSL http://127.0.0.1:18080/install-hooks.sh" in command, command
    assert "AI_COUNCIL_URL=http://127.0.0.1:18080 " in command, command


def test_a_council_on_the_default_port_is_unchanged() -> None:
    """Control: a browser on the standard port sends no port, and the command names none."""
    command = _command_for("council.example.com", scheme="https")

    assert "curl -fsSL https://council.example.com/install-hooks.sh" in command, command


def test_an_install_without_tls_hands_out_http() -> None:
    """The rehearsal defect, a9c287d6: reached by IP on port 80, the command named https:// and
    port 443, where the install listens to nothing (`curl: (7) … port 443`, rc 22)."""
    command = _command_for("10.0.0.5", scheme="http")

    assert "curl -fsSL http://10.0.0.5/install-hooks.sh" in command, command
    assert "AI_COUNCIL_URL=http://10.0.0.5 " in command, command


def test_a_tls_proxy_in_front_keeps_the_scheme_the_browser_used() -> None:
    """nginx serves plain http from a TLS-terminating proxy: overwriting the proxy's header with
    nginx's own `$scheme` would label an https deployment http."""
    command = _command_for("council.example.com", scheme="http", edge_proto="https")

    assert "curl -fsSL https://council.example.com/install-hooks.sh" in command, command
