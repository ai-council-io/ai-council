#!/usr/bin/env bash
# Gate leg 16q — AI Chat: the assistant gets the Council tools from the bridge's own endpoint,
# whatever the installer registered on the host.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# The `ai-council` registration in ~/.claude.json belongs to the INTERACTIVE client and names the
# address THAT client can reach. The chat bridge used to read it as data, and the chat lost its
# Council tools twice, each time with every unit test and every leg of this gate green:
#
#   2026-09-13  the installer switched to the stdio session bridge (ADR-090); the bridge copied the
#               registration's `type`, so every chat was spawned with a stdio server that had no
#               command, and --strict-mcp-config left the assistant nothing else.
#   2026-10-01  the bridge took the registration's URL — the public one — so every chat MCP call left
#               the Council host through hairpin NAT and the external proxy; when that round trip
#               degraded to a 5 s TLS handshake, the CLI's tools/list timed out at 30 s, while host
#               jobs dialling localhost:8090 connected in 0.15 s.
#
# Since the amendment of 2026-10-01 to ADR-090 the bridge reads no registration at all: its config
# dials AI_COUNCIL_BRIDGE_MCP_SERVER_URL. This leg runs each hop for real, in production order:
#
#   install-hooks.sh            served by the stand, into a throwaway HOME, registering the
#                               REAL mcp-server — reachable, so the installer's own probe passes
#                               and the stdio form really lands
#     -> write_user_mcp_config  the bridge's own writer (claude_bridge.user_mcp_config), with the
#                               bridge's endpoint set to a recording proxy in front of that same
#                               mcp-server
#     -> claude -p --strict-mcp-config --mcp-config <the file it wrote>
#
# One server behind two addresses. A bridge that read the registration again would render the
# registered address and never touch the recorder — and that is read off the rendered file alone
# (`misdirected`), before any client runs. The leg judges by what reached the server through the
# recorder, never by what the model says.
#
# ## The two cells
#
#   A  subject  the registration the installer writes by DEFAULT — stdio, as in production
#   B  control  the same road on the HTTP registration (AI_COUNCIL_MCP_TRANSPORT=http). Without it
#               a red A could not be told from an instrument that sees nothing: a `claude` that is
#               not logged in, a proxy that records nothing, a secret whose tokens the stack
#               rejects.
#
# ## Seen red
#
# 2026-09-14, the stdio-type defect: against the bridge that copied the registration's transport,
# cell A printed `unlaunchable type='stdio' command=False` while control B reached 55 tools.
#
# 2026-10-01, the URL defect: against the bridge that read the registration's URL — reproduced
# without touching the tree, by putting `git archive HEAD` copies of `claude_bridge` and
# `ai_council_shared` first on PYTHONPATH — BOTH cells print `misdirected <the registered
# mcp-server address>`, read off the rendered file. With the fix both cells reach the tools
# through the recorder.
#
# ## What it cannot see
#
# A machine with no `claude`, no JWT secret, or no mcp-server answering: each is declared and
# the leg returns, leaving the chat's road UNVERIFIED for that run. An installer that did not
# register the form a cell needs (its own probe failed) is declared too — a property of the
# stand, not of the chat, so the skip does not track the mechanism under test. Whether the
# bridge's DEFAULT endpoint is the port compose publishes is held by a unit test
# (test_user_mcp_config.py), not here: the leg dials a recorder on purpose.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo
# pipefail`, so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# What one cell's evidence proves. Prints one line: `<verdict> <detail…>`.
#
#   unlaunchable <why>       the rendered server is not the HTTP form the CLI can start
#   misdirected <url>        it is, but it dials somewhere other than the bridge's endpoint —
#                            in this leg that means it dialled the host's registration
#   unreached <methods>      no request naming this chat session reached the server
#   no-tools <methods>       requests reached it, and no tools/list came back with tools
#   reached <n> <methods>    the server answered this session's tools/list with n tools
#
# The session filter is what ties a request to THIS config: the bridge writes the session id
# into a static header of the rendered file, so a request carrying it came from that file and
# not from some other registration the client could have picked up.
#
# Usage: _chat_mcp_verdict <rendered.json> <seen.jsonl> <session-id> <bridge-endpoint>
_chat_mcp_verdict() {
  python3 - "$1" "$2" "$3" "$4" <<'PY' 2>/dev/null || echo "unreadable (the verdict itself failed)"
import json
import sys

rendered, seen, session, endpoint = sys.argv[1:5]
try:
    with open(rendered, encoding="utf-8") as handle:
        server = json.load(handle)["mcpServers"]["ai-council"]
except Exception:
    print("unlaunchable no-rendered-config")
    raise SystemExit(0)

if server.get("type") != "http" or "command" in server or not server.get("url"):
    print(f"unlaunchable type={server.get('type')!r} command={'command' in server}")
    raise SystemExit(0)
if server.get("url") != endpoint:
    print(f"misdirected {server.get('url')}")
    raise SystemExit(0)

try:
    with open(seen, encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
except Exception:
    rows = []
mine = [r for r in rows if r.get("session") == session]
methods = ",".join(str(r.get("method") or "?") for r in mine) or "-"
if not mine:
    print(f"unreached {methods}")
    raise SystemExit(0)
counts = [
    r["tools"] for r in mine
    if r.get("method") == "tools/list" and isinstance(r.get("tools"), int)
]
if not counts or max(counts) < 1:
    print(f"no-tools {methods}")
    raise SystemExit(0)
print(f"reached {max(counts)} {methods}")
PY
}

chat_mcp_leg() {
  local auth_header="${1:-}"
  local repo_root tmp="" port upstream endpoint secret="" claims="" recorder_pid=0
  local ui="${SMOKE_UI_URL:-http://localhost}" installer=""
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  # The mcp-server the registration names and the recorder forwards to: the bridge's own default
  # unless the stand says otherwise — one definition of "where mcp-server is", not a second literal.
  upstream="${SMOKE_MCP_URL:-}"
  if [ -z "$upstream" ]; then
    upstream="$(cd "$repo_root" && uv run python -c \
      'from claude_bridge.config import BridgeSettings; print(BridgeSettings.model_fields["mcp_server_url"].default)' \
      2>/dev/null)" || upstream=""
  fi
  if [ -z "$upstream" ]; then
    warn "could not read the bridge's default MCP endpoint — AI Chat MCP leg skipped" \
      "the chat's Council tools are UNVERIFIED in this run"
    return 0
  fi

  if ! command -v claude >/dev/null 2>&1; then
    warn "no \`claude\` binary — AI Chat MCP leg skipped" \
      "the chat's Council tools are UNVERIFIED in this run"
    return 0
  fi

  # The bridge signs its per-user tokens with the deployment's JWT secret, read the way
  # start-bridge.sh reads it: the environment first, then the stack's own .env.
  secret="${AI_COUNCIL_BRIDGE_JWT_SECRET:-${AI_COUNCIL_JWT_SECRET:-}}"
  if [ -z "$secret" ] && [ -f "$repo_root/infrastructure/.env" ]; then
    secret="$(python3 - "$repo_root/infrastructure/.env" <<'PY' 2>/dev/null || true
import sys

found = {}
with open(sys.argv[1], encoding="utf-8") as handle:
    for line in handle:
        key, sep, value = line.strip().partition("=")
        if sep and key in ("AI_COUNCIL_BRIDGE_JWT_SECRET", "AI_COUNCIL_JWT_SECRET"):
            found[key] = value.strip().strip('"').strip("'")
print(found.get("AI_COUNCIL_BRIDGE_JWT_SECRET") or found.get("AI_COUNCIL_JWT_SECRET", ""))
PY
)"
  fi
  if [ -z "$secret" ]; then
    warn "no JWT secret in the environment or infrastructure/.env — AI Chat MCP leg skipped" \
      "the bridge could not mint a token this stack accepts; the chat's Council tools are UNVERIFIED in this run"
    return 0
  fi

  # The identity the bridge mints for: the smoke's own admin, as the chat would for whoever
  # connected. Read from the login token's claims — its validity is not needed, the bridge
  # mints a fresh token of its own.
  claims="$(AUTH_HEADER="$auth_header" python3 - <<'PY' 2>/dev/null || true
import base64
import json
import os

token = os.environ.get("AUTH_HEADER", "").rsplit(" ", 1)[-1]
try:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    c = json.loads(base64.urlsafe_b64decode(payload))
    print(json.dumps({
        "sub": c["sub"], "email": c.get("email", ""),
        "role": c.get("role", "user"), "company_id": c.get("company_id", ""),
    }))
except Exception:
    print("")
PY
)"
  if [ -z "$claims" ]; then
    warn "the smoke's login token carries no readable identity — AI Chat MCP leg skipped" \
      "the chat's Council tools are UNVERIFIED in this run"
    return 0
  fi

  if ! curl -sS -o /dev/null --max-time 10 -X POST "$upstream" \
       -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
       -H 'mcp-protocol-version: 2025-11-25' \
       -d '{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' 2>/dev/null; then
    warn "mcp-server at $upstream did not answer — AI Chat MCP leg skipped" \
      "the chat's Council tools are UNVERIFIED in this run"
    return 0
  fi

  tmp="$(mktemp -d "${TMPDIR:-/tmp}/ai-council-smoke-chat-mcp.XXXXXX")" || tmp=""
  if [ -z "$tmp" ]; then
    warn "could not stage a working directory — AI Chat MCP leg skipped" \
      "the chat's Council tools are UNVERIFIED in this run"
    return 0
  fi
  port=$(( 23000 + RANDOM % 2000 ))
  # The bridge's endpoint in this leg: the recorder, an address no registration names.
  endpoint="http://127.0.0.1:$port/mcp"

  _chat_cleanup() {
    [ "$recorder_pid" != "0" ] && kill "$recorder_pid" 2>/dev/null
    # The helper lives in 16l's file, which this leg sources below for the recorder; before that
    # point there is no claude run to forget.
    if declare -F _smoke_forget_claude_runs >/dev/null; then
      _smoke_forget_claude_runs "$tmp" "$repo_root"
    fi
    rm -rf "$tmp" 2>/dev/null
    return 0
  }

  installer="$tmp/install-hooks.sh"
  if ! curl -fsSL --max-time 60 -o "$installer" "${ui%/}/install-hooks.sh" 2>"$tmp/installer-fetch.log"; then
    warn "the stand's hook installer could not be downloaded — AI Chat MCP leg skipped" \
      "$(tail -n 2 "$tmp/installer-fetch.log")"
    _chat_cleanup
    return 0
  fi

  # One recorder for both MCP legs: 16l's proxy, which also counts the tools a tools/list
  # answer carries.
  # shellcheck source=scripts/internal/mcp-attribution-leg.sh
  source "$repo_root/scripts/internal/mcp-attribution-leg.sh"
  _mcp_attr_recorder > "$tmp/recorder.py"
  RECORDER_PORT="$port" python3 "$tmp/recorder.py" "$upstream" "$tmp/seen.jsonl" \
    >"$tmp/recorder.log" 2>&1 &
  recorder_pid=$!
  sleep 1
  if ! kill -0 "$recorder_pid" 2>/dev/null; then
    warn "the recording proxy did not start — AI Chat MCP leg skipped" \
      "$(head -c 200 "$tmp/recorder.log" 2>/dev/null)"
    _chat_cleanup
    return 0
  fi

  local ask='Call the list_projects tool once, then reply with the single word done.'

  # $1 = cell, $2 = transport to ask the installer for ("" = its default).
  # Leaves $tmp/<cell>/{form,verdict,install.log,claude.log} behind for the report.
  _chat_cell() {
    local cell="$1" transport="$2" dir ws rendered pre
    dir="$tmp/$cell"
    mkdir -p "$dir/home" "$dir/work"

    env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_TRANSPORT -u CLAUDE_CONFIG_DIR \
        HOME="$dir/home" AI_COUNCIL_URL="$ui" AI_COUNCIL_MCP_URL="$upstream" \
        ${transport:+AI_COUNCIL_MCP_TRANSPORT=$transport} \
      bash "$installer" >"$dir/install.log" 2>&1 || true
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["mcpServers"]["ai-council"].get("type",""))' \
      "$dir/home/.claude.json" >"$dir/form" 2>/dev/null || echo "" >"$dir/form"

    ws="smoke-chat-$cell-$$-$RANDOM"
    (cd "$repo_root" && \
      env CLAUDE_CONFIG_DIR="$dir/home" \
          AI_COUNCIL_BRIDGE_JWT_SECRET="$secret" \
          AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT="$dir/mcp" \
          AI_COUNCIL_BRIDGE_MCP_SERVER_URL="$endpoint" \
          CHAT_CLAIMS="$claims" CHAT_WS="$ws" CHAT_OUT="$dir/rendered-path" \
        uv run python - >"$dir/render.log" 2>&1 <<'PY') || true
