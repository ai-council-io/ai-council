"""Git over smart HTTP for the scripted forges, through ``git http-backend``.

Shared by the scripted GitHub and every scripted forge a build brings:
a scripted forge decides WHICH repository a request names and whether its caller may read it;
handing the request to git and its answer back to the caller is the same for every forge, and
lives here once.

READ-ONLY unless the forge names who pushes: the ref advertisement and ``git-upload-pack`` are served
to every forge, and ``git-receive-pack`` only when the forge names the pusher (:func:`serve_push`) —
the scripted GitHub does, for the App's installation token, because the workspace pushes a task's
branch there; the other scripted forges refuse a push before it gets here (:func:`wants_push`).
Smart and not dumb HTTP, because the orchestrator clones and fetches with ``--depth``, which dumb
HTTP cannot do. Every upload-pack request is logged with the number of ``want`` and ``have`` lines it
carried, so a reader of the log can tell a client that already held
objects (a fetch into an existing clone) from one that held none.

What it does NOT do: authenticate. A forge that wants a credential on git asks for it itself and
answers 401 before calling :func:`serve`; this module never sees a credential.

Imported by scripted forges that put this directory on ``PYTHONPATH`` — the legs that start them and
the tests that check them set it.
"""
from __future__ import annotations

import gzip
import os
import re
import subprocess
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from urllib.parse import ParseResult, urlparse

#: The two things a git client reads over smart HTTP: the ref advertisement and upload-pack.
READ = re.compile(r"^/.+\.git/(?:info/refs|git-upload-pack)$")
#: A pkt-line argument of an upload-pack request, as the client wrote it.
_WANT = re.compile(rb"[0-9a-f]{4}want ")
_HAVE = re.compile(rb"[0-9a-f]{4}have ")


def wants_push(url: ParseResult) -> bool:
    """Whether a request is (the start of) a push — which no scripted forge serves."""
    return url.path.endswith("/git-receive-pack") or "service=git-receive-pack" in url.query


def request_body(handler: BaseHTTPRequestHandler) -> bytes:
    """The request's body, chunked or not — git sends a large upload-pack request chunked."""
    if handler.headers.get("Transfer-Encoding", "").lower() != "chunked":
        return handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
    chunks: list[bytes] = []
    while True:
        size = int(handler.rfile.readline().split(b";")[0].strip() or b"0", 16)
        if size == 0:
            handler.rfile.readline()
            return b"".join(chunks)
        chunks.append(handler.rfile.read(size))
        handler.rfile.readline()


def _cgi_env(handler: BaseHTTPRequestHandler, git_root: str, path_info: str, query: str, body: bytes) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GIT_PROJECT_ROOT": git_root,
        "GIT_HTTP_EXPORT_ALL": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "REQUEST_METHOD": handler.command,
        "PATH_INFO": path_info,
        "QUERY_STRING": query,
        "CONTENT_TYPE": handler.headers.get("Content-Type", ""),
        "CONTENT_LENGTH": str(len(body)),
        "REMOTE_ADDR": handler.client_address[0],
    }
    if handler.headers.get("Content-Encoding"):
        env["HTTP_CONTENT_ENCODING"] = handler.headers["Content-Encoding"]
    if handler.headers.get("Git-Protocol"):
        env["HTTP_GIT_PROTOCOL"] = handler.headers["Git-Protocol"]
    return env


def _split_cgi(stdout: bytes) -> tuple[int, list[tuple[str, str]], bytes] | None:
    """``http-backend``'s CGI answer as (status, headers, body), or ``None`` when it wrote none."""
    head, sep, payload = stdout.partition(b"\r\n\r\n")
    if not sep:
        head, sep, payload = stdout.partition(b"\n\n")
    if not sep:
        return None
    status, headers = 200, []
    for line in head.decode("latin-1").splitlines():
        name, _, value = line.partition(":")
        if name.strip().lower() == "status":
            status = int(value.strip().split()[0])
        elif name.strip().lower() != "content-length":
            headers.append((name.strip(), value.strip()))
    return status, headers, payload


def _refuse(handler: BaseHTTPRequestHandler, status: int, body: bytes) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def serve(
    handler: BaseHTTPRequestHandler, git_root: str, path_info: str, url: ParseResult, log: Callable[[str], None],
) -> None:
    """Answer one read request for ``git_root``/``path_info`` (a path under the root, as git
    http-backend reads ``PATH_INFO``) and write git's answer to the caller. A push is refused by git."""
    body = request_body(handler) if handler.command == "POST" else b""
    _answer(handler, path_info, log, body, _cgi_env(handler, git_root, path_info, url.query, body))


def serve_push(
    handler: BaseHTTPRequestHandler, git_root: str, path_info: str, log: Callable[[str], None], pusher: str,
) -> None:
    """Answer one request of a push — the advertisement or ``git-receive-pack`` — from ``pusher``,
    the user the forge judged the caller to be; the log names them."""
    body = request_body(handler) if handler.command == "POST" else b""
    env = _cgi_env(handler, git_root, path_info, urlparse(handler.path).query, body)
    # git http-backend serves receive-pack only to an authenticated user (``http.receivepack``
    # defaults to on when REMOTE_USER is set), so this is the one switch that opens a push.
    env["REMOTE_USER"] = pusher
    status = _answer(handler, path_info, log, body, env)
    if path_info.endswith("/git-receive-pack"):
        log(f"git receive-pack {path_info} → {status} by {pusher}")


def _answer(
    handler: BaseHTTPRequestHandler, path_info: str, log: Callable[[str], None], body: bytes, env: dict[str, str],
) -> int:
    """Run ``git http-backend`` for one request and write its answer; the status it answered."""
    result = subprocess.run(  # noqa: S603 — fixed argv; the request only fills the CGI env
        ["git", "http-backend"], input=body, env=env, capture_output=True, timeout=120, check=False,
    )
    answer = _split_cgi(result.stdout)
    if answer is None:
        log(f"git {handler.command} {path_info} → http-backend exit {result.returncode}: "
            f"{result.stderr.decode(errors='replace').strip()[:300]}")
        _refuse(handler, 500, b'{"message": "git http-backend answered nothing"}')
        return 500
    status, headers, payload = answer
    handler.send_response(status)
    for name, value in headers:
        handler.send_header(name, value)
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)
    if path_info.endswith("/git-upload-pack"):
        plain = gzip.decompress(body) if "gzip" in handler.headers.get("Content-Encoding", "") else body
        wants, haves = len(_WANT.findall(plain)), len(_HAVE.findall(plain))
        log(f"git upload-pack {path_info} → {status} wants={wants} haves={haves}")
    return status
