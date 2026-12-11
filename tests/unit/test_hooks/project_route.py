"""The project route as mcp-server answers it, for the stand-in `curl` of hook tests.

Since HK-1.2 (step 5) `hook_resolve_project` asks `GET <AI_COUNCIL_MCP_URL>/hooks/project` which
project its directory belongs to. A stand-in answering with a matcher of its own would test the
author's belief about the rules, so this one runs the REAL route handler of mcp-server
(`mcp_server.hook_delivery.route.answer_project_lookup`) against a gateway that serves the listing
the test wrote (`a-fixture-standing-in-for-another-component-s-output-is-checked-against-that-output`).

`install_curl(bin_dir, listing)` puts a `curl` on a PATH directory: it answers the route from the
listing file, writes the body to the `-o` file, prints the status for `-w`, and appends each query it
was asked to `<listing>.asked` — one line per request, so a test can count and read them.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROUTE = "/mcp/hooks/project"


def install_curl(bin_dir: Path, listing: Path) -> Path:
    """A stand-in `curl` in ``bin_dir`` answering the project route from ``listing`` (JSON)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    program = f"{shlex.quote(sys.executable)} {shlex.quote(__file__)} {shlex.quote(str(listing))}"
    curl = bin_dir / "curl"
    curl.write_text(f'#!/bin/bash\nexec {program} "$@"\n', encoding="utf-8")
    curl.chmod(0o755)
    return curl


def curl_fork(listing: Path) -> str:
    """The first line for a stand-in `curl` of another test's own: a call to the project route is
    handed to this stand-in, answered from ``listing``; every other call goes on to the stand-in's
    own arms. The arguments are the call's, untouched."""
    program = f"{shlex.quote(sys.executable)} {shlex.quote(__file__)} {shlex.quote(str(listing))}"
    return f'case "$*" in *"{ROUTE}?"*) exec {program} "$@" ;; esac\n'


def asked(listing: Path) -> list[str]:
    """The query strings the stand-in was asked, in order."""
    log = listing.with_name(listing.name + ".asked")
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _answer(listing: Path, url: str, auth: str) -> tuple[int, bytes]:
    import httpx  # noqa: PLC0415 — the stand-in's imports are the route's, paid only when it runs
    import mcp_server.client as client_module  # noqa: PLC0415
    from mcp_server.gateway_client import AsyncHTTPClient  # noqa: PLC0415
    from mcp_server.hook_delivery.route import answer_project_lookup  # noqa: PLC0415
    from starlette.applications import Starlette  # noqa: PLC0415
    from starlette.routing import Route  # noqa: PLC0415
    from starlette.testclient import TestClient  # noqa: PLC0415

    served = json.loads(listing.read_text(encoding="utf-8"))
    gateway = AsyncHTTPClient(base_url="http://gateway.test")
    gateway._client = httpx.AsyncClient(  # noqa: SLF001
        base_url="http://gateway.test",
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=served)),
    )
    client_module._client = gateway  # noqa: SLF001
    app = Starlette(routes=[Route(ROUTE, answer_project_lookup, methods=["GET"])])
    parts = urlsplit(url)
    with TestClient(app) as http:
        got = http.get(f"{ROUTE}?{parts.query}", headers={"Authorization": auth} if auth else {})
    return got.status_code, got.content


def _main(listing: str, argv: list[str]) -> int:
    out, url, auth = "", "", ""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "-o":
            out, i = argv[i + 1], i + 2
            continue
        if arg == "-H" and argv[i + 1].lower().startswith("authorization:"):
            auth, i = argv[i + 1].split(":", 1)[1].strip(), i + 2
            continue
        if arg.startswith("http"):
            url = arg
        i += 1
    path = Path(listing)
    with path.with_name(path.name + ".asked").open("a", encoding="utf-8") as log:
        log.write(urlsplit(url).query + "\n")
    if urlsplit(url).path.endswith(ROUTE):
        status, body = _answer(path, url, auth)
    else:
        status, body = 404, b"not the project route"
    if out:
        Path(out).write_bytes(body)
    sys.stdout.write(str(status))
    return 0  # as `curl -s` without `-f`: an HTTP answer of any status is a transfer that worked


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1], sys.argv[2:]))
