#!/usr/bin/env bash
# Gate leg 16d — MCP: the running server hands every tool's contract to the client whole.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# Claude Code delivers at most 2 048 characters of an MCP tool's DESCRIPTION — a JavaScript string
# length, the rest replaced by "… [truncated]" — and the input SCHEMA whole, property descriptions
# included (measured 2026-09-23). Until that day every parameter's documentation sat at the end of
# a docstring, past the cut on six tools, and a customer's agent had to assemble a format from three
# consecutive refusals (ADR-140). At start-up `mcp_server/tool_contract.py` now moves each `Args:`
# entry into its property's schema description, and the unit gate
# (tests/unit/test_mcp_server/test_every_tool_contract_reaches_the_client.py) checks that on a
# server it builds itself. What that gate cannot see is the CONTAINER: an image started through
# another entry point, under another profile, or with a start-up pass reordered publishes whatever
# it publishes. So this leg asks the running server, over the protocol a client speaks:
#
#   POST initialize                 -> a session id
#   POST notifications/initialized
#   POST tools/list                 -> every tool as the client receives it
#
# `tools/list` needs no credential on this server (measured: an absent and a bogus bearer both get
# the full listing), so there is no token to find and no skip for lacking one.
#
# ## Markers
#
#   tool-contract[listed]                tools/list answered, with at least the floor of tools
#   tool-contract[descriptions-fit]      no description is longer than the client delivers
#   tool-contract[parameters-described]  every parameter carries a description in the schema, and
#                                        no description still carries its `Args:` block
#
# ## How to see it red
#
#   SMOKE_TOOL_CONTRACT_CAP=100            -> descriptions-fit, naming every tool over 100
#   SMOKE_TOOL_CONTRACT_CAP=x              -> descriptions-fit: no cap to judge by (the other two
#                                             are still judged — neither depends on the cap)
#   SMOKE_MCP_URL=http://127.0.0.1:9/mcp   -> listed, with the transport error
#   a server started without the contract pass (e.g. `_bootstrap_tool_contract` removed from
#   `main()`)                              -> parameters-described and descriptions-fit
# and offline, against the real server's own listing served by a stub and broken one way at a time:
# tests/unit/test_release_gate/test_the_tool_contract_leg_reads_what_the_client_reads.py
#
# ## What it cannot see
#
# The CLIENT changing its cap. The cap is read from `CLIENT_DESCRIPTION_CAP` in tool_contract.py —
# a number measured on one client, Claude Code, on one day; if a client version delivers less, this
# leg and the unit gate stay green together. Leg 16zb (client-cap-leg.sh) asks the client itself:
# it runs the real `claude -p` against a recording stand-in and fails when the client keeps fewer
# characters than that number, or stops delivering the schema whole. Nor does this leg judge
# whether a description is TRUE, or other clients' caps (Gemini CLI receives this server's MCP
# config too, and nothing asks it).
# A gate aimed at a remote install with no SMOKE_MCP_URL declares the skip: the MCP port is
# configuration the gate cannot guess, not the subject.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo pipefail`,
# so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-mcp-lib.sh"

# Where the MCP endpoint is — the rule every leg that calls a tool shares (smoke-mcp-lib.sh).
_tool_contract_mcp_url() {
  smoke_mcp_url
}

# The cap the leg judges against: the knob when set, otherwise the constant the server itself is
# built around — read from its source, so the two cannot drift apart. Empty when unreadable.
_tool_contract_cap() {
  if [ -n "${SMOKE_TOOL_CONTRACT_CAP:-}" ]; then
    printf '%s' "$SMOKE_TOOL_CONTRACT_CAP"
    return 0
  fi
  local source_file
  source_file="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/services/mcp-server/src/mcp_server/tool_contract.py"
  sed -n 's/^CLIENT_DESCRIPTION_CAP = \([0-9][0-9]*\).*/\1/p' "$source_file" 2>/dev/null | head -n 1 || true
  return 0
}

# Speaks the protocol and writes a verdict to "$2" as JSON — never to stdout, which this gate
# shares with everything it runs. Exit status is always 0; a failure is a field of the verdict.
_tool_contract_probe() {
  python3 - "$1" "$2" "$3" <<'PY' || true
import json
import sys
import urllib.error
import urllib.request

url, out, cap = sys.argv[1], sys.argv[2], int(sys.argv[3])
verdict = {"error": None, "tools": 0, "over": [], "bare": [], "args": [], "longest": None,
           "parameters": 0}


def post(body, session=None):
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream",
               "mcp-protocol-version": "2025-11-25"}
    if session:
        headers["Mcp-Session-Id"] = session
    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 — the gate's own URL
        return response.headers.get("Mcp-Session-Id"), response.read().decode()


def payload(text):
    lines = [line[6:] for line in text.splitlines() if line.startswith("data: ")]
    return json.loads(lines[-1] if lines else text)


def units(text):
    """Length as the client measures it: UTF-16 code units, a JavaScript string's length."""
    return len(text.encode("utf-16-le")) // 2


