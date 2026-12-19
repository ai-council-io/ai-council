#!/bin/bash
# Smoke leg 16za — a person's context-delivery limit bounds what the hooks add (ADR-149).
#
# The promise: a person sets a limit in Profile → Context delivery, and the hooks on their
# machine add no more than that to the agent's context. Four links, and each one can break
# alone while every other stays green: the gateway stores the limit (state-service settings),
# reads it back for the person, reads the SAME key for the company's administrator, and the real
# prompt hook — run with the person's own token — gets a render from the stand's mcp-server that
# honours it (mcp-server reads the limit and applies it, HK-1.2).
#
# The leg acts as a member of its OWN, made for the run, never as the smoke's admin: on a
# developer machine the admin's account is the one every live Claude Code session runs its hooks
# as, and a limit set on it would narrow their context for as long as the hooks cache it. The
# member is a company manager so the project's rules are visible to them; it is removed at the end,
# which deactivates the account (it belongs to no other company).
#
# The person's redelivery window (ADR-157) gets two markers of its own, because it is the one
# setting that crosses a proto field: mcp-server adds it to the Read hook's query as a parameter, the
# gateway forwards it on `ConventionsForPathRequest`, and graph-service applies it to what the
# reader's hook says it holds (`held`, KC-0.1). Every one of those hops drops a new field silently, and only a
# live stand has all of them. `limits[window-control]` is the control — with no window of the
# member's own, a repeat read inside the installation's window is withheld — and
# `limits[window-honoured]` is the promise: with the window at 0, the SAME repeat, in the same
# session, arrives whole.
#
# `limits[unseen-not-held]` (KC-0.1) is what the reader holds: with a per-file knowledge limit too
# small for the leg's entry to arrive whole, the first read shows it only by name or quote, and the
# repeat read must NOT answer "delivered to this session earlier" — the reader never held it. Until
# KC-0.1 graph-service withheld everything it had RETURNED to the session, and this marker is red on
# that code.
#
# What it does NOT check: the rulebook-at-start and per-file character channels (unit tests drive
# those through the real hooks, `tests/unit/test_hooks/test_hooks_honour_the_person_s_delivery_limits.py`),
# a window other than 0 or the installation's (the minutes are graph-service's arithmetic, pinned by
# `tests/unit/test_graph_service/test_a_reader_sets_their_own_redelivery_window.py`), mcp-server's
# one-minute cache of the limits (every hook the leg runs asks for a fresh read with
# AI_COUNCIL_DELIVERY_LIMITS_TTL_S=0, so a limit changed between two calls applies on the second —
# the cache is pinned by `tests/unit/test_mcp_server/test_the_server_applies_a_person_s_delivery_limits.py`),
# and the UI (checked in a browser).
#
# The prompt hook and the Read hook ask mcp-server to render (HK-1.2), so the prompt markers and
# the three window markers need the stand's MCP endpoint (`smoke_mcp_url`); a gate aimed at a remote
# install with no SMOKE_MCP_URL declares them NOT verified rather than letting the hooks ask the
# mcp-server of this machine.
#
# Dropping session_id from the prompt turns prompt[first-project] red (98f330c0).
# Seen red: a prompt hook whose request names another channel to the rules render turns
# limits[prompt-bounded] red while the other markers stay green; a stand whose mcp-server does not add the person's window
# to `context-for-path` does the same to limits[window-honoured]; the stand as it stood before KC-0.1
# turns limits[unseen-not-held] red. Offline, every
# marker is reddened by tests/unit/test_release_gate/test_the_context_delivery_leg_sees_an_ignored_limit.py.
#
# Like every leg: never returns non-zero (under `set -euo pipefail` that would end the gate), and
# a skip is declared, never silent.

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-mcp-lib.sh"
# shellcheck source=scripts/internal/smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

# Where the leg's hooks look for mcp-server when the gate cannot name the stand's: a port nothing
# listens on. A hook's own default is this machine's mcp-server, which on a gate aimed at a remote
# install is another stand — so a hook that runs anyway fails to render instead of judging it.
CD_NO_MCP_URL="http://127.0.0.1:9/mcp"

_cd_pass() {
  c green "  PASS  $1"
  PASS=$((PASS + 1))
}

