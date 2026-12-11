#!/usr/bin/env bash
# Gate leg 16zj — a brief asked by a CLASS NAME speaks for the class's file and its methods, names
# that file, and opens the place it is in for the KB-first gate.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## What this exists to catch
#
# Measured 2026-10-27 on keycloak (`knowledge/note/8c78851ce7374f6e95e88c81f5ac2622`): an agent asked
# `brief_me_on("DefaultBruteForceProtector")`, was told "No saved knowledge", while the brief of the
# class's FILE carried seven tickets — four bound to the file, three to the class's methods. Then
# its `Read` of that file was refused by the KB-first gate, because a question by name named no
# place. Every test and every smoke leg was green: the fixtures asked about places by PATH, ADR-186
# had pinned "a class speaks for itself alone" as the specification, and no leg looked inside a
# brief (`knowledge/note/3fb42d91139f4f6186486b1faf4d31d7`). Fixed the same day (amendments to ADR-179
# and ADR-186): the brief names the target's file, the class speaks for what holds it and what it
# holds, and the gate's marker hook opens the file's place from the brief's answer.
#
# ## The leg brings its own material and takes it back
#
# Two entries in the project the smoke analysed: one anchored to `inventory/models.py`, one to the
# method `inventory.models.Item.needs_restock`. An entry that binds to nothing is taken back at once
# and the leg says so — every marker below would then be about an empty brief.
#
# ## Markers — each guarded by its control, so a mutation reddens exactly one
#
#   path-brief-carries-both   control: the brief of the FILE carries both entries, so the material
#                             is bound and deliverable; the three class markers are judged only then
#   names-its-file            `brief_me_on(target="Item")` names the file in its `<brief>` tag
#   carries-its-file          the class's brief carries the entry on its file (what holds it)
#   carries-its-methods       the class's brief carries the entry on its method (what it holds)
#   gate-refuses-unasked      control: a fresh agent that asked nothing is refused a Read of the file,
#                             so "let through" below can mean something
#   opens-its-place           a fresh agent whose ONLY question was the brief by class name, its real
#                             answer handed to the marker hook, is let through. No refusal comes first:
#                             a refused territory is opened by ANY knowledge call (`kb-pending`), which
#                             is how leg 16v passes on a marker that never reads the answer
#
# Each is seen red offline, against a stand-in MCP server answering through the real formatter and
# a copy of the real hooks, in
# tests/unit/test_release_gate/test_the_brief_by_name_leg_sees_a_class_that_speaks_only_for_itself.py.
#
# ## What it does not see
#
# - Only Python, only one class: the Java and TypeScript shapes are held by
#   tests/integration/test_an_entity_in_a_file_speaks_for_what_holds_it_neo4j.py.
# - The order of a brief (the target's own entries before its file's) — the same integration test.
# - The client's own shape of `tool_response`: the leg hands the hook the tool's text, as leg 16v
#   does; the program unwraps every shape of a tool's answer it knows (`tool_answer.rs`).
#
# ## The hooks run in a state root of their own
#
# This checkout's knowledge-base gate and its marker (the hook program — `council-hooks kb-gate` since
# HK-3.2, `council-hooks kb-marker` since HK-3.3), against the analysed tree, with
# `AI_COUNCIL_STATE_ROOT`, the session-marker directory, the log, the experiments file and the
# client's config directory (`CLAUDE_CONFIG_DIR`) under the leg's temporary directory. The project is
# named to the hooks through the name cache in that root, and the MCP server is registered in that
# config (`_bbn_prepare_the_hooks`), so nothing a live session on this machine reads is written, no
# project-name cache is left behind for the smoke's project once it is deleted, and the operator's own
# registration — the gate fails open without one — cannot decide the verdict.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-mcp-lib.sh"
# shellcheck source=scripts/internal/smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

