#!/usr/bin/env bash
# Section 16zzl — a branch reads its default branch as of the commit it was cut from: knowledge
# written on main after the cut is not seen until the branch is rebased onto it, knowledge written
# before the cut is, and a reader the graph does not know reads main as of the base its tree measured
# (program BR, stage BR-3; ADR-233 scenarios 1, 5 and 6).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## The history it builds — in a repository of its own
#
#   main         A ── B          B is committed after the first pass
#   smoke/cut    cut from A, one commit; rebased onto B before the third pass
#
# Pass 1 observes main at A. An entry is written on main over a clean tree at A ("older"); B is
# committed and an entry is written over a clean tree at B ("newer"); pass 2 observes B and puts each
# entry at the observation that holds its commit (BR-3.1). The writer states its tree the way the
# `knowledge-tree` hook does after an agent's write (`POST …/knowledge-tree`, R-KR-55); without that
# reading an entry gets its point only ten minutes after the write (`anchor_points.NO_READING_GRACE`).
# Commits are dated 2020 (`smoke_dated_git`); the project is not analysed.
#
# ## Markers
#
#   commit-reads[older-seen]     a reader on smoke/cut is given the entry written on main over A, the
#                                commit the branch was cut from
#   commit-reads[newer-unseen]   a reader on smoke/cut is NOT given the entry written over B, while a
#                                reader on main is (the control: an entry nobody is given proves nothing)
#   commit-reads[base-holds]     a reader on a branch the graph has never seen, stating base A, is given
#                                the older entry and not the newer; stating base B, it is given the newer
#   commit-reads[rebased-sees]   after smoke/cut is rebased onto B and a pass observes it, its reader is
#                                given the newer entry — judged only when it was not given it before
#
# ## TO SEE IT RED
#
#   SMOKE_COMMIT_READS_OVER=older   the newer entry's tree is reported at A, so a product that is right
#                                   puts it beside the older one: newer-unseen and base-holds FAIL, and
#                                   rebased-sees says it cannot be judged. The product is untouched.
#
# Offline, each marker is reddened by its own product mutation in
# tests/unit/test_release_gate/test_the_commit_reads_leg_sees_knowledge_its_commit_does_not_hold.py.
#
# ## Switches
#
#   SMOKE_COMMIT_READS_LEG=0          the leg is a declared skip
#   SMOKE_COMMIT_READS_HOST_PATH      an EMPTY directory under the install's /projects on the host,
#   SMOKE_COMMIT_READS_REPO_PATH      and the same directory as the stand sees it — both set by
#                                     `prepare_commit_reads_fixture` in scripts/run-tests.sh
#   SMOKE_COMMIT_READS_BUDGET         seconds for each branch pass (default 300)
#
# ## What it does NOT do
#
# It reads the listing only; every other reader takes the same `ReadScope`, which
# tests/unit/test_graph_service/test_every_branch_scoped_read_carries_the_cutoff.py holds. The base is
# stated by the leg, so the hook measuring it (`council-hooks/src/reader_base.rs`) and the MCP tools
# carrying it from the branch memo are held by their own tests. A base the journal does not name
# (answered by a later pass, `reader_bases.reader_base`) and a fork older than the clone's depth
# ("cutoff unknown") are held on a real Neo4j by
# tests/integration/test_a_branch_reads_its_ancestors_as_of_its_fork_neo4j.py.

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"
# shellcheck source=scripts/internal/smoke-branch-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-branch-lib.sh"

COMMIT_READS_CUT="smoke/cut"
# Never pushed, never in the repository: the graph has no line by this name.
COMMIT_READS_UNPUSHED="smoke/unpushed"

_cr_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

_cr_commit() {
  printf 'def %s():\n    return %s\n' "${2%.py}" "\"$2\"" > "$1/$2"
  smoke_dated_git "$1" add "$2"
  smoke_dated_git "$1" commit -q -m "$2"
}

