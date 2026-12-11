#!/usr/bin/env bash
# Gate leg 16zb — MCP: the client still cuts a tool description where the server expects it to,
# and still hands the model the input schema whole.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# ADR-140 rests on two measurements of ONE client, taken 2026-09-23: Claude Code hands a model at
# most 2 048 characters of an MCP tool's description (a JavaScript string length, the tail replaced
# by "… [truncated]"), and the input schema whole, property descriptions included. The server is
# built around the first — `CLIENT_DESCRIPTION_CAP` in services/mcp-server/src/mcp_server/
# tool_contract.py, which the unit gate and leg 16d hold every description under — and leans on the
# second: each parameter's documentation was moved out of the docstring and into its schema
# property. Both gates judge the SERVER against the number; nothing judged the number against the
# client. A client release that cut at 1 024, or began cutting schema descriptions, would leave
# both gates green while every model again lost the tail of every long description — the failure
# ADR-140 closed. ADR-148 adds this leg.
#
# So it asks the client itself. It runs the real `claude -p` with one MCP server — a probe whose
# tool carries a description and a parameter description longer than any cap, marked every hundred
# characters (client-cap/probe_mcp_server.py) — against a recording stand-in for the Anthropic
# Messages API (client-cap/fake_messages_api.py), and reads the tool definition out of the requests
# the client sends. Those requests ARE what the model reads. Twice, because the client has two
# roads, measured on 2.1.280:
#
#   direct     ENABLE_TOOL_SEARCH=false: the tool rides in `tools[]` of the first request (also
#              the client's default for a base URL that is not Anthropic's)
#   deferred   ENABLE_TOOL_SEARCH=true: the first request offers only ToolSearch, the stand-in calls
#              it, and the tool arrives in `tools[]` of the next request with `defer_loading` — the
#              road a real install takes with this server's sixty tools
#
# Nothing reaches the network or the machine's own sign-in: each run gets a HOME and a working
# directory of its own, a dummy API key, `--strict-mcp-config`, and none of the credential variables
# of the gate's environment; the stand-in writes down request BODIES only, never headers.
#
# ## Markers
#
#   client-cap[measured]         on both roads the client ran and handed the probe tool to the model
#                                in that road's shape; the two below are judged on the roads that
#                                were measured, and say which
#   client-cap[cut-at-contract]  the description kept at least CLIENT_DESCRIPTION_CAP characters on
#                                every road. Keeping MORE is a declared drift (WARN), not a failure:
#                                every description the server publishes still arrives whole
#   client-cap[schema-whole]     the parameter's description arrived whole on every road
#
# ## How to see it red
#
#   SMOKE_CLIENT_CAP_EXPECTED=4096   -> cut-at-contract: the client keeps 2 048, fewer than claimed
#   SMOKE_CLAUDE_BIN=/bin/false      -> measured on both roads, with the client's exit status; the
#                                       other two are NOT judged
# and offline, against a scripted client broken one way at a time — cutting at 1 024, cutting the
# schema, losing the tool on one road, ignoring the road switch:
# tests/unit/test_release_gate/test_the_client_cap_leg_measures_the_client.py
#
# ## What it cannot see
#
# One client: the `claude` installed where the gate runs, whose version the verdict names. An agent
# VM or a person's laptop may run another version, and Gemini CLI or Cursor, which receive this
# server's configuration too, are not asked at all. It measures what the client SENDS, not what the
# model makes of it. And a client that changes how tools reach the model — a third road, a renamed
# ToolSearch — fails `measured` rather than being understood: that red means "look", not "the cap
# moved". Without a `claude` binary the leg declares the skip.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo pipefail`,
# so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# The tool as the client names it for the model: `mcp__<server>__<tool>`, the server named by the
# config this leg writes and the tool by client-cap/probe_mcp_server.py.
_CLIENT_CAP_TOOL="mcp__capprobe__cap_probe"

# The binary the leg drives: the knob when set, else whatever `claude` resolves to. Empty when none.
_client_cap_bin() {
  if [ -n "${SMOKE_CLAUDE_BIN:-}" ]; then
    printf '%s' "$SMOKE_CLAUDE_BIN"
    return 0
  fi
  command -v claude 2>/dev/null || true
  return 0
}

# The cap the leg judges against: the knob when set, otherwise the constant the server is built
# around — read from its source, as leg 16d reads it, so the two cannot drift apart.
_client_cap_expected() {
  if [ -n "${SMOKE_CLIENT_CAP_EXPECTED:-}" ]; then
    printf '%s' "$SMOKE_CLIENT_CAP_EXPECTED"
    return 0
  fi
  local source_file
  source_file="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/services/mcp-server/src/mcp_server/tool_contract.py"
  sed -n 's/^CLIENT_DESCRIPTION_CAP = \([0-9][0-9]*\).*/\1/p' "$source_file" 2>/dev/null | head -n 1 || true
  return 0
}

