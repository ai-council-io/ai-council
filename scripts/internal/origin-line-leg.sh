#!/usr/bin/env bash
# Section 16zzp — a new entry from a session whose branch nobody measured follows what that session read
# (HK-D25, second and third amendments; HK-7.43 part 4v): one line read — the entry goes there; two lines
# neither of which sees the other — the entry is held and names them; the agent's choice among them puts
# it on that line and releases it, and a line it was not offered is refused.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN counters
# this file increments. Run alone, it defines a function and exits 0 having asserted nothing
# (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## The history it builds — in a repository of its own
#
#   main              one commit
#   smoke/origin-x    cut from main, one commit
#   smoke/origin-y    cut from main, one commit — a sibling: neither line sees the other
#
# Dated 2020 like 16zze's, and for the same reason. The project is not analysed; one branch pass.
# One entry is written on each sibling through REST, anchored to its branch.
#
# ## Why MCP sessions, and which server
#
# What a session read lives on its MCP connection (`mcp_server.knowledge_origin`): a 2026-07-28 call has
# no session and remembers nothing, so this leg opens sessions the way an interactive client does
# (`smoke_mcp_open`) on the RUNNING mcp-server, and names no client session and no tree — the writer
# whose branch nobody measured, which is the only writer the origin rule is for.
#
# ## Markers
#
#   origin-line[read-line-followed]   a session that read the entry on smoke/origin-x writes a new entry:
#                                     the receipt says it went to smoke/origin-x, found by origin, and
#                                     the entry is anchored there and not held (also the control that a
#                                     session's reads are remembered at all)
#   origin-line[held-between-lines]   a session that read the entries on BOTH siblings writes a new
#                                     entry: the receipt says it is held and names both lines, and the
#                                     stored entry carries the hold and both lines
#   origin-line[choice-releases]      choosing `main` (not offered) is refused and the entry stays held —
#                                     the control against a product that takes any name; choosing
#                                     smoke/origin-x moves it there and releases the hold
#
# ## TO SEE IT RED
#
#   SMOKE_ORIGIN_LINE_BREAK=<marker's word>   changes the question, never the product:
#     read-line-followed   the first session reads nothing before it writes
#     held-between-lines   the second session reads only the entry on smoke/origin-x
#     choice-releases      both choices name `main`, a line the hold never offered
#
# Offline, each marker is reddened by its own product mutation in
# tests/unit/test_release_gate/test_the_origin_line_leg_sees_a_write_placed_by_a_guess.py.
#
# ## Switches
#
#   SMOKE_ORIGIN_LINE_LEG=0          the leg is a declared skip
#   SMOKE_ORIGIN_LINE_HOST_PATH      an EMPTY directory under the install's /projects on the host,
#   SMOKE_ORIGIN_LINE_REPO_PATH      and the same directory as the stand sees it — both set by
#                                    `prepare_origin_line_fixture` in scripts/run-tests.sh
#   SMOKE_ORIGIN_LINE_BUDGET         seconds for the branch pass (default 300)
#   SMOKE_MCP_URL                    the MCP endpoint, when it is not the local stack's (smoke_mcp_url)
#
# ## What it does NOT do
#
# It reads through `get_knowledge` only — the one road the session's memory counts; a brief, a listing or
# a hook's delivery reach an agent too and are not counted (the memory's declared blind spot). A branch
# merged into another (MERGED_INTO) and a reconnect are not exercised. The writer measured by its tree is
# held by 16u.

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"
# shellcheck source=scripts/internal/smoke-branch-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-branch-lib.sh"
# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-mcp-lib.sh"

ORIGIN_LINE_X="smoke/origin-x"
ORIGIN_LINE_Y="smoke/origin-y"

_ol_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

_ol_pass() { # marker, sentence
  c green "  PASS  $1: $2"
  PASS=$((PASS + 1))
}

_ol_commit() {
  printf 'def %s():\n    return %s\n' "${2%.py}" "\"$2\"" > "$1/$2"
  smoke_dated_git "$1" add "$2"
  smoke_dated_git "$1" commit -q -m "$2"
}