# `_cr_step <host> <what>` — one change to the history, run inside a subshell that sets -e:
# `build` (main at A, smoke/cut cut from it), `advance` (B on main), `rebase` (smoke/cut onto main).
_cr_step() {
  case "$2" in
    build)
      git -c init.defaultBranch=main init -q "$1"
      _cr_commit "$1" cr_base.py
      smoke_dated_git "$1" checkout -q -b "$COMMIT_READS_CUT" main
      _cr_commit "$1" cr_cut.py
      smoke_dated_git "$1" checkout -q main ;;
    advance)
      _cr_commit "$1" cr_late.py ;;
    rebase)
      smoke_dated_git "$1" rebase -q main "$COMMIT_READS_CUT"
      smoke_dated_git "$1" checkout -q main ;;
  esac
}

# `_cr_history <host> <what>` — `_cr_step` run plainly, never as a condition: bash suspends `set -e`
# inside one, and a history changed halfway would then read as changed. "" when it went through.
_cr_history() {
  local out verdict had_errexit=0
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( ( set -e; _cr_step "$1" "$2" ) 2>&1 )
  verdict=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  [ "$verdict" = "0" ] || printf 'the %s step failed (exit %s): %s' "$2" "$verdict" "${out:0:200}"
}

# `_cr_write <project> <repo> <title> <tree head>` — an entry on main, then the tree it was written
# from, as the knowledge-tree hook reports it: read, clean, standing on <tree head>. Prints the fqn, or
# "" when either call was refused.
_cr_write() {
  local body out fqn code
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[1], "tags": ["smoke"],
                  "content": "Written by the commit-reads smoke leg on main.",
                  "anchors": [{"repo_id": sys.argv[2], "branch": "main"}]}))' "$3" "$2")
  out=$(smoke_send POST "$BASE/api/v1/projects/$1/knowledge?branch=main&repo_id=$2" "$body")
  fqn=$(printf '%s' "${out%$'\n'*}" | smoke_json "d.get('fqn') or ''")
  [ -n "$fqn" ] || return 0
  body=$(python3 -c '
import json, sys
print(json.dumps({"fqns": [sys.argv[1]], "tree": {"state": "read", "head": sys.argv[2], "dirty": []}}))' "$fqn" "$4")
  out=$(smoke_send POST "$BASE/api/v1/projects/$1/knowledge-tree" "$body")
  code="${out##*$'\n'}"
  [ "$code" = "200" ] && printf '%s' "$fqn"
  return 0
}

# `_cr_seen <project> <repo> <branch> <base> <word>` — how many entries titled with <word> a reader on
# <branch> standing on <base> is given; then, after a tab, why the listing read a line whole, if it did.
_cr_seen() {
  smoke_curl -s "$BASE/api/v1/projects/$1/knowledge?branch=$3&repo_id=$2&base=$4&name_match=$5&limit=5" \
    2>/dev/null | smoke_json "'%s\t%s' % (d.get('total'), d.get('cutoff_unknown') or '')"
}

# `_cr_why <seen answer>` — the listing's own reason, worded for a failure sentence.
_cr_why() {
  local why="${1#*$'\t'}"
  [ "$why" = "$1" ] || [ -z "$why" ] || printf ' (the listing says the line was read whole: %s)' "${why:0:160}"
}

