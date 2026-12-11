#!/usr/bin/env bash
# Section 16zze — a write never reaches knowledge its writer's line does not see: an edit of an entry
# on a sibling branch is refused and leaves it whole, and a store by that entry's title writes a new
# entry on the writer's branch instead of overwriting it (program BR, stage BR-1).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## The history it builds — in a repository of its own
#
#   main             one commit
#   smoke/write-x    cut from main, one commit
#   smoke/write-y    cut from main, one commit — a sibling: neither line holds the other
#
# Commits are dated 2020, like 16zl's: a line committed inside the activity window gets an overlay
# build, work this leg has no use for. The project is not analysed; its one branch pass prepares the
# project root itself (defect 973083ff).
#
# The writer states its line the way the Knowledge page does (`?branch=&repo_id=` on the write,
# BR-1.4). An agent's tool measures the same line from its tree and sends the same fields (BR-1.1);
# graph-service judges both by one rule.
#
# ## Markers
#
#   branch-writes[unseen-edit-refused]   an edit from smoke/write-x of the entry on smoke/write-y is
#                                        answered 409 and the entry's body is unchanged — while an
#                                        edit of smoke/write-x's own entry from the same line lands
#                                        (the control: a product that refuses every edit fails here)
#   branch-writes[namesake-kept]         a store by title from smoke/write-x with the title of the
#                                        entry on smoke/write-y writes a NEW entry, on smoke/write-x,
#                                        names the one it left alone, and leaves that one's body whole
#
# Both stand on a control read: a reader on smoke/write-x must NOT be given the entry on
# smoke/write-y. If it is, neither marker can tell a refusal from a product that never refuses, and
# both say so instead of passing.
#
# ## TO SEE IT RED
#
#   SMOKE_BRANCH_WRITES_LINE=smoke/write-y   the writer states the entry's OWN line for every write,
#                                            so a product that is right lets both through: the edit
#                                            lands and the store finds its namesake — both markers
#                                            FAIL. The product is untouched; only the line it is
#                                            entitled to judge by is changed.
#
# Offline, each marker is reddened by its own product mutation in
# tests/unit/test_release_gate/test_the_branch_writes_leg_sees_a_write_the_product_lets_through.py.
#
# ## Switches
#
#   SMOKE_BRANCH_WRITES_LEG=0          the leg is a declared skip
#   SMOKE_BRANCH_WRITES_HOST_PATH      an EMPTY directory under the install's /projects on the host,
#   SMOKE_BRANCH_WRITES_REPO_PATH      and the same directory as the stand sees it — both set by
#                                      `prepare_branch_writes_fixture` in scripts/run-tests.sh
#   SMOKE_BRANCH_WRITES_BUDGET         seconds for the branch pass (default 300)
#
# ## What it does NOT do
#
# It writes through REST, so the MCP half — the tool measuring the line from the caller's tree — is
# held by tests/unit/test_mcp_server/test_a_write_goes_out_from_the_writer_s_measured_line.py. The
# other roads by an existing entry (delete, restore, merge, supersede, approve, archive) share the
# check this leg reddens and are each held on a real Neo4j by
# tests/integration/test_a_write_never_reaches_an_entry_its_line_cannot_see_neo4j.py.

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"
# shellcheck source=scripts/internal/smoke-branch-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-branch-lib.sh"

BRANCH_WRITES_X="smoke/write-x"
BRANCH_WRITES_Y="smoke/write-y"

_bw_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

_bw_commit() {
  printf 'def %s():\n    return %s\n' "${2%.py}" "\"$2\"" > "$1/$2"
  smoke_dated_git "$1" add "$2"
  smoke_dated_git "$1" commit -q -m "$2"
}

# `_bw_build <host>` — main, and two siblings cut from it. Run inside a subshell that sets -e.
_bw_build() {
  git -c init.defaultBranch=main init -q "$1"
  _bw_commit "$1" bw_base.py
  smoke_dated_git "$1" checkout -q -b "$BRANCH_WRITES_X" main
  _bw_commit "$1" bw_x.py
  smoke_dated_git "$1" checkout -q -b "$BRANCH_WRITES_Y" main
  _bw_commit "$1" bw_y.py
  smoke_dated_git "$1" checkout -q main
}

# `_bw_store <project> <repo> <line> <branch> <title> <content> <upsert>` — a store by REST from
# <line>, anchored to <branch>. Prints the answer as `smoke_send` does.
_bw_store() {
  local body
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[1], "content": sys.argv[2], "tags": ["smoke"],
                  "upsert_by_title": sys.argv[3] == "true",
                  "anchors": [{"repo_id": sys.argv[4], "branch": sys.argv[5]}]}))' "$5" "$6" "$7" "$2" "$4")
  smoke_send POST "$BASE/api/v1/projects/$1/knowledge?branch=$3&repo_id=$2" "$body"
}