# `_ol_build <host>` — main, and two siblings cut from it. Run inside a subshell that sets -e.
_ol_build() {
  git -c init.defaultBranch=main init -q "$1"
  _ol_commit "$1" ol_base.py
  smoke_dated_git "$1" checkout -q -b "$ORIGIN_LINE_X" main
  _ol_commit "$1" ol_x.py
  smoke_dated_git "$1" checkout -q -b "$ORIGIN_LINE_Y" main
  _ol_commit "$1" ol_y.py
  smoke_dated_git "$1" checkout -q main
}

# `_ol_seed <project> <repo> <branch> <title>` — an entry written by REST on <branch>; prints its fqn.
_ol_seed() {
  local body out
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[1], "tags": ["smoke"],
                  "content": "Written by the origin-line smoke leg on " + sys.argv[3] + ".",
                  "anchors": [{"repo_id": sys.argv[2], "branch": sys.argv[3]}]}))' "$4" "$2" "$3")
  out=$(smoke_send POST "$BASE/api/v1/projects/$1/knowledge?branch=$3&repo_id=$2" "$body")
  printf '%s' "${out%$'\n'*}" | smoke_json "d.get('fqn') or ''"
}

# `_ol_call <session> <tool> <json-arguments>` — one tool call on the leg's MCP session.
_ol_call() {
  smoke_mcp_session_call "$OL_MCP" "$OL_TOKEN" "$1" "$2" "$3"
}

# `_ol_args <python dict literal over p (project), f (fqn), t (title), l (line)> <project> [fqn] [title] [line]`
_ol_args() {
  python3 -c '
import json, sys
p, f, t, l = (sys.argv[2:] + ["", "", ""])[:4]
print(json.dumps(eval(sys.argv[1])))' "$@"
}

# `_ol_fqn <receipt>` — the fqn a store receipt names.
_ol_fqn() {
  printf '%s' "$1" | python3 -c '
import re, sys
match = re.search(r"<knowledge_stored fqn=\"([^\"]+)\"", sys.stdin.read())
print(match.group(1) if match else "")' 2>/dev/null || true
}

# `_ol_stored <project> <fqn>` — "<branches, comma-joined>|<held_reason or empty>|<held_lines, comma-joined>",
# read back by REST — another road than the tool that wrote it.
_ol_stored() {
  smoke_curl -s "$BASE/api/v1/projects/$1/knowledge/$2" 2>/dev/null \
    | smoke_json "','.join(sorted(d.get('branches') or [])) + '|' + (d.get('held_reason') or '') + '|' + ','.join(d.get('held_lines') or [])"
}

# `_ol_read <session> <project> <fqn>` — get_knowledge of one entry; prints nothing, the session remembers.
_ol_read() {
  _ol_call "$1" get_knowledge "$(_ol_args '{"project": p, "fqn": f}' "$2" "$3")" >/dev/null
}

