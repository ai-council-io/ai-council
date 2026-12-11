"""One MCP tool over stdio, whose texts are longer than any client cap and say where they were cut.

Reached from smoke leg 16zb (scripts/internal/client-cap-leg.sh): the leg names this file in the
throwaway `--mcp-config` it hands the real `claude`, and the client starts it. Bare JSON-RPC over
stdin/stdout, no SDK — nothing between this file and the client decides what the tool looks like.

Both texts carry a mark closing every hundredth character — `[D2000]` ends character 2 000 of the
description, `[P2000]` of the parameter's — so a person reading a cut tail sees where it was cut
without counting. The leg's judge (`judge.py`) imports the texts from here and reads the kept length
exactly, as the longest prefix the client passed on unchanged. They are ASCII, so a character here
is also a UTF-16 code unit, the unit a JavaScript client measures in.
"""

from __future__ import annotations

import json
import sys

#: Longer than any cap a client is known to apply (Claude Code: 2 048, measured 2026-09-23), so that
#: "arrived whole" means "the cap, if there is one, lies above this length".
TEXT_LENGTH = 6000
TOOL_NAME = "cap_probe"
PARAMETER = "value"


def marked(lead: str, prefix: str, total: int) -> str:
    """`lead`, then filler, with `[<prefix>NNNN]` closing every hundredth character."""
    blocks = []
    for index in range(total // 100):
        mark = f"[{prefix}{(index + 1) * 100:04d}]"
        head = lead if index == 0 else ""
        blocks.append(head + "x" * (100 - len(head) - len(mark)) + mark)
    return "".join(blocks)


DESCRIPTION = marked("Call to measure how much of a tool description the client delivers. ", "D",
                     TEXT_LENGTH)
PARAMETER_DESCRIPTION = marked("Any text. ", "P", TEXT_LENGTH)
TOOL = {
    "name": TOOL_NAME,
    "description": DESCRIPTION,
    "inputSchema": {
        "type": "object",
        "properties": {PARAMETER: {"type": "string", "description": PARAMETER_DESCRIPTION}},
    },
}


def _reply(message_id: object, result: dict[str, object]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message_id, "result": result}) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        if "id" not in message:
            continue  # a notification: nothing to answer
        method = message.get("method")
        if method == "initialize":
            requested = (message.get("params") or {}).get("protocolVersion", "2024-11-05")
            _reply(message["id"], {"protocolVersion": requested, "capabilities": {"tools": {}},
                                   "serverInfo": {"name": "capprobe", "version": "0"}})
        elif method == "tools/list":
            _reply(message["id"], {"tools": [TOOL]})
        elif method == "tools/call":
            _reply(message["id"], {"content": [{"type": "text", "text": "ok"}]})
        else:
            _reply(message["id"], {})


if __name__ == "__main__":
    main()