BRIEF_BY_NAME_SUBJECT="inventory/models.py"
BRIEF_BY_NAME_CLASS="Item"
BRIEF_BY_NAME_METHOD="inventory.models.Item.needs_restock"
BRIEF_BY_NAME_MARKER="Written by gate leg 16zj"
#: The name the hooks are told the analysed tree goes by — only in the leg's own state root.
BRIEF_BY_NAME_PROJECT_NAME="smoke-brief-by-name"

_bbn_pass() { c green "  PASS  $1"; PASS=$((PASS + 1)); }

_bbn_fail() {
  c red "  FAIL  $1"
  c red "        $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - brief-by-name: $2"
}

# One entry anchored to `pattern`. Prints its fqn; on any failure prints nothing and leaves the reason
# in "$tmp/seed-<label>.reason". Returns 0 always, like every leg helper.
_bbn_seed() {
  local token="$1" project="$2" label="$3" pattern="$4" tmp="$5" title="$6" body code answer fqn linked
  body=$(python3 - "$title" "$pattern" "$BRIEF_BY_NAME_MARKER" <<'PY'
import json, sys
title, pattern, marker = sys.argv[1:4]
print(json.dumps({
    "type": "note", "title": title, "format": "markdown", "tags": ["smoke-brief-by-name"],
    "content": f"{marker} so a brief of the class Item has something of {pattern} to carry.",
    "affected_patterns": [pattern],
}))
PY
) || { echo "could not build the entry body" > "$tmp/seed-$label.reason"; return 0; }
  code=$(curl -s --max-time 30 -o "$tmp/seed-$label.json" -w "%{http_code}" -X POST \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
    -d "$body" "$BASE/api/v1/projects/$project/knowledge" 2>/dev/null || echo "000")
  answer=$(python3 -c 'import json, sys
d = json.load(open(sys.argv[1]))
print(d.get("fqn", ""), d.get("linked_count", ""))' "$tmp/seed-$label.json" 2>/dev/null || echo "")
  fqn="${answer%% *}"
  linked="${answer#* }"
  if [ "$code" != "201" ] || [ -z "$fqn" ]; then
    echo "writing the $label entry answered HTTP $code: $(head -c 160 "$tmp/seed-$label.json" 2>/dev/null)" \
      > "$tmp/seed-$label.reason"
    return 0
  fi
  if [ "$linked" = "0" ]; then
    # stdout is this function's return value, so nothing but the fqn may reach it.
    _bbn_unseed "$token" "$project" "$fqn"
    echo "the $label entry bound to nothing — $pattern is not in the analysed project" > "$tmp/seed-$label.reason"
    return 0
  fi
  echo "$fqn"
  return 0
}

_bbn_unseed() {
  [ -n "$3" ] || return 0
  curl -s --max-time 20 -o /dev/null -X DELETE -H "Authorization: Bearer $1" \
    "$BASE/api/v1/projects/$2/knowledge/$3" >/dev/null 2>&1 || true
  return 0
}

# One hook invocation as Claude Code makes it, in the leg's own state root. With an answer file it
# is the PostToolUse of `brief_me_on(target=<class>)` carrying that answer; without one, a Read of
# the subject file.
_bbn_hook() {
  local hooks="$1" tree="$2" tmp="$3" session="$4" hook="$5" event="$6" tool="$7" answer="$8" out="$9"
  local payload
  payload=$(python3 - "$event" "$tool" "$tree" "$session" "$tmp" "$answer" \
    "$BRIEF_BY_NAME_SUBJECT" "$BRIEF_BY_NAME_CLASS" <<'PY' 2>/dev/null
import json, sys
event, tool, tree, session, tmp, answer, subject, klass = sys.argv[1:9]
body = {"hook_event_name": event, "session_id": session, "cwd": tree,
        "transcript_path": f"{tmp}/{session}.jsonl", "tool_name": tool}
if answer:
    body["tool_input"] = {"target": klass}
    body["tool_response"] = open(answer, encoding="utf-8").read()
else:
    body["tool_input"] = {"file_path": f"{tree}/{subject}"}
print(json.dumps(body))
PY
) || return 0
  CLAUDE_PROJECT_DIR="$tree" \
  CLAUDE_CONFIG_DIR="$tmp/claude" \
  AI_COUNCIL_PROJECT_NAME="$BRIEF_BY_NAME_PROJECT_NAME" \
  AI_COUNCIL_STATE_ROOT="$tmp/state" \
  AI_COUNCIL_SESSION_MARKER_DIR="$tmp/sessions" \
  AI_COUNCIL_HOOK_LOG_FILE="$tmp/hooks.log" \
  AI_COUNCIL_URL="${BASE:-}" \
  AI_COUNCIL_TELEMETRY_ENABLED=false \
    smoke_hook_exec "$hooks" "$hook" "${bbn_program:-}" <<<"$payload" > "$out" 2>"$out.err" || true
  return 0
}

_bbn_denied() {
  grep -q '"permissionDecision"[[:space:]]*:[[:space:]]*"deny"' "$1" 2>/dev/null
}

# Makes the hooks see what an agent with the base connected sees, whatever this machine's own
# configuration says:
#   - which project the analysed tree is, through the hooks' own name cache — the hook program is
#     asked where that cache lives under the leg's root (`place project-resolution`), so the path
#     cannot drift from it;
#   - an `ai-council` MCP server registered in the client's config. The gate fails open for a client
#     without one (it cannot send it to a base it does not have), so on a machine whose operator
#     never registered the server the control below would be red for the machine, not the product.
_bbn_prepare_the_hooks() {
  local program="$1" tree="$2" tmp="$3" project="$4" mcp_url="$5" cache
  cache="$(AI_COUNCIL_STATE_ROOT="$tmp/state" "$program" place project-resolution \
    "$tree" "$BRIEF_BY_NAME_PROJECT_NAME" 2>/dev/null)" || cache=""
  if [ -n "$cache" ]; then
    printf '%s' "$project" > "$cache" 2>/dev/null || true
  fi
  mkdir -p "$tmp/claude"
  python3 -c 'import json, sys
json.dump({"mcpServers": {"ai-council": {"type": "http", "url": sys.argv[2]}}}, open(sys.argv[1], "w"))' \
    "$tmp/claude/.claude.json" "$mcp_url" 2>/dev/null || true
  return 0
}

# The three markers about the brief by class name. `$5` says whether the control held.
_bbn_judge_class_brief() {
  local class_brief="$1" file_title="$2" method_title="$3" named_out="$4" control="$5"
  local file_tag="<brief[^>]*file=\"[^\"]*${BRIEF_BY_NAME_SUBJECT//./\\.}\""
  if [[ "$class_brief" =~ $file_tag ]]; then
    _bbn_pass "brief-by-name[names-its-file]: the brief of '$BRIEF_BY_NAME_CLASS' names $BRIEF_BY_NAME_SUBJECT"
    echo 1 > "$named_out"
  else
    _bbn_fail "brief-by-name[names-its-file]: the brief of '$BRIEF_BY_NAME_CLASS' does not name its file" \
      "no file=\"…$BRIEF_BY_NAME_SUBJECT\" on its <brief> tag: $(printf '%s' "$class_brief" | tr '\n' ' ' | cut -c1-200)"
  fi
  if [ "$control" != "1" ]; then
    warn "the class brief's knowledge was not judged" \
      "the brief of the FILE did not carry the leg's entries (control), so a class brief without them proves nothing; carries-its-file and carries-its-methods are UNVERIFIED"
    return 0
  fi
  if [[ "$class_brief" == *"$file_title"* ]]; then
    _bbn_pass "brief-by-name[carries-its-file]: the class's brief carries the entry on its file"
  else
    _bbn_fail "brief-by-name[carries-its-file]: the class's brief left out the entry on its file" \
      "asked by name, the class speaks only for itself — the brief of its file carried '$file_title'"
  fi
  if [[ "$class_brief" == *"$method_title"* ]]; then
    _bbn_pass "brief-by-name[carries-its-methods]: the class's brief carries the entry on its method"
  else
    _bbn_fail "brief-by-name[carries-its-methods]: the class's brief left out the entry on its method" \
      "a class does not speak for what it holds — the brief of its file carried '$method_title'"
  fi
  return 0
}

# The gate half: a fresh agent is refused (control), and a fresh agent whose only question was the
# brief by class name is let through once the marker hook has read that brief's answer.
_bbn_judge_the_gate() {
  local hooks="$1" tree="$2" tmp="$3" session="$4" named="$5"
  _bbn_hook "$hooks" "$tree" "$tmp" "${session}-unasked" "$SMOKE_KB_GATE_HOOK" PreToolUse Read "" "$tmp/g0"
  if ! _bbn_denied "$tmp/g0"; then
    _bbn_fail "brief-by-name[gate-refuses-unasked]: the KB-first gate let an agent that asked nothing read $BRIEF_BY_NAME_SUBJECT" \
      "the gate is not refusing on this checkout, so 'let through after the brief' would pass on anything — $(head -c 160 "$tmp/g0.err" 2>/dev/null)"
    return 0
  fi
  _bbn_pass "brief-by-name[gate-refuses-unasked]: an agent that asked nothing is refused (control)"
  if [ "$named" != "1" ]; then
    warn "whether the brief opens its place was not judged" \
      "the brief named no file, so the marker hook had nothing to open; opens-its-place is UNVERIFIED"
    return 0
  fi
  _bbn_hook "$hooks" "$tree" "$tmp" "${session}-asked" "$SMOKE_KB_MARKER_HOOK" PostToolUse \
    mcp__ai-council__brief_me_on "$tmp/class.brief" "$tmp/m1"
  _bbn_hook "$hooks" "$tree" "$tmp" "${session}-asked" "$SMOKE_KB_GATE_HOOK" PreToolUse Read "" "$tmp/g1"
  if _bbn_denied "$tmp/g1"; then
    _bbn_fail "brief-by-name[opens-its-place]: asked about '$BRIEF_BY_NAME_CLASS' by name, the agent was still refused $BRIEF_BY_NAME_SUBJECT" \
      "the marker hook did not open the place the brief named — the keycloak refusal of 2026-10-27"
  else
    _bbn_pass "brief-by-name[opens-its-place]: the brief by class name opens the place of its file"
  fi
  return 0
}

brief_by_name_leg() {
  local project_id="${1:-}" token="${TOKEN:-}" tmp="" repo_root hooks tree mcp_url session run
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  hooks="${SMOKE_BRIEF_BY_NAME_HOOKS:-$repo_root/scripts/hooks/ai-council-conventions}"
  if [ "${SMOKE_BRIEF_BY_NAME_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  brief-by-name leg (SMOKE_BRIEF_BY_NAME_LEG=0) — a brief by class name is NOT verified"
    return 0
  fi
  # The smoke's token lives ten minutes and a run takes longer: the live one is in the file
  # `smoke_curl` refreshes.
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "${SMOKE_TOKEN_FILE}" ]; then
    token="$(cat "$SMOKE_TOKEN_FILE")"
  fi
  tree="${SMOKE_REPO_HOST_PATH:-}"
  mcp_url="$(smoke_mcp_url)"
  if [ -z "$token" ] || [ -z "$project_id" ] || [ -z "${BASE:-}" ]; then
    warn "the brief-by-name leg has no token, project or gateway" \
      "sections 3 and 11 must have run first; a brief by class name is UNVERIFIED"
    return 0
  fi
  if [ -z "$tree" ] || [ ! -f "$tree/$BRIEF_BY_NAME_SUBJECT" ]; then
    warn "the analysed tree is not visible from this host" \
      "SMOKE_REPO_HOST_PATH=${SMOKE_REPO_HOST_PATH:-unset} holds no $BRIEF_BY_NAME_SUBJECT; a brief by class name is UNVERIFIED"
    return 0
  fi
  if [ -z "$mcp_url" ]; then
    warn "no MCP endpoint for the brief-by-name leg" \
      "the gate targets $BASE and SMOKE_MCP_URL is not set; a brief by class name is UNVERIFIED"
    return 0
  fi

  tmp="$(mktemp -d)"
  run="$(date +%s)-$$"
  session="smoke-brief-by-name-$run"
  local file_title="smoke 16zj entry on the file $run" method_title="smoke 16zj entry on the method $run"
  local file_fqn method_fqn
  file_fqn="$(_bbn_seed "$token" "$project_id" file "$BRIEF_BY_NAME_SUBJECT" "$tmp" "$file_title")"
  method_fqn="$(_bbn_seed "$token" "$project_id" method "$BRIEF_BY_NAME_METHOD" "$tmp" "$method_title")"
  if [ -z "$file_fqn" ] || [ -z "$method_fqn" ]; then
    warn "the brief-by-name leg could not plant its material" \
      "$(cat "$tmp"/seed-*.reason 2>/dev/null | tr '\n' ' ') — a brief by class name is UNVERIFIED"
  else
    local path_brief class_brief control=0
    path_brief="$(smoke_mcp_call "$mcp_url" "$token" "$session" brief_me_on \
      "{\"project\":\"$project_id\",\"target\":\"$BRIEF_BY_NAME_SUBJECT\"}")"
    class_brief="$(smoke_mcp_call "$mcp_url" "$token" "$session" brief_me_on \
      "{\"project\":\"$project_id\",\"target\":\"$BRIEF_BY_NAME_CLASS\"}")"
    printf '%s' "$class_brief" > "$tmp/class.brief"
    if [[ "$path_brief" == *"$file_title"* ]] && [[ "$path_brief" == *"$method_title"* ]]; then
      _bbn_pass "brief-by-name[path-brief-carries-both]: the brief of $BRIEF_BY_NAME_SUBJECT carries both entries (control)"
      control=1
    else
      _bbn_fail "brief-by-name[path-brief-carries-both]: the brief of $BRIEF_BY_NAME_SUBJECT left out an entry anchored to it" \
        "the path road no longer carries a file's own and its methods' knowledge: $(printf '%s' "$path_brief" | tr '\n' ' ' | cut -c1-200)"
    fi
    echo 0 > "$tmp/named"
    _bbn_judge_class_brief "$class_brief" "$file_title" "$method_title" "$tmp/named" "$control"
    # The gate runs on the hook program: read by `_bbn_hook` below, through bash's dynamic scope.
    local bbn_program
    bbn_program="$(smoke_hook_program "$hooks" "$repo_root")"
    if [ -z "$bbn_program" ] || [ ! -x "$bbn_program" ]; then
      _bbn_fail "brief-by-name[gate-refuses-unasked]: no hook program to run the knowledge-base gate with" \
        "SMOKE_HOOK_PROGRAM, an install beside the package, or cargo to build council-hooks/ — the gate is NOT verified"
    else
      _bbn_prepare_the_hooks "$bbn_program" "$tree" "$tmp" "$project_id" "$mcp_url"
      _bbn_judge_the_gate "$hooks" "$tree" "$tmp" "$session" "$(cat "$tmp/named" 2>/dev/null || echo 0)"
    fi
  fi
  _bbn_unseed "$token" "$project_id" "$file_fqn"
  _bbn_unseed "$token" "$project_id" "$method_fqn"
  [ -n "$tmp" ] && rm -rf "${tmp:?}"
  return 0
}