# Never returns non-zero, like every leg here: under `set -euo pipefail` a leg that did would end the gate.
origin_line_leg() {
  local host="${SMOKE_ORIGIN_LINE_HOST_PATH:-}" path="${SMOKE_ORIGIN_LINE_REPO_PATH:-}"
  local budget="${SMOKE_ORIGIN_LINE_BUDGET:-300}" break_word="${SMOKE_ORIGIN_LINE_BREAK:-}"
  local followed="origin-line[read-line-followed]" held="origin-line[held-between-lines]"
  local chosen="origin-line[choice-releases]"
  local out verdict had_errexit=0 tag name body project repo fqn_x fqn_y session receipt new_fqn stored
  local wrong first second first_line
  if [ "${SMOKE_ORIGIN_LINE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  origin-line leg (SMOKE_ORIGIN_LINE_LEG=0) — that an unmeasured write follows what its session read is NOT verified on this run"
    return 0
  fi
  echo "--- 16zzp. Branches: a write nobody measured follows what its session read, and a hold between lines is the agent's choice ---"
  OL_MCP="$(smoke_mcp_url)"
  OL_TOKEN="${TOKEN:-}"
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "${SMOKE_TOKEN_FILE}" ]; then
    OL_TOKEN="$(cat "$SMOKE_TOKEN_FILE")"
  fi
  if [ -z "$host" ] || [ -z "$path" ]; then
    c yellow "  SKIP  $followed, $held, $chosen — SMOKE_ORIGIN_LINE_HOST_PATH is unset"
    c yellow "        no host-side /projects to build the leg's repository in; where an unmeasured write goes was NOT checked"
    return 0
  fi
  if [ -z "$OL_MCP" ] || [ -z "$OL_TOKEN" ]; then
    c yellow "  SKIP  $followed, $held, $chosen — no MCP endpoint (SMOKE_MCP_URL) or no token"
    c yellow "        where an unmeasured write goes was NOT checked"
    return 0
  fi
  if [ ! -d "$host" ] || [ -n "$(ls -A "$host" 2>/dev/null)" ]; then
    # Refused rather than cleared: a path from the environment that holds something may be anybody's.
    _ol_fail "$followed" "$host is not an empty directory, and the leg builds its history only in one it was handed empty"
    return 0
  fi
  if [ -n "$break_word" ]; then
    c yellow "        SMOKE_ORIGIN_LINE_BREAK=$break_word — origin-line[$break_word] must FAIL"
  fi

  # Plainly, never as a condition: bash suspends `set -e` inside one, and a history built halfway would then
  # read as built.
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( ( set -e; _ol_build "$host" ) 2>&1 )
  verdict=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  if [ "$verdict" != "0" ]; then
    _ol_fail "$followed" "the leg's repository could not be built (exit $verdict): ${out:0:200}"
    return 0
  fi

  tag=$(date +%s)
  name="smoke-origin-line-$tag"
  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$path\",\"language\":\"python\"}" 2>/dev/null || echo "")
  project=$(printf '%s' "$body" | smoke_json "d.get('id') or ''")
  if [ -z "$project" ]; then
    _ol_fail "$followed" "the leg's project could not be created: ${body:0:200}"
    return 0
  fi
  smoke_own_project "$project" "$name"

  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_ORIGIN_LINE_POLL:-1}")
  if [ -n "$verdict" ]; then
    _ol_fail "$followed" "the branch pass: $verdict"
    return 0
  fi
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" 2>/dev/null \
    | smoke_json "next((b.get('repo_id') for b in d.get('branches', []) if b.get('name') == '$ORIGIN_LINE_Y'), '')")
  if [ -z "$repo" ]; then
    _ol_fail "$followed" "after a branch pass the project lists no $ORIGIN_LINE_Y to write on"
    return 0
  fi
  fqn_x=$(_ol_seed "$project" "$repo" "$ORIGIN_LINE_X" "smoke origin read on x $tag")
  fqn_y=$(_ol_seed "$project" "$repo" "$ORIGIN_LINE_Y" "smoke origin read on y $tag")
  if [ -z "$fqn_x" ] || [ -z "$fqn_y" ]; then
    _ol_fail "$followed" "an entry could not be written on each line (on $ORIGIN_LINE_X: '$fqn_x', on $ORIGIN_LINE_Y: '$fqn_y')"
    return 0
  fi

  # ---- 1. One line read: the new entry goes there. ----
  session=$(smoke_mcp_open "$OL_MCP" "$OL_TOKEN")
  if [ -z "$session" ]; then
    _ol_fail "$followed" "$OL_MCP opened no MCP session (no Mcp-Session-Id on initialize)"
    return 0
  fi
  [ "$break_word" = "read-line-followed" ] || _ol_read "$session" "$project" "$fqn_x"
  receipt=$(_ol_call "$session" store_knowledge \
    "$(_ol_args '{"project": p, "type": "note", "title": t, "affected_patterns": [], "content": "Written after reading one line."}' \
      "$project" "" "smoke origin follows $tag")")
  new_fqn=$(_ol_fqn "$receipt")
  stored=$([ -z "$new_fqn" ] || _ol_stored "$project" "$new_fqn")
  if [[ "$receipt" == *"<branch_derived branch=\"$ORIGIN_LINE_X\""*'found_by="origin"'* && "$stored" == "$ORIGIN_LINE_X||" ]]; then
    _ol_pass "$followed" "a session that read the entry on $ORIGIN_LINE_X wrote its new entry there, found by origin, not held"
  elif [ -z "$new_fqn" ]; then
    _ol_fail "$followed" "the write after reading $ORIGIN_LINE_X stored nothing: ${receipt:0:200}"
  else
    _ol_fail "$followed" "the write after reading $ORIGIN_LINE_X was not placed there by origin (stored '$stored'): ${receipt:0:200}"
  fi

  # ---- 2. Two sibling lines read: held, both named. ----
  session=$(smoke_mcp_open "$OL_MCP" "$OL_TOKEN")
  _ol_read "$session" "$project" "$fqn_x"
  [ "$break_word" = "held-between-lines" ] || _ol_read "$session" "$project" "$fqn_y"
  receipt=$(_ol_call "$session" store_knowledge \
    "$(_ol_args '{"project": p, "type": "note", "title": t, "affected_patterns": [], "content": "Written after reading two lines."}' \
      "$project" "" "smoke origin held $tag")")
  new_fqn=$(_ol_fqn "$receipt")
  stored=$([ -z "$new_fqn" ] || _ol_stored "$project" "$new_fqn")
  if [[ "$receipt" == *"<held "*"lines=\"$ORIGIN_LINE_X, $ORIGIN_LINE_Y\""* && "$stored" == *"|"?*"|$ORIGIN_LINE_X,$ORIGIN_LINE_Y" ]]; then
    _ol_pass "$held" "a session that read both siblings wrote an entry held between them, both lines named and stored"
  elif [ -z "$new_fqn" ]; then
    _ol_fail "$held" "the write after reading both lines stored nothing: ${receipt:0:200}"
  else
    _ol_fail "$held" "the write after reading both lines was not held between them (stored '$stored'): ${receipt:0:200}"
  fi

  # ---- 3. The agent's choice: a line not offered is refused; an offered one places and releases. ----
  if [ -z "$new_fqn" ] || [[ "$stored" != *"|"?*"|"* ]]; then
    c yellow "  WARN  $chosen — not judged: there is no held entry to choose a line for"
    WARN=$((WARN + 1))
    return 0
  fi
  wrong=$(_ol_call "$session" update_knowledge \
    "$(_ol_args '{"project": p, "fqn": f, "choose_line": l}' "$project" "$new_fqn" "" "main")")
  first=$(_ol_stored "$project" "$new_fqn")
  first_line="$ORIGIN_LINE_X"
  if [ "$break_word" = "choice-releases" ]; then first_line="main"; fi
  receipt=$(_ol_call "$session" update_knowledge \
    "$(_ol_args '{"project": p, "fqn": f, "choose_line": l}' "$project" "$new_fqn" "" "$first_line")")
  second=$(_ol_stored "$project" "$new_fqn")
  if [[ "$wrong" != *"<branch_moved"* && "$first" == "$stored" \
        && "$receipt" == *"<branch_moved"*"to=\"$ORIGIN_LINE_X\""* && "$receipt" == *"<hold_released"* \
        && "$second" == "$ORIGIN_LINE_X||" ]]; then
    _ol_pass "$chosen" "choosing main was refused and kept the hold; choosing $ORIGIN_LINE_X moved the entry there and released it"
  elif [[ "$wrong" == *"<branch_moved"* || "$first" != "$stored" ]]; then
    _ol_fail "$chosen" "choosing main, a line the hold never offered, changed the entry (now '$first'): ${wrong:0:200}"
  else
    _ol_fail "$chosen" "choosing $first_line did not place the entry on $ORIGIN_LINE_X and release it (now '$second'): ${receipt:0:200}"
  fi
  return 0
}
