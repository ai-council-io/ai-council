#!/usr/bin/env python3
"""A scripted stand-in for `claude -p`, so the answered-by leg (16zc) can be driven offline.

It does what the leg needs the real client to do: send the Messages API the model ``--model``
asked for, read the streamed answer, and print the run as ``--output-format stream-json`` does —
an ``init`` event echoing the request, an ``assistant`` event naming the model the ANSWER named
(`message_start.message.model`), and a ``result`` event. That is the shape measured on claude
2.1.281 against the same stand-in (ADR-166).

Each switch breaks the one thing the leg judges:

    ANSWERING_CLIENT_ECHOES_REQUEST=1   the assistant event names the REQUESTED model — a client
                                        that stopped carrying the endpoint's word
    ANSWERING_CLIENT_SILENT=1           no assistant event at all

Stdlib only: the leg execs it as a bare binary named by SMOKE_CLAUDE_BIN.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request


def _answered_model(base_url: str, model: str) -> str:
    body = json.dumps({
        "model": model, "max_tokens": 16, "stream": True,
        "messages": [{"role": "user", "content": "Reply with the word ok."}],
    }).encode()
    request = urllib.request.Request(
        f"{base_url}/v1/messages", data=body, headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 — a local stand-in
        for raw in answer.read().decode().splitlines():
            if not raw.startswith("data: "):
                continue
            event = json.loads(raw[len("data: "):])
            if event.get("type") == "message_start":
                return str(event["message"]["model"])
    return ""


def main() -> None:
    args = sys.argv[1:]
    if "--version" in args:
        print("9.9.9 (Claude Code)")
        return
    model = args[args.index("--model") + 1]
    answered = _answered_model(os.environ["ANTHROPIC_BASE_URL"], model)
    if os.environ.get("ANSWERING_CLIENT_ECHOES_REQUEST") == "1":
        answered = model
    print(json.dumps({"type": "system", "subtype": "init", "model": model}))
    if os.environ.get("ANSWERING_CLIENT_SILENT") != "1":
        print(json.dumps({
            "type": "assistant",
            "message": {"model": answered, "role": "assistant",
                        "content": [{"type": "text", "text": "ok"}]},
        }))
    print(json.dumps({
        "type": "result", "subtype": "success", "is_error": False, "result": "ok",
        "modelUsage": {model: {}},
    }))


if __name__ == "__main__":
    main()
