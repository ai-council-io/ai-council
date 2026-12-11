#!/usr/bin/env python3
"""A scripted stand-in for `claude -p`, so the client-cap leg (16zb) can be driven offline.

It does what the leg needs the real client to do and nothing more: read `--mcp-config`, start the
stdio server named there, list its tools, and send the Anthropic Messages API the request a client
would — on the road `ENABLE_TOOL_SEARCH` selects — with the tool's texts cut the way a test asks.
The leg's other parts stay real: its stand-in API, its probe server, its judge.

The two roads, as the real client (2.1.280) takes them against a base URL that is not Anthropic's:

    ENABLE_TOOL_SEARCH=false   one request; the tool rides in `tools[]`
    ENABLE_TOOL_SEARCH=true    the first request offers ToolSearch only; when the answer calls it,
                               a second request carries the tool in `tools[]` with `defer_loading`
                               and a `tool_reference` result

Each switch breaks ONE thing the leg judges:

    CAP_CLIENT_DESCRIPTION_CUT=<n>|none   keep n characters of the description, then "… [truncated]"
                                          (default 2048, the real client's number)
    CAP_CLIENT_SCHEMA_CUT=<n>|none        the same for every property description (default none)
    CAP_CLIENT_NO_TOOL=1                  never hand the MCP tool to the model, on either road
    CAP_CLIENT_NO_TOOL_ON=<road>          never hand it over on that road only
    CAP_CLIENT_IGNORES_SWITCH=1           take the direct road whatever ENABLE_TOOL_SEARCH says
    CAP_CLIENT_ENV_REPORT=<path>          append what this process was started with (HOME, cwd,
                                          which credential variables it could see) as JSON lines

Stdlib only: the leg execs it as a bare binary named by SMOKE_CLAUDE_BIN.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from typing import Any

SUFFIX = "… [truncated]"
TOOL_SEARCH = {
    "name": "ToolSearch",
    "description": "Fetches full schema definitions for deferred tools.",
    "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
}
_CREDENTIALS = ("ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR")


def _cut(text: str, setting: str) -> str:
    if setting == "none":
        return text
    keep = int(setting)
    return text if len(text) <= keep else text[:keep] + SUFFIX


def _list_tools(config_path: str) -> list[dict[str, Any]]:
    """Start every stdio server in the config and return its tools, named the way the client names
    them for the model: `mcp__<server>__<tool>`."""
    with open(config_path, encoding="utf-8") as handle:
        servers = json.load(handle)["mcpServers"]
    tools: list[dict[str, Any]] = []
    for server_name, spec in servers.items():
        proc = subprocess.Popen(
            [spec["command"], *spec.get("args", [])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        assert proc.stdin is not None and proc.stdout is not None
        for message in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "scripted-cap-client", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ):
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
        listed: list[dict[str, Any]] = []
        for line in proc.stdout:
            reply = json.loads(line)
            if reply.get("id") == 2:
                listed = reply["result"]["tools"]
                break
        proc.stdin.close()
        proc.wait(timeout=10)
        for tool in listed:
            schema = json.loads(json.dumps(tool.get("inputSchema") or {}))
            for spec_ in (schema.get("properties") or {}).values():
                if isinstance(spec_, dict) and "description" in spec_:
                    spec_["description"] = _cut(
                        spec_["description"], os.environ.get("CAP_CLIENT_SCHEMA_CUT", "none"),
                    )
            tools.append({
                "name": f"mcp__{server_name}__{tool['name']}",
                "description": _cut(
                    tool.get("description") or "",
                    os.environ.get("CAP_CLIENT_DESCRIPTION_CUT", "2048"),
                ),
                "input_schema": schema,
            })
    return tools


def _ask(body: dict[str, Any]) -> str:
    request = urllib.request.Request(
        os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages?beta=true",
        data=json.dumps(body).encode(),
        headers={
            "content-type": "application/json",
            # A client sends its credential as a header; the stand-in must never write it down.
            "x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""),
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 — the leg's own stand-in
        return response.read().decode("utf-8", "replace")


def _tool_search_call(answer: str) -> str:
    """The id of a ToolSearch call in a streamed answer, or "" when the answer made none."""
    for line in answer.splitlines():
        if not line.startswith("data: "):
            continue
        event = json.loads(line[6:])
        block = event.get("content_block") or {}
        if block.get("type") == "tool_use" and block.get("name") == "ToolSearch":
            return str(block.get("id"))
    return ""


def _report_env() -> None:
    path = os.environ.get("CAP_CLIENT_ENV_REPORT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "home": os.environ.get("HOME", ""),
            "cwd": os.getcwd(),
            "credentials_seen": sorted(name for name in _CREDENTIALS if name in os.environ),
            "enable_tool_search": os.environ.get("ENABLE_TOOL_SEARCH"),
        }) + "\n")


def main() -> int:
    argv = sys.argv[1:]
    if "--version" in argv:
        print("9.9.9 (Scripted Cap Client)")
        return 0
    _report_env()
    config = argv[argv.index("--mcp-config") + 1]
    tools = _list_tools(config)
    deferred = (os.environ.get("ENABLE_TOOL_SEARCH") == "true"
                and os.environ.get("CAP_CLIENT_IGNORES_SWITCH") != "1")
    road = "deferred" if deferred else "direct"
    if os.environ.get("CAP_CLIENT_NO_TOOL") == "1" or os.environ.get("CAP_CLIENT_NO_TOOL_ON") == road:
        tools = []
    prompt = {"role": "user", "content": [{"type": "text", "text": "reply with the word ok"}]}

    if not deferred:
        _ask({"model": "scripted", "messages": [prompt], "tools": tools})
    else:
        answer = _ask({"model": "scripted", "messages": [prompt], "tools": [TOOL_SEARCH]})
        call = _tool_search_call(answer)
        if call:
            _ask({
                "model": "scripted",
                "tools": [TOOL_SEARCH, *({**tool, "defer_loading": True} for tool in tools)],
                "messages": [
                    prompt,
                    {"role": "assistant", "content": [
                        {"type": "tool_use", "id": call, "name": "ToolSearch", "input": {}}]},
                    {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": call, "content": [
                            {"type": "tool_reference", "tool_name": tool["name"]}
                            for tool in tools]}]},
                ],
            })
    print(json.dumps({"type": "result", "subtype": "success", "result": "ok"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
