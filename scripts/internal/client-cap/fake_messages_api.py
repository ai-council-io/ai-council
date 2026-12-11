"""A recording stand-in for the Anthropic Messages API: it writes down what a client SENDS a model.

    fake_messages_api.py <requests.jsonl> <port-file> <probe-tool-name> [<answering-model>]

Reached from smoke legs 16zb (scripts/internal/client-cap-leg.sh) and 16zc
(scripts/internal/answered-by-leg.sh), which start it and hand its address to the real
`claude -p` as `ANTHROPIC_BASE_URL`. It listens on 127.0.0.1 on a port the kernel picks and
writes that port to <port-file> once it is ready.

<answering-model> is the model every answer NAMES (`message_start.message.model`), default
`capprobe`. 16zc sets it to play a gateway that runs another model under the requested id, and
one that runs the requested one (ADR-166).

## What it does not do

It never records a header. Headers are where a client puts its credential, and the leg starts the
client with a dummy key precisely so that nothing real can arrive here — a stand-in that wrote
headers down would be one leak away from filing the machine's sign-in into a gate's scratch
directory. It does not model a conversation either: it answers just enough for a client to finish
one turn.

## What it does

Each request's BODY — the system prompt, the messages and the `tools[]` the model would read — is
appended to <requests.jsonl> as `{"n", "path", "body"}`. `count_tokens` is answered with one token;
a message with the streamed text "ok" — except when the request offers a ToolSearch tool, the probe
is not yet among its tools, and ToolSearch has not been called: then the answer is a ToolSearch call
selecting the probe, so the client's DEFERRED road (ENABLE_TOOL_SEARCH=true) delivers the probe's
definition in its next request.

It exits when the shell that started it is gone — the recorder in mcp-attribution-leg.sh does the
same, for the reason recorded there: cleanup written from a leg's own exits is blind to the exits
chosen for it (a SIGINT, a `timeout`, the gate dying).
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOOL_SEARCH = "ToolSearch"
CALL_ID = "toolu_capprobe_search"


def _die_with_parent() -> None:
    parent = os.getppid()
    while True:
        time.sleep(2)
        if os.getppid() != parent:
            os._exit(0)


def stream_turn(blocks: list[dict[str, object]], stop_reason: str, model: str) -> bytes:
    """One assistant turn as the Messages API streams it, naming `model` as the one that answered.

    Other scripted models load this module by its path in the tree, so that one writer of the stream
    serves every stand-in: moving the file or changing this signature breaks them.
    """
    message = {"id": "msg_capprobe", "type": "message", "role": "assistant", "model": model,
               "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": {"input_tokens": 1, "output_tokens": 1}}
    events: list[tuple[str, dict[str, object]]] = [
        ("message_start", {"type": "message_start", "message": message}),
    ]
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            start: dict[str, object] = {"type": "text", "text": ""}
            delta: dict[str, object] = {"type": "text_delta", "text": block["text"]}
        else:
            start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        events += [
            ("content_block_start",
             {"type": "content_block_start", "index": index, "content_block": start}),
            ("content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta}),
            ("content_block_stop", {"type": "content_block_stop", "index": index}),
        ]
    events += [
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                           "usage": {"output_tokens": 1}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return b"".join(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode() for name, data in events)


def _handler(requests_file: pathlib.Path, probe: str, model: str) -> type[BaseHTTPRequestHandler]:
    counter = {"n": 0}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base signature
            return

        def _send(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"unparsed": raw[:200].decode("utf-8", "replace")}
            with lock:
                counter["n"] += 1
                with requests_file.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"n": counter["n"], "path": self.path,
                                             "body": body}) + "\n")
            if "count_tokens" in self.path:
                self._send(200, "application/json", json.dumps({"input_tokens": 1}).encode())
                return
            tools = body.get("tools") if isinstance(body, dict) else None
            names = [t.get("name") for t in tools or [] if isinstance(t, dict)]
            asked = CALL_ID in json.dumps(body.get("messages", []) if isinstance(body, dict) else [])
            if TOOL_SEARCH in names and probe not in names and not asked:
                blocks: list[dict[str, object]] = [{
                    "type": "tool_use", "id": CALL_ID, "name": TOOL_SEARCH,
                    "input": {"query": f"select:{probe}", "max_results": 1},
                }]
                self._send(200, "text/event-stream", stream_turn(blocks, "tool_use", model))
                return
            self._send(200, "text/event-stream", stream_turn([{"type": "text", "text": "ok"}], "end_turn", model))

        def do_GET(self) -> None:
            self._send(404, "application/json", b"{}")

        def do_HEAD(self) -> None:
            self.do_GET()

    return Handler


def main() -> None:
    requests_file, port_file, probe = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
    # The model every answer names — `capprobe` unless the starting leg says otherwise (16zc).
    model = sys.argv[4] if len(sys.argv) > 4 else "capprobe"  # noqa: PLR2004
    threading.Thread(target=_die_with_parent, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(requests_file, probe, model))
    port_file.write_text(str(server.server_address[1]), encoding="utf-8")
    server.serve_forever()


if __name__ == "__main__":
    main()