# Runs the client once on one road. $1 road name, $2 ENABLE_TOOL_SEARCH value, $3 work dir,
# $4 binary, $5 helpers dir. Leaves requests.jsonl, rc, client.out and client.err under $3/$1;
# a failure is what those files say, never this function's status.
_client_cap_drive() {
  local road="$1" switch="$2" work="$3" bin="$4" helpers="$5" dir fake_pid=0 port="" rc=0 i
  dir="$work/$road"
  mkdir -p "$dir/home" "$dir/cwd"
  python3 "$helpers/fake_messages_api.py" "$dir/requests.jsonl" "$dir/port" "$_CLIENT_CAP_TOOL" \
    >"$dir/stand-in.log" 2>&1 &
  fake_pid=$!
  for i in $(seq 1 100); do
    [ -s "$dir/port" ] && break
    sleep 0.1
  done
  port="$(cat "$dir/port" 2>/dev/null || true)"
  if [ -z "$port" ]; then
    printf 'the recording stand-in did not start: %s' "$(head -c 200 "$dir/stand-in.log" 2>/dev/null)" \
      > "$dir/client.err"
    echo 97 > "$dir/rc"
    kill "$fake_pid" 2>/dev/null || true
    return 0
  fi
  printf '{"mcpServers":{"capprobe":{"command":"%s","args":["%s"]}}}\n' \
    "$(command -v python3)" "$helpers/probe_mcp_server.py" > "$dir/probe.json"

  # One command in the subshell and its status is the subshell's: nothing here leans on `set -e`,
  # which a `||` would suspend.
  ( cd "$dir/cwd" && env \
      -u ANTHROPIC_AUTH_TOKEN -u CLAUDE_CODE_OAUTH_TOKEN -u CLAUDE_CONFIG_DIR \
      -u ANTHROPIC_CUSTOM_HEADERS -u CLAUDE_CODE_USE_BEDROCK -u CLAUDE_CODE_USE_VERTEX \
      -u CLAUDE_CODE_USE_FOUNDRY \
      HOME="$dir/home" \
      ANTHROPIC_API_KEY="sk-ant-api03-smoke-client-cap-not-a-key" \
      ANTHROPIC_BASE_URL="http://127.0.0.1:$port" \
      ENABLE_TOOL_SEARCH="$switch" \
      CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 \
      timeout "${SMOKE_CLIENT_CAP_TIMEOUT:-120}" "$bin" -p "reply with the word ok" \
        --strict-mcp-config --mcp-config "$dir/probe.json" --output-format json \
      < /dev/null > "$dir/client.out" 2> "$dir/client.err" ) || rc=$?
  echo "$rc" > "$dir/rc"
  kill "$fake_pid" 2>/dev/null || true
  wait "$fake_pid" 2>/dev/null || true
  return 0
}

# One field of the verdict — $2 is the marker key, $3 the field ("" for a top-level string).
_client_cap_field() {
  python3 - "$1" "$2" "$3" <<'PY' 2>/dev/null || true
import json
import sys

verdict = json.load(open(sys.argv[1], encoding="utf-8"))
value = verdict.get(sys.argv[2])
if sys.argv[3]:
    value = (value or {}).get(sys.argv[3]) if isinstance(value, dict) else None
if value is not None:
    print(value)
PY
  return 0
}

# Prints and counts one marker from the verdict. $1 verdict file, $2 key, $3 marker as printed.
_client_cap_mark() {
  local outcome text
  outcome="$(_client_cap_field "$1" "$2" outcome)"
  text="$(_client_cap_field "$1" "$2" text)"
  case "$outcome" in
    pass)
      c green "  PASS  $3: $text"
      PASS=$((PASS + 1)) ;;
    fail)
      c red "  FAIL  $3: $text"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - $3: $text" ;;
    *)
      c red "        $3 NOT judged: ${text:-no verdict}" ;;
  esac
  return 0
}

client_cap_leg() {
  local helpers bin cap cap_source work="" version="" verdict="" drift=""
  helpers="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/client-cap"

  bin="$(_client_cap_bin)"
  if [ -z "$bin" ] || ! command -v "$bin" >/dev/null 2>&1; then
    warn "no \`claude\` binary — client cap leg skipped" \
      "where the client cuts a tool description, and whether it keeps the schema whole, is UNVERIFIED in this run${SMOKE_CLAUDE_BIN:+ (SMOKE_CLAUDE_BIN=$SMOKE_CLAUDE_BIN)}"
    return 0
  fi
  cap="$(_client_cap_expected)"
  cap_source="CLIENT_DESCRIPTION_CAP, the number the server is built around"
  if [ -n "${SMOKE_CLIENT_CAP_EXPECTED:-}" ]; then
    cap_source="SMOKE_CLIENT_CAP_EXPECTED, set for this run"
  fi

  work="$(mktemp -d)"
  mkdir -p "$work/version-home"
  version="$( (cd "$work" && env -u ANTHROPIC_AUTH_TOKEN -u CLAUDE_CODE_OAUTH_TOKEN -u CLAUDE_CONFIG_DIR \
    HOME="$work/version-home" timeout 30 "$bin" --version 2>/dev/null) || true)"
  version="${version%%$'\n'*}"

  _client_cap_drive direct false "$work" "$bin" "$helpers"
  _client_cap_drive deferred true "$work" "$bin" "$helpers"

  verdict="$work/verdict.json"
  python3 "$helpers/judge.py" "$work" "$cap" "$cap_source" "$_CLIENT_CAP_TOOL" "$version" "$verdict" \
    >"$work/judge.log" 2>&1 || true
  if [ ! -s "$verdict" ]; then
    c red "  FAIL  client-cap[measured]: the judge wrote no verdict — $(head -c 300 "$work/judge.log" 2>/dev/null)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - client-cap[measured]: no verdict from the judge"
    rm -rf "$work" 2>/dev/null || true
    return 0
  fi

  _client_cap_mark "$verdict" measured "client-cap[measured]"
  _client_cap_mark "$verdict" cut-at-contract "client-cap[cut-at-contract]"
  drift="$(_client_cap_field "$verdict" drift "")"
  if [ -n "$drift" ]; then
    warn "the client keeps more of a tool description than CLIENT_DESCRIPTION_CAP" "$drift"
  fi
  _client_cap_mark "$verdict" schema-whole "client-cap[schema-whole]"
  rm -rf "$work" 2>/dev/null || true
  return 0
}
