#!/usr/bin/env bash
# Gate leg 16ze — MCP: one session's mode never changes another session's tools (ADR-192).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# Production, 2026-09-28..30: `switch_mode` kept its mode in one object per mcp-server process and
# applied it by REMOVING tools from the registry every connection reads. One agent's
# `switch_mode(modes=["review"])` hid the write tools of every user of every company; the server
# declared `tools.listChanged=false` and sent no notification, so clients kept stale lists and met
# `Unknown tool: store_knowledge` (24 switches from 18 sessions of one account, 8 users without
# write tools for hours — knowledge/note/bd43295ec7f845a39649c40068cb2fab). The unit test
# (tests/unit/test_mcp_server/test_one_session_mode_never_reaches_another.py) drives the real server
# in-process; this leg asks the RUNNING container, over the wire a client speaks:
#
#   session A and session B: POST initialize (2025-11-25, the handshake Claude Code speaks)
#   both: tools/list                        -> the control: both list store_knowledge
#   A: tools/call switch_mode ["review"]    -> the SSE answer is read WHOLE, notifications included
#   A and B: tools/list                     -> A narrowed, B untouched
#   A: tools/call store_knowledge           -> only when A no longer lists it; must be refused
#   A: switch_mode [] and DELETE both sessions (cleanup — on a server with the old defect the mode
#      was global, so the reset is what gives the stand's other sessions their tools back)
#
# No credential: tools/list is anonymous on this server (leg 16d measured it), switch_mode touches
# no gateway, and store_knowledge is called only while it is refused.
#
# ## Markers
#
#   tool-view[isolated]       A lost the write tools, B kept every one of them
#   tool-view[notified]       initialize declares tools.listChanged AND the answer to switch_mode
#                             carries notifications/tools/list_changed
#   tool-view[refusal-named]  A's call to a tool its mode hid is refused naming the mode, not
#                             "Unknown tool"
#
# ## How to see it red
#
#   against a server with the process-wide mode (any image before ADR-192)
#                                          -> all three: B loses 15 tools, listChanged false,
#                                             "Unknown tool: store_knowledge"
#   SMOKE_MCP_URL=http://127.0.0.1:9/mcp   -> isolated, with the transport error; the rest NOT judged
# and offline, one broken behaviour at a time against a stub, with the real server over real HTTP
# as the control: tests/unit/test_release_gate/test_the_tool_view_leg_sees_a_global_mode.py
#
# ## What it cannot see
#
# Whether a CLIENT re-reads its list on the notification — that is the client's behaviour. The
# stdio bridge forwards everything in the SSE answer to a POST (`council-hooks mcp-bridge`), and the
# notification rides exactly that answer; Claude Code acting on it was measured by a live session,
# not by this leg. Nor does it see clients of MCP 2026-07-28 over HTTP, which have no session and
# are refused a mode by design.
#
# A gate aimed at a remote install with no SMOKE_MCP_URL declares the skip: the MCP port is
# configuration the gate cannot guess, not the subject.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo pipefail`,
# so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-mcp-lib.sh"

# Speaks the protocol as two clients and writes a verdict to "$2" as JSON — never to stdout, which
# this gate shares with everything it runs. Exit status is always 0; a failure is a field.
_tool_view_probe() {
  python3 - "$1" "$2" <<'PY' || true
import json
import sys
import urllib.error
import urllib.request

url, out = sys.argv[1], sys.argv[2]
PROTOCOL = "2025-11-25"
HIDDEN = "store_knowledge"
verdict = {"error": None, "declared": None, "a_before": [], "b_before": [], "a_review": [],
           "b_during": [], "switch_methods": [], "switch_text": "", "hidden_call": None,
           "cleanup": None}


def request(method, body=None, session=None):
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream",
               "mcp-protocol-version": PROTOCOL}
    if session:
        headers["Mcp-Session-Id"] = session
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data, headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as response:  # noqa: S310 — the gate's own URL
        return response.headers.get("Mcp-Session-Id"), response.read().decode()