_cd_fail() {
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# A field of a JSON body on stdin, or empty. The expression is the leg's own constant.
_cd_field() {
  python3 -c '
import json, sys
try:
    value = json.loads(sys.stdin.read())
    for key in sys.argv[1].split("."):
        value = value.get(key) if isinstance(value, dict) else None
    print("" if value is None else value)
except Exception:
    print("")
' "$1" 2>/dev/null || echo ""
}

# Characters, the unit the hook channels count — not bytes, which `${#x}` gives in a C locale.
_cd_chars() {
  python3 -c 'import sys; print(len(sys.stdin.read().rstrip("\n")))' 2>/dev/null || echo 0
}

# The REAL prompt hook, called the way Claude Code calls it: a payload with a session id, a state
# root of its own, the person's token. It asks mcp-server for a fresh read of the person's limits
# (TTL 0): the leg changes a limit between two prompts, and mcp-server would otherwise answer the
# second from the minute it holds a person's limits for.
_cd_prompt() {
  local hooks="$1" root="$2" tree="$3" token="$4" project="$5" session="$6"
  CLAUDE_PROJECT_DIR="$tree" \
  AI_COUNCIL_PROJECT_NAME="$project" \
  AI_COUNCIL_TOKEN="$token" \
  AI_COUNCIL_API_TOKEN="$token" \
  AI_COUNCIL_URL="${BASE:-}" \
  AI_COUNCIL_MCP_URL="${CD_MCP_URL:-$CD_NO_MCP_URL}" \
  AI_COUNCIL_TELEMETRY_ENABLED=false \
  AI_COUNCIL_STATE_ROOT="$root" \
  AI_COUNCIL_HOOK_LOG_FILE="$root/hooks.log" \
  AI_COUNCIL_DELIVERY_LIMITS_TTL_S=0 \
    smoke_hook_exec "$hooks" "$SMOKE_PROJECT_CONVENTIONS_HOOK" "${cd_program:-}" \
    <<<"{\"hook_event_name\":\"UserPromptSubmit\",\"session_id\":\"$session\",\"cwd\":\"$tree\",\"prompt\":\"smoke\"}" \
    2>/dev/null || true
  return 0
}

# No tree header and no file event. Even a caller with only one visible project must
# have derived it from this session for the check to pass.
_cd_first_project() {
  local answer
  answer=$(smoke_mcp_call "$CD_MCP_URL" "$1" "$2" get_project_overview '{}')
  if [[ "$answer" == *"<project_derived "*'project_id="'"$3"'" from="session"'* ]]; then
    _cd_pass "prompt[first-project] the first tool call found the prompt's project"
  else
    _cd_fail "prompt[first-project]" "expected project $3 from the session before a file read, got ${answer:0:180}"
  fi
}

# The file of the smoke's fixture the window cell reads, and the text its entry carries. The file
# must be one the smoke ANALYSED: knowledge binds to entities, so a file the project never saw binds
# nothing, and an empty answer is exactly what a withheld one also looks like.
CD_WINDOW_SUBJECT="reporting/service.py"
CD_WINDOW_MARKER="Written by gate leg 16za"

# One entry of the leg's own, anchored to the subject. Prints its fqn; on any failure prints nothing
# and leaves the reason in "$2/seed.reason" — a skip that cannot say what the stand could not do
# reads like one that should never have happened. Written as the smoke's admin, taken back by the
# caller. stdout is this function's value, so nothing but the fqn may reach it.
_cd_seed() {
  local project_id="$1" tmp="$2" body code answer fqn linked
  body=$(python3 - "$CD_WINDOW_SUBJECT" "$CD_WINDOW_MARKER" <<'PYEOF'
import json, sys
subject, marker = sys.argv[1], sys.argv[2]
line = (f"{marker} so a repeat read of {subject} has something the server can withhold, "
        "and a reader whose window is 0 has something to be handed again.\n")
print(json.dumps({
    "type": "note",
    "title": f"smoke 16za material on {subject}",
    "content": line * 3,
    "format": "markdown",
    "tags": ["smoke-context-delivery"],
    "affected_patterns": [subject],
}))
PYEOF
) || { echo "could not build the entry body" > "$tmp/seed.reason"; return 0; }
  code=$(smoke_curl -s --max-time 30 -o "$tmp/seed.json" -w '%{http_code}' -X POST \
    -H "Content-Type: application/json" -d "$body" \
    "$BASE/api/v1/projects/$project_id/knowledge" 2>/dev/null || echo "000")
  answer=$(python3 -c 'import json, sys
d = json.load(open(sys.argv[1]))
print(d.get("fqn", ""), d.get("linked_count", ""))' "$tmp/seed.json" 2>/dev/null || echo "")
  fqn="${answer%% *}"
  linked="${answer#* }"
  if [ "$code" != "201" ] || [ -z "$fqn" ]; then
    echo "writing the entry answered HTTP $code: $(head -c 160 "$tmp/seed.json" 2>/dev/null)" \
      > "$tmp/seed.reason"
    return 0
  fi
  if [ "$linked" = "0" ]; then
    smoke_curl -s --max-time 20 -o /dev/null -X DELETE \
      "$BASE/api/v1/projects/$project_id/knowledge/$fqn" >/dev/null 2>&1 || true
    echo "the entry bound to nothing — $CD_WINDOW_SUBJECT is not in the analysed project" \
      > "$tmp/seed.reason"
    return 0
  fi
  echo "$fqn"
  return 0
}

# One REAL hook, called the way Claude Code calls it on a Read of the subject. It asks mcp-server for
# a fresh read of the limits (TTL 0): the window changes between two reads of one session, and the
# cell is about the value reaching graph-service, not about a minute of caching.
_cd_hook() {
  local hooks="$1" root="$2" tree="$3" token="$4" project="$5" session="$6" hook="$7" event="$8"
  local payload
  payload=$(python3 -c '
import json, sys
event, cwd, path, session = sys.argv[1:5]
print(json.dumps({"hook_event_name": event, "session_id": session, "cwd": cwd,
                  "tool_name": "Read", "tool_input": {"file_path": path}}))
' "$event" "$tree" "$tree/$CD_WINDOW_SUBJECT" "$session" 2>/dev/null) || return 0
  CLAUDE_PROJECT_DIR="$tree" \
  AI_COUNCIL_PROJECT_NAME="$project" \
  AI_COUNCIL_TOKEN="$token" \
  AI_COUNCIL_API_TOKEN="$token" \
  AI_COUNCIL_URL="${BASE:-}" \
  AI_COUNCIL_MCP_URL="${CD_MCP_URL:-$CD_NO_MCP_URL}" \
  AI_COUNCIL_TELEMETRY_ENABLED=false \
  AI_COUNCIL_STATE_ROOT="$root" \
  AI_COUNCIL_HOOK_LOG_FILE="$root/hooks.log" \
  AI_COUNCIL_DELIVERY_LIMITS_TTL_S=0 \
    smoke_hook_exec "$hooks" "$hook" "${cd_program:-}" <<<"$payload" 2>/dev/null || true
  return 0
}

# Everything ONE read put in front of the reader: the Read hook, then the drain an agent's next
# tool calls run. A wide render is parked by the first and handed over by the second, so reading
# stdout alone would take "parked" for "nothing arrived"; and the drain runs until the queue answers
# empty, so nothing this read parked is left to be credited to the next one.
_cd_read() {
  local hooks="$1" root="$2" tree="$3" token="$4" project="$5" session="$6" drained tries=0
  _cd_hook "$hooks" "$root" "$tree" "$token" "$project" "$session" "$SMOKE_CONTEXT_HOOK" PreToolUse
  while [ "$tries" -lt 3 ]; do
    tries=$((tries + 1))
    drained="$(_cd_hook "$hooks" "$root" "$tree" "$token" "$project" "$session" \
      "$SMOKE_DELIVERY_HOOK" PreToolUse)"
    if [ -z "$drained" ]; then
      break
    fi
    printf '%s\n' "$drained"
  done
  return 0
}

# The Read hook skips a file it answered for this reader in the last minute, and a request it
# stops never reaches the server — so a repeat read clears that skip first. Only under the leg's
# OWN state root: the directory is asked of the hook program the hooks ran with (`cd_program`, read
# through bash's dynamic scope), and a path that is not inside the root is never touched, whatever
# it printed. The skip lives in the reader's WINDOW (`place window`, 7a) — this leg's payload names
# no transcript, so that is window-0.
_cd_forget_the_skip() {
  local root="$2" session="$3" window_dir=""
  if [ -n "${cd_program:-}" ]; then
    window_dir="$(AI_COUNCIL_STATE_ROOT="$root" "$cd_program" place window "$session" "" \
      2>/dev/null)" || window_dir=""
  fi
  case "$window_dir" in
    "$root"/*) rm -f "$window_dir/seen"/* 2>/dev/null || true ;;
  esac
  return 0
}

# The redelivery window's two markers. See the header for why this setting, alone of the six, is
# asked of a live stand.
_cd_window() {
  local hooks="$1" root="$2" token="$3" project_id="$4" project_name="$5" tag="$6" tmp="$7"
  local tree="${SMOKE_REPO_HOST_PATH:-}" fqn session seen tries=0 code body stored
  if [ -z "$tree" ] || [ ! -f "$tree/$CD_WINDOW_SUBJECT" ]; then
    warn "context-delivery leg sees no file of the analysed project" \
      "SMOKE_REPO_HOST_PATH=${tree:-unset} holds no $CD_WINDOW_SUBJECT — a person's redelivery window reaching graph-service is NOT verified"
    return 0
  fi
  fqn="$(_cd_seed "$project_id" "$tmp")"
  if [ -z "$fqn" ]; then
    warn "context-delivery leg has nothing for the server to withhold" \
      "$(cat "$tmp/seed.reason" 2>/dev/null || echo "no reason given") — a person's redelivery window reaching graph-service is NOT verified"
    return 0
  fi
  session="$tag-window"

  # The control. The member has named no window, so the installation's applies, and a repeat read
  # inside it must come back withheld — without this, "a window of 0 hands it over again" passes on
  # a stand that withholds nothing at all. What the reader holds rides the request (`held`, KC-0.1),
  # so nothing is waited for; the POLL stays because a stand still on the telemetry road needs it.
  seen="$(_cd_read "$hooks" "$root" "$tree" "$token" "$project_name" "$session")"
  if [[ "$seen" != *"$CD_WINDOW_MARKER"* ]]; then
    _cd_fail "limits[window-control]" "the first read of $CD_WINDOW_SUBJECT did not deliver the leg's entry: $(printf '%s' "$seen" | head -c 160 | tr '\n' ' ')"
  else
    while [ "$tries" -lt 10 ]; do
      tries=$((tries + 1))
      _cd_forget_the_skip "$hooks" "$root" "$session"
      seen="$(_cd_read "$hooks" "$root" "$tree" "$token" "$project_name" "$session")"
      if [[ "$seen" == *"delivered to this session earlier"* ]]; then
        break
      fi
      sleep 1
    done
    if [[ "$seen" == *"delivered to this session earlier"* ]] && [[ "$seen" != *"$CD_WINDOW_MARKER"* ]]; then
      _cd_pass "limits[window-control] with no window of their own, a repeat read inside the installation's window is withheld"
    else
      _cd_fail "limits[window-control]" "a repeat read inside the installation's window came back whole after $tries tries — withholding is off on this stand, telemetry records no deliveries, or graph-service does not read them, so a window of 0 cannot be told from none: $(printf '%s' "$seen" | head -c 160 | tr '\n' ' ')"
    fi
  fi

  # The promise: the member's own window, 0 — never withhold. The SAME session, so the server holds
  # the history the control just showed it reads; mcp-server reads the new value on this very call.
  code=$(curl -s -o "$tmp/window-put.json" -w '%{http_code}' -X PUT \
    "$BASE/api/v1/profile/context-delivery" \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
    -d '{"knowledge_redelivery_minutes":0}' || echo "000")
  body=$(curl -s "$BASE/api/v1/profile/context-delivery" -H "Authorization: Bearer $token" || echo "")
  stored=$(_cd_field knowledge_redelivery_minutes <<<"$body")
  _cd_forget_the_skip "$hooks" "$root" "$session"
  seen="$(_cd_read "$hooks" "$root" "$tree" "$token" "$project_name" "$session")"
  # Judged on the value READ BACK, not on the write's status: whether a write answers what it did is
  # limits[stored]'s promise, and one defect reddening two markers reads as two defects.
  if [ "$stored" = "0" ] && [[ "$seen" == *"$CD_WINDOW_MARKER"* ]] \
      && [[ "$seen" != *"delivered to this session earlier"* ]]; then
    _cd_pass "limits[window-honoured] with the member's window at 0 the same repeat read arrives whole"
  else
    _cd_fail "limits[window-honoured]" "PUT answered $code and a read gave knowledge_redelivery_minutes='$stored' (expected 0); the repeat read then carried the entry: $([[ "$seen" == *"$CD_WINDOW_MARKER"* ]] && echo yes || echo no), and said it was withheld: $([[ "$seen" == *"delivered to this session earlier"* ]] && echo yes || echo no)"
  fi

  smoke_curl -s --max-time 20 -o /dev/null -X DELETE \
    "$BASE/api/v1/projects/$project_id/knowledge/$fqn" >/dev/null 2>&1 || true
  return 0
}

# What the reader was shown only in part is not what it holds (KC-0.1). The limit is the per-file
# knowledge channel at its floor, where the leg's entry — three lines, the marker in each — cannot
# arrive whole: the first read names or quotes it. The repeat read, same session, must not call it
# "delivered to this session earlier". The PUT replaces every limit the member has, so the window is
# the installation's again here — a window of 0 would withhold nothing and make the marker pass on
# the old server too.
_cd_unseen() {
  local hooks="$1" root="$2" token="$3" project_id="$4" project_name="$5" tag="$6" tmp="$7"
  local tree="${SMOKE_REPO_HOST_PATH:-}" fqn session seen whole
  if [ -z "$tree" ] || [ ! -f "$tree/$CD_WINDOW_SUBJECT" ]; then
    warn "context-delivery leg sees no file of the analysed project" \
      "SMOKE_REPO_HOST_PATH=${tree:-unset} holds no $CD_WINDOW_SUBJECT — that a part shown is not held is NOT verified"
    return 0
  fi
  fqn="$(_cd_seed "$project_id" "$tmp")"
  if [ -z "$fqn" ]; then
    warn "context-delivery leg has nothing to show in part" \
      "$(cat "$tmp/seed.reason" 2>/dev/null || echo "no reason given") — that a part shown is not held is NOT verified"
    return 0
  fi
  curl -s -o /dev/null -X PUT "$BASE/api/v1/profile/context-delivery" \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
    -d '{"file_knowledge":600}' >/dev/null 2>&1 || true
  session="$tag-unseen"
  seen="$(_cd_read "$hooks" "$root" "$tree" "$token" "$project_name" "$session")"
  # Counted in-process: a `grep` with no match under the gate's `pipefail` would end the whole gate.
  whole=$(python3 -c 'import sys; print(sys.stdin.read().count(sys.argv[1]))' "$CD_WINDOW_MARKER" \
    <<<"$seen" 2>/dev/null || echo 0)
  if [ "$whole" -ge 3 ]; then
    warn "the per-file knowledge limit did not keep the leg's entry from arriving whole" \
      "it arrived with all three lines — that a part shown is not held is NOT verified"
  else
    _cd_forget_the_skip "$hooks" "$root" "$session"
    seen="$(_cd_read "$hooks" "$root" "$tree" "$token" "$project_name" "$session")"
    if [[ "$seen" == *"delivered to this session earlier"* ]]; then
      _cd_fail "limits[unseen-not-held]" "an entry this reader was shown only by name or quote came back as 'delivered to this session earlier' — withheld as held although it never arrived whole: $(printf '%s' "$seen" | head -c 160 | tr '\n' ' ')"
    else
      _cd_pass "limits[unseen-not-held] an entry shown only in part is not withheld as one the reader holds"
    fi
  fi
  curl -s -o /dev/null -X PUT "$BASE/api/v1/profile/context-delivery" \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" -d '{}' >/dev/null 2>&1 || true
  smoke_curl -s --max-time 20 -o /dev/null -X DELETE \
    "$BASE/api/v1/projects/$project_id/knowledge/$fqn" >/dev/null 2>&1 || true
  return 0
}

context_delivery_leg() {
  local project_id="$1"
  local limit="${SMOKE_CONTEXT_DELIVERY_LIMIT:-1500}"
  echo ""
  echo "--- 16za. Context delivery: a person's limit bounds what the hooks add (ADR-149) ---"
  if [ "${SMOKE_CONTEXT_DELIVERY_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  context-delivery leg (SMOKE_CONTEXT_DELIVERY_LEG=0) — a person's limit reaching the hooks is NOT verified"
    return 0
  fi
  if [ -z "$project_id" ]; then
    warn "context-delivery leg has no project" \
      "no analysed project in this run — a person's limit reaching the hooks is NOT verified"
    return 0
  fi

  local repo_root hooks_src body company project_name
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  hooks_src="${SMOKE_CONTEXT_DELIVERY_HOOKS:-$repo_root/scripts/hooks/ai-council-conventions}"
  body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id" || echo "")
  company=$(_cd_field company_id <<<"$body")
  project_name=$(_cd_field name <<<"$body")
  if [ -z "$company" ] || [ -z "$project_name" ]; then
    warn "context-delivery leg cannot read the project's company" \
      "GET /projects/$project_id gave no company_id/name — a person's limit reaching the hooks is NOT verified"
    return 0
  fi

  local tag email password uid token
  tag="smoke-limits-$(date +%s)-$$"
  email="$tag@example.com"
  password=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))' 2>/dev/null || echo "")
  body=$(smoke_curl -s -X POST "$BASE/api/v1/companies/$company/members" \
    -H "Content-Type: application/json" \
    -d "{\"email\":\"$email\",\"name\":\"Smoke limits\",\"password\":\"$password\",\"is_company_manager\":true}" \
    || echo "")
  uid=$(_cd_field user_id <<<"$body")
  if [ -z "$uid" ]; then
    warn "context-delivery leg could not make its member" \
      "POST /companies/$company/members answered ${body:0:160} — a person's limit reaching the hooks is NOT verified"
    return 0
  fi
  body=$(curl -s -X POST "$BASE/api/v1/auth/login" -H "Content-Type: application/json" \
    -d "{\"email\":\"$email\",\"password\":\"$password\"}" || echo "")
  token=$(_cd_field access_token <<<"$body")

  local tmp root tree cd_program
  tmp="$(mktemp -d)"
  root="$tmp/state"
  tree="$tmp/tree"
  mkdir -p "$root" "$tree"
  if [ -n "$token" ]; then
    # The installer's layout: the prompt and Read hooks run on the program (HK-3.3, HK-3.2), which
    # reads the config beside it — the leg's copy of the package, so the leg's project is the one it
    # names.
    cp -R "$hooks_src" "$tmp/ai-council-conventions" 2>/dev/null
    cd_program="$(smoke_hook_install_program "$tmp" "$(smoke_hook_program "$hooks_src" "$repo_root")")"
    if [ -z "$cd_program" ]; then
      _cd_fail "limits[hook-program]" \
        "no hook program to run the prompt and Read hooks with (SMOKE_HOOK_PROGRAM, an install beside $hooks_src, or cargo to build council-hooks/) — the prompt and window markers cannot pass"
    fi
    # The project is named in config.json, so the leg is about the limit, not about resolving a
    # project name — that road has legs of its own.
    python3 - "$tmp/ai-council-conventions/config.json" "$project_name" "$project_id" <<'PYEOF' 2>/dev/null || true
import json, sys
path, name, pid = sys.argv[1:4]
try:
    config = json.load(open(path))
except (OSError, ValueError):
    config = {}
config["projects"] = {name: pid}
json.dump(config, open(path, "w"))
PYEOF
  fi

  if [ -z "$token" ]; then
    warn "context-delivery leg's member could not sign in" \
      "a person's limit reaching the hooks is NOT verified"
  else
    local control="" control_n=0 code stored admin_read limited limited_n
    # Read by _cd_prompt: the hooks' MCP endpoint, where the prompt hook has the rules rendered.
    local CD_MCP_URL
    CD_MCP_URL="$(smoke_mcp_url)"
    # Control first, with no limit set: the bounded run below means something only if this one
    # carries more than the limit.
    if [ -n "$CD_MCP_URL" ]; then
      control=$(_cd_prompt "$tmp/ai-council-conventions" "$root" "$tree" "$token" "$project_name" "$tag-control")
      _cd_first_project "$token" "$tag-control" "$project_id"
      control_n=$(_cd_chars <<<"$control")
    fi

    code=$(curl -s -o "$tmp/put.json" -w '%{http_code}' -X PUT \
      "$BASE/api/v1/profile/context-delivery" \
      -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
      -d "{\"rules_per_prompt\":$limit}" || echo "000")
    body=$(curl -s "$BASE/api/v1/profile/context-delivery" -H "Authorization: Bearer $token" || echo "")
    stored=$(_cd_field rules_per_prompt <<<"$body")
    if [ "$code" = "200" ] && [ "$stored" = "$limit" ]; then
      _cd_pass "limits[stored] the person's own limit is stored and read back ($limit)"
    else
      _cd_fail "limits[stored]" "PUT answered $code, a read then gave rules_per_prompt='$stored' (expected $limit)"
    fi

    body=$(smoke_curl -s "$BASE/api/v1/companies/$company/members/$uid/context-delivery" || echo "")
    admin_read=$(_cd_field rules_per_prompt <<<"$body")
    if [ "$admin_read" = "$limit" ]; then
      _cd_pass "limits[admin-reads-the-same] the company's administrator reads the same limit"
    else
      _cd_fail "limits[admin-reads-the-same]" "the member route gave rules_per_prompt='$admin_read' (expected $limit): ${body:0:160}"
    fi

    if [ -z "$CD_MCP_URL" ]; then
      warn "context-delivery leg cannot reach the stand's mcp-server" \
        "the gate targets ${BASE:-?} and SMOKE_MCP_URL is not set; prompt[first-project], limits[control-unbounded] and limits[prompt-bounded] are NOT verified"
    else
      if [ "$control_n" -gt "$limit" ] && [[ "$control" == *"Project rules:"* ]]; then
        _cd_pass "limits[control-unbounded] without a limit the prompt hook delivers $control_n characters"
      else
        _cd_fail "limits[control-unbounded]" "without a limit the hook delivered $control_n characters — not more than $limit, so the bounded run below could not tell a limit from a small rulebook"
      fi

      # A fresh session, so no rotation turn of the control's is left to pass by.
      limited=$(_cd_prompt "$tmp/ai-council-conventions" "$root" "$tree" "$token" "$project_name" "$tag-limited")
      limited_n=$(_cd_chars <<<"$limited")
      # The account of what was left out is owed only when something WAS left out — when the same
      # rulebook, unlimited, carried more than the limit. Without that condition a small rulebook
      # would redden this marker for the control's reason, and the two would read as one failure.
      local says_why=1
      if [ "$control_n" -gt "$limit" ] && [[ "$limited" != *"Context delivery limits"* ]]; then
        says_why=0
      fi
      if [ "$limited_n" -le "$limit" ] && [ "$says_why" = "1" ]; then
        _cd_pass "limits[prompt-bounded] with a limit of $limit the prompt hook delivers $limited_n characters and says why"
      else
        _cd_fail "limits[prompt-bounded]" "with a limit of $limit the hook delivered $limited_n characters: ${limited:0:160}"
      fi
    fi

    if [ -z "$CD_MCP_URL" ]; then
      warn "context-delivery leg cannot reach the stand's mcp-server" \
        "the Read hook has the file's context rendered there, so limits[window-control], limits[window-honoured] and limits[unseen-not-held] are NOT verified"
    else
      _cd_window "$tmp/ai-council-conventions" "$root" "$token" "$project_id" "$project_name" "$tag" "$tmp"
      _cd_unseen "$tmp/ai-council-conventions" "$root" "$token" "$project_id" "$project_name" "$tag" "$tmp"
    fi
  fi

  # Leave nothing behind: removing the only membership deactivates the account.
  smoke_curl -s -o /dev/null -X DELETE "$BASE/api/v1/companies/$company/members/$uid" >/dev/null 2>&1 || true
  rm -rf "$tmp" 2>/dev/null || true
  return 0
}
