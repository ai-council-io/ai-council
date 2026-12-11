#!/usr/bin/env bash
# What the gate's legs share for calling the stand's MCP server as a client would.
#
# NOT an entry point and not a leg: sourced by the legs that call a tool themselves
# (tool-contract-leg.sh, agent-state-leg.sh, origin-line-leg.sh). One definition of WHERE the endpoint is and of HOW
# a call is made, because a leg aimed at another server than the one BASE names reports on the
# wrong stand without an error anywhere.
#
# Not used by worktree-branch-leg.sh, which starts an mcp-server of its own and sends the tree and
# source headers too, nor by chat-mcp-leg.sh and mcp-attribution-leg.sh, which register a client's
# bridge rather than call a tool.

# shellcheck disable=SC2317  # helpers are called from the legs, not fall-through

# Where the MCP endpoint is: named explicitly, or the stack's own published port when the gate
# targets this machine; empty when neither holds — a remote install's MCP port is configuration
# the gate cannot guess, and the caller declares a skip.
smoke_mcp_url() {
  if [ -n "${SMOKE_MCP_URL:-}" ]; then
    printf '%s' "${SMOKE_MCP_URL%/}"
    return 0
  fi
  case "${BASE:-}" in
    http://localhost|http://localhost:*|http://127.0.0.1|http://127.0.0.1:*)
      printf '%s' "http://localhost:8090/mcp" ;;
  esac
  return 0
}

# One `tools/call` with the headers the interactive session bridge sets (ADR-090): the caller's
# token and the client session its hooks report under. Prints the tool's text, `HTTP <code>: …`
# when the server refused, and nothing when the transport failed. Returns 0 always, like every leg
# helper: the smoke runs under `set -euo pipefail`.
smoke_mcp_call() {  # url token session tool json-arguments
  python3 - "$@" <<'PY' 2>/dev/null || true
import json, sys, urllib.error, urllib.request

url, token, session, tool, arguments = sys.argv[1:6]
headers = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "mcp-protocol-version": "2026-07-28",
    # The 2026-07-28 transport carries the method and the tool in headers as well, and the server
    # refuses a request whose headers and body disagree.
    "mcp-method": "tools/call",
    "mcp-name": tool,
    "Authorization": f"Bearer {token}",
    # The release gate's own traffic says so (ai_council_shared.mcp_config.RUN_KIND_HEADER), so
    # MCP Live can show it apart from people and background jobs on the stand it runs against.
    "X-AI-Council-Run-Kind": "smoke",
}
if session:
    headers["X-AI-Council-Session-ID"] = session
body = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
    "params": {"name": tool, "arguments": json.loads(arguments), "_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }},
}).encode()
request = urllib.request.Request(url, data=body, headers=headers)  # noqa: S310
try:
    with urllib.request.urlopen(request, timeout=120) as answer:  # noqa: S310
        raw = answer.read().decode()
        content_type = answer.headers.get("content-type", "")
except urllib.error.HTTPError as exc:
    print(f"HTTP {exc.code}: {exc.read().decode()[:200]}")
    raise SystemExit(0) from None
if content_type.startswith("text/event-stream"):
    raw = next((line[5:].strip() for line in raw.splitlines() if line.startswith("data:")), "{}")
payload = json.loads(raw)
content = payload.get("result", {}).get("content") or []
print(content[0]["text"] if content else json.dumps(payload)[:400])
PY
  return 0
}

# What the server keeps PER MCP SESSION (what the session read, its mode) lives on the connection a session id
# names, and a 2026-07-28 call above has none. These two speak the handshake an interactive client speaks: one
# `initialize`, then every call under the `Mcp-Session-Id` it was given. They send the caller's token and the
# run kind, and deliberately no client session and no tree: the caller is one whose branch nobody measured.

# `smoke_mcp_open <url> <token>` — the id of a new MCP session; nothing when the server gave none.
smoke_mcp_open() {
  python3 - "$@" <<'PY' 2>/dev/null || true
import json, sys, urllib.request

url, token = sys.argv[1:3]
headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
           "mcp-protocol-version": "2025-11-25", "Authorization": f"Bearer {token}",
           "X-AI-Council-Run-Kind": "smoke"}


def post(body, session=None):
    sent = dict(headers, **({"Mcp-Session-Id": session} if session else {}))
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=sent)  # noqa: S310
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310
        answer.read()
        return answer.headers.get("Mcp-Session-Id") or ""


session = post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "smoke-session", "version": "0"}}})
if session:
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
print(session)
PY
  return 0
}

# `smoke_mcp_session_call <url> <token> <session-id> <tool> <json-arguments>` — `tools/call` on that session.
# Prints what `smoke_mcp_call` prints.
smoke_mcp_session_call() {
  python3 - "$@" <<'PY' 2>/dev/null || true
import json, sys, urllib.error, urllib.request

url, token, session, tool, arguments = sys.argv[1:6]
headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
           "mcp-protocol-version": "2025-11-25", "Authorization": f"Bearer {token}",
           "X-AI-Council-Run-Kind": "smoke", "Mcp-Session-Id": session}
body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": tool, "arguments": json.loads(arguments)}}).encode()
request = urllib.request.Request(url, data=body, headers=headers)  # noqa: S310
try:
    with urllib.request.urlopen(request, timeout=120) as answer:  # noqa: S310
        raw = answer.read().decode()
        content_type = answer.headers.get("content-type", "")
except urllib.error.HTTPError as exc:
    print(f"HTTP {exc.code}: {exc.read().decode()[:200]}")
    raise SystemExit(0) from None
if content_type.startswith("text/event-stream"):
    found = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
    raw = next((line for line in found if '"id":1' in line.replace(" ", "")), found[-1] if found else "{}")
payload = json.loads(raw)
content = payload.get("result", {}).get("content") or []
print(content[0]["text"] if content else json.dumps(payload)[:400])
PY
  return 0
}
