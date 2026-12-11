"""A Council for hooks under comparison: it answers every route from a table and records each request.

What it does not do: TLS; a slow, dropped or reset answer; tell two requests apart by when they came —
``take`` returns them sorted, because a detached request has no order to keep. A route the table
does not name answers 404 with a JSON body, the same for every implementation.

The headers that belong to the HTTP client and not to the hook — its name, what it accepts, the
connection, the length, ``Expect`` — are not recorded: curl and the program's client differ there by
construction, and the server reads none of them. A body is recorded as canonical JSON when it parses
as JSON, else as its text.
"""
from __future__ import annotations

import json
import sys
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any
from urllib.parse import parse_qsl, urlsplit

TRANSPORT_HEADERS = frozenset({
    "host", "user-agent", "accept", "accept-encoding", "connection", "content-length", "expect",
    "transfer-encoding", "te",
})


@dataclass(frozen=True)
class Answer:
    """What the double answers on one route: a JSON body unless ``body`` is already text or bytes."""

    status: int = 200
    body: Any = None
    content_type: str = "application/json"

    def encoded(self) -> bytes:
        if isinstance(self.body, bytes):
            return self.body
        if isinstance(self.body, str):
            return self.body.encode()
        return json.dumps(self.body).encode()


NOT_ANSWERED = Answer(404, {"detail": "the Council double has no answer for this route"})


@dataclass(frozen=True, order=True)
class Request:
    method: str
    path: str
    query: tuple[tuple[str, str], ...]
    headers: tuple[tuple[str, str], ...]
    body: str


class CouncilDouble:
    """``with CouncilDouble(answers) as double:`` — serves on 127.0.0.1 at ``double.url``."""

    def __init__(self, answers: dict[tuple[str, str], Answer] | None = None) -> None:
        self._answers = dict(answers or {})
        self._requests: list[Request] = []
        self._lock = threading.Lock()
        self._server = _QuietServer(("127.0.0.1", 0), _handler(self))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> CouncilDouble:
        self._thread.start()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def take(self) -> tuple[Request, ...]:
        """The requests received since the last ``take``, sorted; each is handed over once."""
        with self._lock:
            taken, self._requests = tuple(sorted(self._requests)), []
        return taken

    def record(self, request: Request) -> Answer:
        with self._lock:
            self._requests.append(request)
        return self._answers.get((request.method, request.path), NOT_ANSWERED)


class _QuietServer(ThreadingHTTPServer):
    """A client that hangs up — a hook killed at its timeout, a curl past its ``--max-time`` — is the
    hook's business, recorded or not by what reached the handler; it is not an error of the double."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def _handler(double: CouncilDouble) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self) -> None:
            parts = urlsplit(self.path)
            answer = double.record(Request(
                method=self.command, path=parts.path,
                query=tuple(sorted(parse_qsl(parts.query, keep_blank_values=True))),
                headers=tuple(sorted((name.lower(), value) for name, value in self.headers.items()
                                     if name.lower() not in TRANSPORT_HEADERS)),
                body=_canonical(_body(self)),
            ))
            body = answer.encoded()
            self.send_response(answer.status)
            self.send_header("Content-Type", answer.content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 — the stdlib names it
            self._serve()

        def do_POST(self) -> None:  # noqa: N802
            self._serve()

        def do_PUT(self) -> None:  # noqa: N802
            self._serve()

        def do_PATCH(self) -> None:  # noqa: N802
            self._serve()

        def do_DELETE(self) -> None:  # noqa: N802
            self._serve()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — the base class's name
            return

    return Handler


def _body(handler: BaseHTTPRequestHandler) -> bytes:
    if "chunked" in handler.headers.get("Transfer-Encoding", "").lower():
        return _chunked(handler)
    length = int(handler.headers.get("Content-Length") or 0)
    return handler.rfile.read(length) if length else b""


def _chunked(handler: BaseHTTPRequestHandler) -> bytes:
    pieces = []
    while size := int(handler.rfile.readline().split(b";")[0].strip() or b"0", 16):
        pieces.append(handler.rfile.read(size))
        handler.rfile.readline()
    handler.rfile.readline()
    return b"".join(pieces)


def _canonical(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except ValueError:
        return text