import json
import os

from ai_council_shared.auth import AuthInfo
from claude_bridge.config import BridgeSettings
from claude_bridge.user_mcp_config import write_user_mcp_config

c = json.loads(os.environ["CHAT_CLAIMS"])
auth = AuthInfo(user_id=c["sub"], email=c["email"], role=c["role"], company_id=c["company_id"])
path = write_user_mcp_config(auth, BridgeSettings(), os.environ["CHAT_WS"])
with open(os.environ["CHAT_OUT"], "w", encoding="utf-8") as handle:
    handle.write(path)
PY
    rendered="$(cat "$dir/rendered-path" 2>/dev/null || echo "")"
    [ -n "$rendered" ] && cp "$rendered" "$dir/rendered.json" 2>/dev/null

    # The file alone decides the first two verdicts; a client is spawned only for a config
    # it could start.
    : > "$tmp/seen.jsonl"
    pre="$(_chat_mcp_verdict "$dir/rendered.json" "$tmp/seen.jsonl" "$ws" "$endpoint")"
    case "$pre" in
      unlaunchable*|misdirected*)
        echo "$pre" >"$dir/verdict"
        return 0
        ;;
    esac
    # Stdin is closed, as in section 16l: the client must never read the gate's own input, and on
    # an open pipe it waits 3 s and warns first (measured 2026-09-15).
    ( cd "$dir/work" && \
      env -u CLAUDECODE -u CLAUDE_CODE_SESSION_ID -u CLAUDE_PID -u CLAUDE_CONFIG_DIR \
        timeout 180 claude -p "$ask" --strict-mcp-config --mcp-config "$dir/rendered.json" \
          --allowedTools 'mcp__ai-council__list_projects' \
        </dev/null >"$dir/claude.log" 2>&1 ) || true
    _chat_mcp_verdict "$dir/rendered.json" "$tmp/seen.jsonl" "$ws" "$endpoint" >"$dir/verdict"
    return 0
  }

  _chat_cell b http
  _chat_cell a ""

  local form_a form_b verdict_a verdict_b control_ok=0
  form_a="$(cat "$tmp/a/form" 2>/dev/null || echo "")"
  form_b="$(cat "$tmp/b/form" 2>/dev/null || echo "")"
  verdict_a="$(cat "$tmp/a/verdict" 2>/dev/null || echo "unreadable")"
  verdict_b="$(cat "$tmp/b/verdict" 2>/dev/null || echo "unreadable")"

  # ---- B: the control decides what A's client-side verdicts may mean ------------------
  if [ "$form_b" != "http" ]; then
    warn "the installer did not register the HTTP form for the control (got '${form_b:-nothing}')" \
      "cell A's client-side verdict cannot be read on this run; install log: $(tail -n 2 "$tmp/b/install.log" 2>/dev/null | tr '\n' ' ')"
  else
    case "$verdict_b" in
      reached*)
        c green "  PASS  control: AI Chat on the HTTP registration reached the Council tools through the bridge's endpoint ($verdict_b)"
        PASS=$((PASS + 1))
        control_ok=1
        ;;
      unlaunchable*|misdirected*)
        c red "  FAIL  control: the chat's config on the HTTP registration is broken as well (misdirected = it dialled the registration, not the bridge's endpoint)"
        c red "        verdict: $verdict_b"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - AI Chat MCP control: on the HTTP registration the chat's config is wrong ($verdict_b)"
        ;;
      *)
        warn "control: AI Chat on the HTTP registration did not reach the Council tools ($verdict_b)" \
          "this stand cannot show the road working, so cell A's client-side verdict is not read; claude said: $(tail -n 3 "$tmp/b/claude.log" 2>/dev/null | tr '\n' ' ')"
        ;;
    esac
  fi

  # ---- A: the registration the installer writes by default -----------------------------
  if [ "$form_a" != "stdio" ]; then
    warn "the installer did not register the stdio form on this stand (got '${form_a:-nothing}')" \
      "the chat on the DEFAULT registration is UNVERIFIED; install log: $(tail -n 2 "$tmp/a/install.log" 2>/dev/null | tr '\n' ' ')"
  else
    case "$verdict_a" in
      reached*)
        c green "  PASS  AI Chat on the installer's stdio registration reached the Council tools through the bridge's endpoint ($verdict_a)"
        PASS=$((PASS + 1))
        ;;
      unlaunchable*|misdirected*)
        # Read off the rendered file: no client, no network, no control needed.
        c red "  FAIL  AI Chat on the installer's stdio registration is spawned with the wrong config (misdirected = it dialled the registration, not the bridge's endpoint)"
        c red "        verdict:  $verdict_a"
        c red "        rendered: $(head -c 300 "$tmp/a/rendered.json" 2>/dev/null | sed -E 's/Bearer [A-Za-z0-9._-]+/Bearer ***/g')"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - AI Chat MCP: on the stdio registration the chat's config is wrong ($verdict_a)"
        ;;
      *)
        if [ "$control_ok" = "1" ]; then
          c red "  FAIL  AI Chat on the installer's stdio registration did not reach the Council tools"
          c red "        verdict: $verdict_a — while the HTTP control reached them in this same run"
          c red "        claude said: $(tail -n 3 "$tmp/a/claude.log" 2>/dev/null | tr '\n' ' ')"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - AI Chat MCP: stdio registration did not reach the tools ($verdict_a), control did"
        else
          warn "AI Chat on the stdio registration did not reach the Council tools ($verdict_a) — inconclusive" \
            "the control did not pass either, so this run cannot tell the chat from the stand"
        fi
        ;;
    esac
  fi

  _chat_cleanup
  return 0
}