# `_bw_body <project> <fqn>` — the entry's stored body, read by identity.
_bw_body() {
  smoke_curl -s "$BASE/api/v1/projects/$1/knowledge/$2" 2>/dev/null | smoke_json "d.get('content') or ''"
}

# `_bw_edit <project> <repo> <line> <fqn> <content>` — an edit from <line>; prints the HTTP status.
_bw_edit() {
  local body out
  body=$(python3 -c 'import json, sys; print(json.dumps({"content": sys.argv[1]}))' "$5")
  out=$(smoke_send PUT "$BASE/api/v1/projects/$1/knowledge/$4?branch=$3&repo_id=$2" "$body")
  printf '%s' "${out##*$'\n'}"
}

# Never returns non-zero, like every leg here: under `set -euo pipefail` a leg that did would end
# the whole gate.
branch_writes_leg() {
  local host="${SMOKE_BRANCH_WRITES_HOST_PATH:-}" path="${SMOKE_BRANCH_WRITES_REPO_PATH:-}"
  local budget="${SMOKE_BRANCH_WRITES_BUDGET:-300}" line out had_errexit=0 tag name body project repo verdict
  local word_x word_y fqn_x fqn_y seen theirs="" ours="" code_y code_x after_y after_x before_y stored new_fqn named
  local refused_marker="branch-writes[unseen-edit-refused]" kept_marker="branch-writes[namesake-kept]"
  if [ "${SMOKE_BRANCH_WRITES_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  branch-writes leg (SMOKE_BRANCH_WRITES_LEG=0) — that a write never reaches knowledge its line does not see is NOT verified on this run"
    return 0
  fi
  echo "--- 16zze. Branches: a write never reaches knowledge its writer's line does not see ---"
  if [ -z "$host" ] || [ -z "$path" ]; then
    c yellow "  SKIP  $refused_marker, $kept_marker — SMOKE_BRANCH_WRITES_HOST_PATH is unset"
    c yellow "        no host-side /projects to build the leg's repository in; writes across branches were NOT checked"
    return 0
  fi
  if [ ! -d "$host" ] || [ -n "$(ls -A "$host" 2>/dev/null)" ]; then
    # Refused rather than cleared: a path from the environment that holds something may be anybody's.
    _bw_fail "$refused_marker" "$host is not an empty directory, and the leg builds its history only in one it was handed empty"
    return 0
  fi
  line="${SMOKE_BRANCH_WRITES_LINE:-$BRANCH_WRITES_X}"
  if [ "$line" != "$BRANCH_WRITES_X" ]; then
    c yellow "        every write states $line (SMOKE_BRANCH_WRITES_LINE) — $refused_marker and $kept_marker must FAIL"
  fi

  # Plainly, never as a condition: bash suspends `set -e` inside one, and a history built halfway
  # would then read as built.
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( ( set -e; _bw_build "$host" ) 2>&1 )
  verdict=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  if [ "$verdict" != "0" ]; then
    _bw_fail "$refused_marker" "the leg's repository could not be built (exit $verdict): ${out:0:200}"
    return 0
  fi

  tag=$(date +%s)
  name="smoke-branch-writes-$tag"
  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$path\",\"language\":\"python\"}" 2>/dev/null || echo "")
  project=$(printf '%s' "$body" | smoke_json "d.get('id') or ''")
  if [ -z "$project" ]; then
    _bw_fail "$refused_marker" "the leg's project could not be created: ${body:0:200}"
    return 0
  fi
  smoke_own_project "$project" "$name"

  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_BRANCH_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _bw_fail "$refused_marker" "the branch pass: $verdict"
    return 0
  fi
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" 2>/dev/null \
    | smoke_json "next((b.get('repo_id') for b in d.get('branches', []) if b.get('name') == '$BRANCH_WRITES_Y'), '')")
  if [ -z "$repo" ]; then
    _bw_fail "$refused_marker" "after a branch pass the project lists no $BRANCH_WRITES_Y to write on"
    return 0
  fi

  word_x="bwx$tag"
  word_y="bwy$tag"
  theirs="Written by the branch-writes smoke leg on $BRANCH_WRITES_Y."
  ours="Written by the branch-writes smoke leg on $BRANCH_WRITES_X."
  out=$(_bw_store "$project" "$repo" "$BRANCH_WRITES_Y" "$BRANCH_WRITES_Y" "smoke $word_y" "$theirs" false)
  fqn_y=$(printf '%s' "${out%$'\n'*}" | smoke_json "d.get('fqn') or ''")
  out=$(_bw_store "$project" "$repo" "$BRANCH_WRITES_X" "$BRANCH_WRITES_X" "smoke $word_x" "$ours" false)
  fqn_x=$(printf '%s' "${out%$'\n'*}" | smoke_json "d.get('fqn') or ''")
  if [ -z "$fqn_y" ] || [ -z "$fqn_x" ]; then
    _bw_fail "$refused_marker" "an entry could not be written on each line (on $BRANCH_WRITES_Y: '${fqn_y}', on $BRANCH_WRITES_X: '${fqn_x}')"
    return 0
  fi

  seen=$(smoke_curl -s "$BASE/api/v1/projects/$project/knowledge?branch=$BRANCH_WRITES_X&repo_id=$repo&name_match=$word_y&limit=5" \
    2>/dev/null | smoke_json "str(d.get('total'))")
  if [ "$seen" != "0" ]; then
    _bw_fail "$refused_marker" "a reader on $BRANCH_WRITES_X was given '${seen:-nothing}' entries of $BRANCH_WRITES_Y, not 0 — a refused write then proves nothing"
    _bw_fail "$kept_marker" "not judged: the line the writer stands on sees the entry it must not touch"
    return 0
  fi

  code_y=$(_bw_edit "$project" "$repo" "$line" "$fqn_y" "Rewritten from $line.")
  after_y=$(_bw_body "$project" "$fqn_y")
  code_x=$(_bw_edit "$project" "$repo" "$line" "$fqn_x" "Rewritten from $line.")
  after_x=$(_bw_body "$project" "$fqn_x")
  if [ "$code_y" = "409" ] && [ "$after_y" = "$theirs" ] && [ "$code_x" = "200" ] && [ "$after_x" != "$ours" ]; then
    c green "  PASS  $refused_marker: an edit of $BRANCH_WRITES_Y's entry from $BRANCH_WRITES_X is refused and the entry is whole; its own entry is edited"
    PASS=$((PASS + 1))
  elif [ "$code_y" = "409" ] && [ "$code_x" != "200" ]; then
    _bw_fail "$refused_marker" "the edit of the line's OWN entry was answered $code_x too — the product refuses edits, not edits out of sight"
  elif [ "$after_y" != "$theirs" ]; then
    _bw_fail "$refused_marker" "an edit from $line answered $code_y and the entry on $BRANCH_WRITES_Y now reads '${after_y:0:80}'"
  else
    _bw_fail "$refused_marker" "an edit from $line of the entry on $BRANCH_WRITES_Y answered '${code_y:-nothing}', not 409 (own edit: $code_x)"
  fi

  # Against the body as it stands now, not as written: a red edit above may already have changed it.
  before_y=$(_bw_body "$project" "$fqn_y")
  out=$(_bw_store "$project" "$repo" "$line" "$line" "smoke $word_y" "Stored by title from $line." true)
  stored="${out%$'\n'*}"
  new_fqn=$(printf '%s' "$stored" | smoke_json "d.get('fqn') or ''")
  named=$(printf '%s' "$stored" \
    | smoke_json "'yes' if any(e.get('fqn') == '$fqn_y' for e in (d.get('upsert_unseen') or {}).get('entries') or []) else 'no'")
  after_y=$(_bw_body "$project" "$fqn_y")
  if [ -n "$new_fqn" ] && [ "$new_fqn" != "$fqn_y" ] && [ "$after_y" = "$before_y" ] && [ "$named" = "yes" ]; then
    c green "  PASS  $kept_marker: a store by the title of $BRANCH_WRITES_Y's entry wrote a new entry on $BRANCH_WRITES_X and named the one it left whole"
    PASS=$((PASS + 1))
  elif [ "$new_fqn" = "$fqn_y" ] || [ "$after_y" != "$before_y" ]; then
    _bw_fail "$kept_marker" "a store by title from $line rewrote the entry on $BRANCH_WRITES_Y (answer fqn '${new_fqn}', its body now '${after_y:0:80}')"
  elif [ -z "$new_fqn" ]; then
    _bw_fail "$kept_marker" "a store by title from $line wrote nothing: ${stored:0:200}"
  else
    _bw_fail "$kept_marker" "a store by title from $line wrote a new entry but its answer does not name $fqn_y as the one left alone"
  fi
  return 0
}