def messages(text):
    """Every JSON-RPC message in an answer — an SSE stream is read whole, not just its last line."""
    lines = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
    found = [json.loads(line) for line in lines if line]
    if not found and text.strip():
        found = [json.loads(text)]
    return found


def answer(found, request_id):
    for message in found:
        if message.get("id") == request_id:
            if message.get("error"):
                raise ValueError(f"request {request_id} answered an error: {message['error']}")
            return message.get("result") or {}
    raise ValueError(f"no answer to request {request_id}")


def open_session(name):
    sid, text = request("POST", {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": PROTOCOL, "capabilities": {},
        "clientInfo": {"name": f"smoke-tool-view-{name}", "version": "0"}}})
    request("POST", {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    return sid, answer(messages(text), 0)


def list_tools(sid, request_id):
    _, text = request("POST", {"jsonrpc": "2.0", "id": request_id, "method": "tools/list",
                               "params": {}}, sid)
    return sorted(tool.get("name", "?") for tool in answer(messages(text), request_id).get("tools", []))


def call(sid, request_id, tool, arguments):
    _, text = request("POST", {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                               "params": {"name": tool, "arguments": arguments}}, sid)
    found = messages(text)
    result = answer(found, request_id)
    content = result.get("content") or []
    text_out = content[0].get("text", "") if content else ""
    return found, bool(result.get("isError")), text_out


a = b = None
try:
    a, a_init = open_session("a")
    b, _ = open_session("b")
    tools_capability = (a_init.get("capabilities") or {}).get("tools") or {}
    verdict["declared"] = bool(tools_capability.get("listChanged"))
    verdict["a_before"] = list_tools(a, 1)
    verdict["b_before"] = list_tools(b, 1)
    found, _, verdict["switch_text"] = call(a, 2, "switch_mode", {"modes": ["review"]})
    verdict["switch_methods"] = [m["method"] for m in found if "method" in m]
    verdict["a_review"] = list_tools(a, 3)
    verdict["b_during"] = list_tools(b, 2)
    if HIDDEN not in verdict["a_review"]:
        # Called ONLY while A no longer lists it: on a server that ignored the switch this would
        # be a real write into the stand.
        _, is_error, text_out = call(a, 4, HIDDEN, {
            "title": "smoke tool-view probe", "content": "never stored", "project": "smoke-tool-view"})
        verdict["hidden_call"] = {"is_error": is_error, "text": text_out}
except urllib.error.HTTPError as exc:
    verdict["error"] = f"HTTP {exc.code} {exc.reason}"
except Exception as exc:  # noqa: BLE001 — every failure is a verdict the leg prints, never a crash
    verdict["error"] = f"{type(exc).__name__}: {exc}"
finally:
    cleanup = []
    if a:
        try:
            call(a, 9, "switch_mode", {"modes": []})
            cleanup.append("reset")
        except Exception as exc:  # noqa: BLE001
            cleanup.append(f"reset failed: {exc}")
    for sid in (a, b):
        if sid:
            try:
                request("DELETE", None, sid)
                cleanup.append("closed")
            except Exception as exc:  # noqa: BLE001 — a server may refuse DELETE; the reset matters more
                cleanup.append(f"close refused: {exc}")
    verdict["cleanup"] = cleanup

with open(out, "w", encoding="utf-8") as handle:
    json.dump(verdict, handle)
PY
  return 0
}

# One judgement over the verdict, printed as "status<TAB>detail". Never fails the shell.
_tool_view_judge() {
  python3 - "$1" "$2" <<'PY' 2>/dev/null || true
import json
import sys

verdict = json.load(open(sys.argv[1], encoding="utf-8"))
question = sys.argv[2]
hidden = "store_knowledge"

if question == "error":
    print(verdict.get("error") or "")
elif question == "isolated":
    before, during = verdict["b_before"], verdict["b_during"]
    if hidden not in verdict["a_before"] or hidden not in before:
        print(f"FAIL\tthe control failed: {hidden} was not listed before the switch "
              f"(A {len(verdict['a_before'])} tools, B {len(before)})")
    elif hidden in verdict["a_review"]:
        print(f"FAIL\tthe switching session still lists {hidden} after switch_mode([\"review\"]) — "
              f"nothing was narrowed, so isolation proves nothing (answer: {verdict['switch_text'][:160]!r})")
    elif during != before:
        lost = sorted(set(before) - set(during))
        print(f"FAIL\tsession B lost {len(lost)} tool(s) when session A switched modes: {', '.join(lost)}")
    else:
        narrowed = len(verdict["a_before"]) - len(verdict["a_review"])
        print(f"PASS\tA dropped {narrowed} tool(s) for review, B kept all {len(before)}")
elif question == "notified":
    declared = verdict.get("declared")
    heard = "notifications/tools/list_changed" in verdict.get("switch_methods", [])
    if declared and heard:
        print("PASS\tinitialize declares tools.listChanged and the switch answer carries the notification")
    else:
        missing = []
        if not declared:
            missing.append("initialize declares tools.listChanged=false")
        if not heard:
            missing.append("the answer to switch_mode carried no notifications/tools/list_changed "
                           f"(messages: {verdict.get('switch_methods') or 'none'})")
        print("FAIL\t" + "; ".join(missing))
elif question == "refusal":
    call = verdict.get("hidden_call")
    if call is None:
        print("SKIP\tnot judged: the switching session was never narrowed")
    elif call["is_error"] and "review" in call["text"] and "Unknown tool" not in call["text"]:
        print(f"PASS\trefused naming the mode: {call['text'][:120]!r}")
    else:
        print(f"FAIL\trefusal does not name the mode (isError={call['is_error']}): {call['text'][:200]!r}")
elif question == "cleanup":
    print(", ".join(verdict.get("cleanup") or []) or "nothing to clean")
PY
  return 0
}

_tool_view_report() {  # marker judgement
  local marker="$1" judgement="$2" status detail
  status="${judgement%%$'\t'*}"
  detail="${judgement#*$'\t'}"
  case "$status" in
    PASS)
      c green "  PASS  $marker: $detail"
      PASS=$((PASS + 1))
      ;;
    SKIP)
      c yellow "        $marker $detail"
      ;;
    *)
      c red "  FAIL  $marker: ${detail:-the judge printed nothing}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - $marker: ${detail:-no judgement}"
      ;;
  esac
  return 0
}