# Never returns non-zero, like every leg here: under `set -euo pipefail` a leg that did would end
# the whole gate.
commit_reads_leg() {
  local host="${SMOKE_COMMIT_READS_HOST_PATH:-}" path="${SMOKE_COMMIT_READS_REPO_PATH:-}"
  local budget="${SMOKE_COMMIT_READS_BUDGET:-300}" over_newer="${SMOKE_COMMIT_READS_OVER:-newer}"
  local older_m="commit-reads[older-seen]" newer_m="commit-reads[newer-unseen]"
  local base_m="commit-reads[base-holds]" rebased_m="commit-reads[rebased-sees]"
  local failed tag name body project repo sha_a sha_b word_old word_new fqn_old fqn_new
  local cut_old cut_new main_new at_a_old at_a_new at_b_new cut_new_after verdict
  if [ "${SMOKE_COMMIT_READS_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  commit-reads leg (SMOKE_COMMIT_READS_LEG=0) — that a branch reads its default branch as of its own commit is NOT verified on this run"
    return 0
  fi
  echo "--- 16zzl. Branches: a branch reads its default branch as of the commit it stands on ---"
  if [ -z "$host" ] || [ -z "$path" ]; then
    c yellow "  SKIP  $older_m, $newer_m, $base_m, $rebased_m — SMOKE_COMMIT_READS_HOST_PATH is unset"
    c yellow "        no host-side /projects to build the leg's repository in; reads by commit were NOT checked"
    return 0
  fi
  if [ ! -d "$host" ] || [ -n "$(ls -A "$host" 2>/dev/null)" ]; then
    # Refused rather than cleared: a path from the environment that holds something may be anybody's.
    _cr_fail "$older_m" "$host is not an empty directory, and the leg builds its history only in one it was handed empty"
    return 0
  fi
  if [ "$over_newer" != "newer" ]; then
    c yellow "        the newer entry's tree is reported at A (SMOKE_COMMIT_READS_OVER=$over_newer) — $newer_m and $base_m must FAIL"
  fi

  failed=$(_cr_history "$host" build)
  if [ -n "$failed" ]; then
    _cr_fail "$older_m" "the leg's repository could not be built: $failed"
    return 0
  fi
  tag=$(date +%s)
  name="smoke-commit-reads-$tag"
  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$path\",\"language\":\"python\"}" 2>/dev/null || echo "")
  project=$(printf '%s' "$body" | smoke_json "d.get('id') or ''")
  if [ -z "$project" ]; then
    _cr_fail "$older_m" "the leg's project could not be created: ${body:0:200}"
    return 0
  fi
  smoke_own_project "$project" "$name"

  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_COMMIT_READS_POLL:-1}")
  if [ -n "$verdict" ]; then
    _cr_fail "$older_m" "the first branch pass: $verdict"
    return 0
  fi
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" 2>/dev/null \
    | smoke_json "next((b.get('repo_id') for b in d.get('branches', []) if b.get('name') == '$COMMIT_READS_CUT'), '')")
  if [ -z "$repo" ]; then
    _cr_fail "$older_m" "after a branch pass the project lists no $COMMIT_READS_CUT"
    return 0
  fi

  sha_a=$(git -C "$host" rev-parse main 2>/dev/null || true)
  word_old="crold$tag"
  word_new="crnew$tag"
  fqn_old=$(_cr_write "$project" "$repo" "smoke $word_old" "$sha_a")
  failed=$(_cr_history "$host" advance)
  if [ -n "$failed" ]; then
    _cr_fail "$older_m" "main could not be moved on: $failed"
    return 0
  fi
  sha_b=$(git -C "$host" rev-parse main 2>/dev/null || true)
  if [ "$over_newer" = "newer" ]; then
    fqn_new=$(_cr_write "$project" "$repo" "smoke $word_new" "$sha_b")
  else
    fqn_new=$(_cr_write "$project" "$repo" "smoke $word_new" "$sha_a")
  fi
  if [ -z "$fqn_old" ] || [ -z "$fqn_new" ]; then
    _cr_fail "$older_m" "an entry and its tree could not be written on main (older: '${fqn_old}', newer: '${fqn_new}')"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_COMMIT_READS_POLL:-1}")
  if [ -n "$verdict" ]; then
    _cr_fail "$older_m" "the pass that observes B: $verdict"
    return 0
  fi

  cut_old=$(_cr_seen "$project" "$repo" "$COMMIT_READS_CUT" "" "$word_old")
  cut_new=$(_cr_seen "$project" "$repo" "$COMMIT_READS_CUT" "" "$word_new")
  main_new=$(_cr_seen "$project" "$repo" main "" "$word_new")
  if [ "${cut_old%%$'\t'*}" = "1" ]; then
    c green "  PASS  $older_m: a reader on $COMMIT_READS_CUT is given the entry written on main at the commit it was cut from"
    PASS=$((PASS + 1))
  else
    _cr_fail "$older_m" "a reader on $COMMIT_READS_CUT was given '${cut_old%%$'\t'*}' entries written on main at the commit it was cut from, not 1$(_cr_why "$cut_old")"
  fi
  if [ "${main_new%%$'\t'*}" != "1" ]; then
    _cr_fail "$newer_m" "not judged: a reader on main itself was given '${main_new%%$'\t'*}' entries written there at B, not 1"
  elif [ "${cut_new%%$'\t'*}" = "0" ]; then
    c green "  PASS  $newer_m: a reader on $COMMIT_READS_CUT is not given the entry written on main after its cut; a reader on main is"
    PASS=$((PASS + 1))
  else
    _cr_fail "$newer_m" "a reader on $COMMIT_READS_CUT was given '${cut_new%%$'\t'*}' entries written on main after its cut, not 0$(_cr_why "$cut_new")"
  fi

  at_a_old=$(_cr_seen "$project" "$repo" "$COMMIT_READS_UNPUSHED" "$sha_a" "$word_old")
  at_a_new=$(_cr_seen "$project" "$repo" "$COMMIT_READS_UNPUSHED" "$sha_a" "$word_new")
  at_b_new=$(_cr_seen "$project" "$repo" "$COMMIT_READS_UNPUSHED" "$sha_b" "$word_new")
  if [ "${at_a_old%%$'\t'*}" = "1" ] && [ "${at_a_new%%$'\t'*}" = "0" ] && [ "${at_b_new%%$'\t'*}" = "1" ]; then
    c green "  PASS  $base_m: a reader on a branch the graph has never seen is given main as of the base it states"
    PASS=$((PASS + 1))
  elif [ "${at_b_new%%$'\t'*}" != "1" ]; then
    _cr_fail "$base_m" "a reader on $COMMIT_READS_UNPUSHED standing on B was given '${at_b_new%%$'\t'*}' entries written at B, not 1$(_cr_why "$at_b_new")"
  else
    _cr_fail "$base_m" "a reader on $COMMIT_READS_UNPUSHED standing on A was given '${at_a_old%%$'\t'*}' entries written at A (1 is right) and '${at_a_new%%$'\t'*}' written at B (0 is right)$(_cr_why "$at_a_new")"
  fi

  if [ "${cut_new%%$'\t'*}" != "0" ]; then
    _cr_fail "$rebased_m" "not judged: $COMMIT_READS_CUT was given the newer entry before the rebase too"
    return 0
  fi
  failed=$(_cr_history "$host" rebase)
  if [ -n "$failed" ]; then
    _cr_fail "$rebased_m" "$COMMIT_READS_CUT could not be rebased onto main: $failed"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_COMMIT_READS_POLL:-1}")
  if [ -n "$verdict" ]; then
    _cr_fail "$rebased_m" "the pass after the rebase: $verdict"
    return 0
  fi
  cut_new_after=$(_cr_seen "$project" "$repo" "$COMMIT_READS_CUT" "" "$word_new")
  if [ "${cut_new_after%%$'\t'*}" = "1" ]; then
    c green "  PASS  $rebased_m: once $COMMIT_READS_CUT is rebased onto B, its reader is given the entry written at B"
    PASS=$((PASS + 1))
  else
    _cr_fail "$rebased_m" "after the rebase onto B a reader on $COMMIT_READS_CUT was given '${cut_new_after%%$'\t'*}' entries written at B, not 1$(_cr_why "$cut_new_after")"
  fi
  return 0
}