try:
    session, _ = post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "smoke-tool-contract", "version": "0"}}})
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
    _, text = post({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, session)
    answer = payload(text)
    if answer.get("error"):
        raise ValueError(f"tools/list answered an error: {answer['error']}")
    tools = (answer.get("result") or {}).get("tools") if isinstance(answer, dict) else None
    if not isinstance(tools, list):
        raise ValueError(f"tools/list answered no tool list: {text[:200]!r}")
    tools = [tool for tool in tools if isinstance(tool, dict)]
except urllib.error.HTTPError as exc:
    verdict["error"] = f"HTTP {exc.code} {exc.reason}"
    tools = []
except Exception as exc:  # noqa: BLE001 — every failure is a verdict the leg prints, never a crash
    verdict["error"] = f"{type(exc).__name__}: {exc}"
    tools = []

verdict["tools"] = len(tools)
for tool in tools:
    name = tool.get("name", "?")
    description = tool.get("description") or ""
    length = units(description)
    if verdict["longest"] is None or length > verdict["longest"][1]:
        verdict["longest"] = [name, length]
    if length > cap:
        verdict["over"].append(f"{name}={length}")
    if any(line.strip() == "Args:" for line in description.splitlines()):
        verdict["args"].append(name)
    properties = (tool.get("inputSchema") or {}).get("properties") or {}
    for parameter, spec in properties.items():
        verdict["parameters"] += 1
        if not (isinstance(spec, dict) and str(spec.get("description") or "").strip()):
            verdict["bare"].append(f"{name}.{parameter}")

with open(out, "w", encoding="utf-8") as handle:
    json.dump(verdict, handle)
PY
  return 0
}

# One field of the verdict, printed plainly: numbers and joined lists, "" when absent.
_tool_contract_field() {
  python3 - "$1" "$2" <<'PY' 2>/dev/null || true
import json
import sys

value = json.load(open(sys.argv[1], encoding="utf-8")).get(sys.argv[2])
if isinstance(value, list):
    print(", ".join(str(item) for item in value) if sys.argv[2] != "longest" else
          (f"{value[0]} ({value[1]})" if value else ""))
elif value is not None:
    print(value)
PY
  return 0
}

tool_contract_leg() {
  local url="" cap="" cap_known=0 floor tmp="" verdict="" error="" count="" over="" bare=""
  local args="" longest="" parameters=""
  floor="${SMOKE_TOOL_CONTRACT_MIN_TOOLS:-5}"

  url="$(_tool_contract_mcp_url)"
  if [ -z "$url" ]; then
    warn "tool contract leg skipped" \
      "the gate targets $BASE and SMOKE_MCP_URL is not set — what the deployed server hands a client is UNVERIFIED"
    return 0
  fi

  # No cap means descriptions-fit has nothing to judge by, and it FAILS below. The probe still runs:
  # whether tools/list answers and whether parameters are described do not depend on the cap.
  cap="$(_tool_contract_cap)"
  if [[ "$cap" =~ ^[0-9]+$ ]]; then
    cap_known=1
  else
    cap_known=0
    cap=0
  fi

  tmp="$(mktemp -d)"
  verdict="$tmp/verdict.json"
  _tool_contract_probe "$url" "$verdict" "$cap"
  if [ ! -s "$verdict" ]; then
    c red "  FAIL  tool-contract[listed]: the probe of $url wrote no verdict (python3 missing or crashed)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-contract[listed]: no verdict from the probe of $url"
    rm -rf "$tmp" 2>/dev/null || true
    return 0
  fi

  error="$(_tool_contract_field "$verdict" error)"
  count="$(_tool_contract_field "$verdict" tools)"
  over="$(_tool_contract_field "$verdict" over)"
  bare="$(_tool_contract_field "$verdict" bare)"
  args="$(_tool_contract_field "$verdict" args)"
  longest="$(_tool_contract_field "$verdict" longest)"
  parameters="$(_tool_contract_field "$verdict" parameters)"
  rm -rf "$tmp" 2>/dev/null || true

  if [ -n "$error" ] || ! [[ "${count:-0}" =~ ^[0-9]+$ ]] || [ "${count:-0}" -lt "$floor" ]; then
    c red "  FAIL  tool-contract[listed]: tools/list at $url gave ${count:-0} tool(s), the floor is $floor${error:+ — $error}"
    c red "        descriptions-fit and parameters-described were NOT judged: there was nothing to read"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-contract[listed]: ${count:-0} tool(s) from $url${error:+ ($error)}"
    return 0
  fi
  c green "  PASS  tool-contract[listed]: tools/list at $url answered with $count tools"
  PASS=$((PASS + 1))

  if [ "$cap_known" = "0" ]; then
    c red "  FAIL  tool-contract[descriptions-fit]: no cap to judge by — CLIENT_DESCRIPTION_CAP could not be read from services/mcp-server/src/mcp_server/tool_contract.py, and SMOKE_TOOL_CONTRACT_CAP (${SMOKE_TOOL_CONTRACT_CAP:-unset}) is not a number; the longest description is $longest"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-contract[descriptions-fit]: no cap to judge by"
  elif [ -z "$over" ]; then
    c green "  PASS  tool-contract[descriptions-fit]: every description fits the $cap characters the client delivers (longest: $longest)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  tool-contract[descriptions-fit]: over the $cap characters the client delivers — the tail is cut before any model reads it: $over"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-contract[descriptions-fit]: $over"
  fi

  if [ -z "$bare" ] && [ -z "$args" ]; then
    c green "  PASS  tool-contract[parameters-described]: all $parameters parameters of $count tools carry a description, and no description keeps an Args: block"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  tool-contract[parameters-described]: the contract pass did not reach what this server publishes${bare:+ — parameters with no description: $bare}${args:+ — descriptions still carrying Args: $args}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tool-contract[parameters-described]:${bare:+ bare $bare}${args:+ args $args}"
  fi
  return 0
}