tool_view_leg() {
  local url="" tmp="" verdict="" error=""

  url="$(smoke_mcp_url)"
  if [ -z "$url" ]; then
    warn "tool view leg skipped" \
      "the gate targets $BASE and SMOKE_MCP_URL is not set — whether one session's mode reaches another is UNVERIFIED"
    return 0
  fi

  tmp="$(mktemp -d)"
  verdict="$tmp/verdict.json"
  _tool_view_probe "$url" "$verdict"
  if [ ! -s "$verdict" ]; then
    c red "  FAIL  tool-view[isolated]: the probe of $url wrote no verdict (python3 missing or crashed)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-view[isolated]: no verdict from the probe of $url"
    rm -rf "$tmp" 2>/dev/null || true
    return 0
  fi

  error="$(_tool_view_judge "$verdict" error)"
  if [ -n "$error" ]; then
    c red "  FAIL  tool-view[isolated]: the two-session dialogue with $url broke — $error"
    c red "        notified and refusal-named were NOT judged: there was no dialogue to read"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-view[isolated]: $error"
    rm -rf "$tmp" 2>/dev/null || true
    return 0
  fi

  _tool_view_report "tool-view[isolated]" "$(_tool_view_judge "$verdict" isolated)"
  _tool_view_report "tool-view[notified]" "$(_tool_view_judge "$verdict" notified)"
  _tool_view_report "tool-view[refusal-named]" "$(_tool_view_judge "$verdict" refusal)"
  c yellow "        cleanup: $(_tool_view_judge "$verdict" cleanup)"
  rm -rf "$tmp" 2>/dev/null || true
  return 0
}
