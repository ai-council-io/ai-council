"""A stand-in Gemini API for the smoke legs of agents that speak it (Antigravity CLI; Gemini CLI): it
records every request and answers ``generateContent`` / ``streamGenerateContent`` with what ``answer``
returns for the request's body.

An answer is a list of parts — ``[{"functionCall": {"name", "args"}}]`` or ``[{"text": …}]``. Both agents
reach it through ``GOOGLE_GEMINI_BASE_URL`` with ``GEMINI_API_KEY`` set, so no sign-in is involved.

What it does not do: tokenize, honour a schema the request asks for (Gemini CLI's routing calls want JSON
and fail here, which does not stop the turn), or stream more than one chunk.
"""
from __future__ import annotations

import itertools
import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

Answer = Callable[[dict], list[dict]]


def function_results(body: dict) -> list[str]:
    """Every tool result the conversation holds, as text."""
    return [json.dumps(part["functionResponse"]) for content in body.get("contents", [])
            for part in content.get("parts", []) if "functionResponse" in part]


def tool_names(body: dict) -> list[str]:
    return [str(declaration.get("name", "")) for tool in body.get("tools", [])
            for declaration in tool.get("functionDeclarations", [])]


def _reply(parts: list[dict]) -> dict:
    return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP", "index": 0}],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2},
            "modelVersion": "smoke-model"}


def serve(record: Path, answer: Answer) -> ThreadingHTTPServer:
    """The stand-in on a free local port, numbering requests under a lock (agents ask concurrently)."""
    record.mkdir(parents=True, exist_ok=True)
    numbers, lock = itertools.count(1), threading.Lock()

    class Model(BaseHTTPRequestHandler):
        def _send(self, doc: dict, sse: bool) -> None:
            data = (f"data: {json.dumps(doc)}\r\n\r\n" if sse else json.dumps(doc)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 — the stdlib's name; model listings
            model = {"name": "models/smoke-model", "supportedGenerationMethods": ["generateContent"]}
            self._send({"models": [model]}, sse=False)

        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
            with lock:
                number = next(numbers)
            (record / f"request-{number}.json").write_bytes(raw)
            if ":countTokens" in self.path:
                self._send({"totalTokens": 1}, sse=False)
                return
            self._send(_reply(answer(json.loads(raw or b"{}"))), sse="streamGenerateContent" in self.path)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's own parameter name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
