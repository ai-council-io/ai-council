#!/usr/bin/env bash
# Section 16zl — knowledge written on a branch that was fast-forwarded into the default is read from
# the default; where the merge cannot be proven, the reader is told why.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## Why it exists
#
# ADR-061 amendment 2026-10-28 (`knowledge/note/c9ac2fd33c67429b9fd01bd0670b787d`): two branches
# merged into `stable` by `git merge --ff-only` and a push never got MERGED_INTO, because a
# fast-forward leaves the branch's tip on the default's first-parent chain, which rule D12 reads as
# "the default grew out of it". 240 entries were hidden from the line that holds their work. The
# sweep now records the commit a branch was seen carrying ahead of the default (`own_work_sha`) and
# calls a fast-forward a merge on that evidence alone; a branch never seen ahead is
# `merge_unproven`, and a reader its knowledge is hidden from is told so.
#
# ## The history it builds — in a repository of its own
#
# Never in the lines fixture (16h, 16y, the review-range leg): moving that fixture's `main` would
# change the history every leg after it reads.
#
#   main             one commit
#   smoke/ff-ahead   a commit on top of main, pushed, and SEEN by a branch pass while main lacks it
#   smoke/ff-late    a commit on top of smoke/ff-ahead, made together with the fast-forward of main
#                    onto it: no pass ever sees it ahead of main
#   main             fast-forwarded to smoke/ff-late — both lines' tips are on its first-parent chain
#
# Commits are dated 2020, like the lines fixture's pushed line: a line committed inside the activity
# window is "worked on" and gets an overlay build, which on a project nobody analysed is work the
# leg has no use for. The merge rule reads no dates.
#
# ## Markers
#
#   fast-forward[knowledge-reaches-the-default]  an entry written on smoke/ff-ahead is NOT read from
#                                                main before the fast-forward (the CONTROL: a read
#                                                that finds it already proves nothing about a
#                                                merge) and IS read from main one pass after it
#   fast-forward[unproven-is-named]              an entry written on smoke/ff-late stays hidden from
#                                                main, and the listing names smoke/ff-late among the
#                                                branches whose merge cannot be proven
#
# ## TO SEE IT RED
#
#   SMOKE_FAST_FORWARD_SEEN_AHEAD=0   smoke/ff-ahead is pushed TOGETHER with the fast-forward of main
#                                     onto it, so no pass ever sees it ahead: there is no witness, the
#                                     merge must not be recorded, and
#                                     fast-forward[knowledge-reaches-the-default] FAILS naming that the
#                                     entry stayed hidden. The product is untouched — only the evidence
#                                     it is entitled to is withheld (the research/associative-memory
#                                     shape of 2026-10-28).
#
# Offline, each marker is reddened by its own product mutation in
# tests/unit/test_release_gate/test_the_fast_forward_leg_sees_a_merge_the_product_does_not.py.
#
# ## Switches
#
#   SMOKE_FAST_FORWARD_LEG=0          the leg is a declared skip
#   SMOKE_FAST_FORWARD_HOST_PATH      an EMPTY directory under the install's /projects on the host,
#   SMOKE_FAST_FORWARD_REPO_PATH      and the same directory as the stand sees it — both set by
#                                     `prepare_fast_forward_fixture` in scripts/run-tests.sh
#   SMOKE_FAST_FORWARD_BUDGET         seconds for all three branch passes (default 600)
#
# The project is NOT analysed. Its first branch pass reads a repository nobody prepared a root for,
# and the pass prepares it itself (`/clones/<project>/<repo>`, a symlink for a local repository —
# defect 973083ff). A first pass answering "could not read the repository — no directory at …" is
# that defect back, and the leg names it under "the first branch pass".
#
# ## What it does NOT do
#
# It writes its entries through REST with explicit anchors, so the second witness — the HEAD a
# writer's tree was ahead on (`written_ahead_of_default`, the knowledge-tree hook) — is not exercised
# here; the hook half is held by tests/unit/test_hooks/test_a_knowledge_tree_says_whether_head_was_ahead_of_the_default.py
# and the store half on Neo4j. A merge request merged by fast-forward on a forge is the same rule
# reached through a forge mirror; this leg uses a local repository.

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"

FAST_FORWARD_AHEAD="smoke/ff-ahead"
FAST_FORWARD_LATE="smoke/ff-late"

_ff_json() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    raise SystemExit
print(eval(sys.argv[1]))' "$1" 2>/dev/null || true
}

_ff_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# `_ff_git <host> <args…>` — git in the leg's repository, with an identity and a date of its own:
# the gate must not depend on, or write into, the git config of whoever runs it.
_ff_git() {
  local host="$1"
  shift
  GIT_AUTHOR_DATE="2020-01-02T00:00:00Z" GIT_COMMITTER_DATE="2020-01-02T00:00:00Z" \
    git -C "$host" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" "$@"
}

# `_ff_commit <host> <file>` — one commit adding <file> on the branch checked out.
_ff_commit() {
  printf 'def %s():\n    return %s\n' "${2%.py}" "\"$2\"" > "$1/$2"
  _ff_git "$1" add "$2"
  _ff_git "$1" commit -q -m "$2"
}

# `_ff_pass <project> <deadline>` — one branch pass, followed until it ends or the deadline passes.
# Prints "" when it ended and did not fail, otherwise the sentence that says what it was.
_ff_pass() {
  local project="$1" deadline="$2" answer run_id="" named
  while :; do
    if [ -n "$run_id" ]; then
      answer=$(smoke_curl -s -X POST -H "Content-Type: application/json" -d "{\"follow_run_id\":\"$run_id\"}" \
        "$BASE/api/v1/projects/$project/branches/sync" 2>/dev/null || echo "")
    else
      answer=$(smoke_curl -s -X POST "$BASE/api/v1/projects/$project/branches/sync" 2>/dev/null || echo "")
    fi
    named=$(printf '%s' "$answer" | _ff_json "d.get('run_id') or ''")
    [ -z "$named" ] || run_id="$named"
    [ "$(printf '%s' "$answer" | _ff_json "'yes' if d.get('still_running') else 'no'")" = "yes" ] || break
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "${SMOKE_FAST_FORWARD_POLL:-1}"
  done
  printf '%s' "$answer" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    print("the branch button answered something that is not a pass"); raise SystemExit
if not isinstance(d, dict) or "still_running" not in d:
    print("the branch button answered something that is not a pass: " + json.dumps(d)[:200])
elif d.get("still_running"):
    print("the pass (run %s) did not end inside the budget" % (d.get("run_id") or "?"))
elif d.get("failed") or d.get("errors") or d.get("refused"):
    print("the pass (run %s) did not end well: %s" % (d.get("run_id") or "?",
          d.get("failure") or d.get("errors") or d.get("refused")))' 2>/dev/null \
    || echo "the branch button's answer could not be read"
}

# `_ff_write <project> <repo> <branch> <title>` — an entry anchored to <branch>; prints its fqn.
_ff_write() {
  local body
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[4], "content": "Written by the fast-forward smoke leg on " + sys.argv[3] + ".",
                  "tags": ["smoke"], "anchors": [{"repo_id": sys.argv[2], "branch": sys.argv[3]}]}))' "$@")
  smoke_curl -s -X POST -H "Content-Type: application/json" -d "$body" \
    "$BASE/api/v1/projects/$1/knowledge" 2>/dev/null | _ff_json "d.get('fqn') or ''"
}

# `_ff_read_from_main <project> <repo> <word>` — what a reader on main is given for <word>:
# "<total> <comma-separated unproven branches>".
_ff_read_from_main() {
  smoke_curl -s "$BASE/api/v1/projects/$1/knowledge?branch=main&repo_id=$2&name_match=$3&limit=5" 2>/dev/null \
    | _ff_json "str(d.get('total')) + ' ' + ','.join((d.get('out_of_scope') or {}).get('unproven') or [])"
}

# Each step below is run plainly in a subshell that sets -e, and its status read: a history built
# halfway must not read as built (the project's rule on multi-step steps).

# `_ff_build <host>` — main with one commit.
_ff_build() {
  git -c init.defaultBranch=main init -q "$1"
  _ff_commit "$1" ff_base.py
}

# `_ff_cut <host> <line> <from> <file> [fast-forward]` — <line> cut from <from> with one commit adding
# <file>; with `fast-forward`, main is moved onto it in the same step, before any pass can see it ahead.
_ff_cut() {
  _ff_git "$1" checkout -q -b "$2" "$3"
  _ff_commit "$1" "$4"
  _ff_git "$1" checkout -q main
  if [ "${5:-}" = "fast-forward" ]; then _ff_git "$1" merge -q --ff-only "$2"; fi
}

# `_ff_step <marker> <what> <cmd…>` — runs one git step as above. Called as a plain command, never
# inside `$(…)` (the FAIL it records would be counted in a subshell and lost) and never as a
# condition (bash would suspend the step's `set -e`). Sets _FF_FAILED; always returns 0.
_FF_FAILED=""
_ff_step() {
  local marker="$1" what="$2" out rc had_errexit=0
  shift 2
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( ( set -e; "$@" ) 2>&1 )
  rc=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  _FF_FAILED=""
  if [ "$rc" != "0" ]; then
    _ff_fail "$marker" "$what (exit $rc): ${out:0:200}"
    _FF_FAILED=yes
  fi
  return 0
}

# Never returns non-zero, like every leg here: under `set -euo pipefail` a leg that did would end
# the whole gate.
fast_forward_leg() {
  local host="${SMOKE_FAST_FORWARD_HOST_PATH:-}" path="${SMOKE_FAST_FORWARD_REPO_PATH:-}"
  local budget="${SMOKE_FAST_FORWARD_BUDGET:-600}" deadline name body project repo verdict tag
  local ahead_word late_word before after late named marker="fast-forward[knowledge-reaches-the-default]"
  local together=
  if [ "${SMOKE_FAST_FORWARD_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  fast-forward leg (SMOKE_FAST_FORWARD_LEG=0) — that knowledge of a branch fast-forwarded into the default is read from it is NOT verified on this run"
    return 0
  fi
  echo "--- 16zl. Branches: knowledge of a branch fast-forwarded into the default is read from the default ---"
  if [ -z "$host" ] || [ -z "$path" ]; then
    c yellow "  SKIP  fast-forward[knowledge-reaches-the-default], fast-forward[unproven-is-named] — SMOKE_FAST_FORWARD_HOST_PATH is unset"
    c yellow "        no host-side /projects to build the leg's repository in; a fast-forward merge was NOT checked"
    return 0
  fi
  if [ ! -d "$host" ] || [ -n "$(ls -A "$host" 2>/dev/null)" ]; then
    # Refused rather than cleared: a path from the environment that holds something may be anybody's.
    _ff_fail "$marker" \
      "$host is not an empty directory, and the leg builds its history only in one it was handed empty"
    return 0
  fi
  _ff_step "$marker" "the leg's repository could not be built" _ff_build "$host"
  [ -z "$_FF_FAILED" ] || return 0

  tag=$(date +%s)
  name="smoke-fast-forward-$tag"
  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$path\",\"language\":\"python\"}" 2>/dev/null || echo "")
  project=$(printf '%s' "$body" | _ff_json "d.get('id') or ''")
  if [ -z "$project" ]; then
    _ff_fail "$marker" "the leg's project could not be created: ${body:0:200}"
    return 0
  fi
  smoke_own_project "$project" "$name"
  deadline=$(( $(date +%s) + budget ))

  # Pass 1 reads main alone, on a project nobody analysed: it prepares the project root itself.
  # The line is cut after it, so the pass that sees it ahead is pass 2 —
  # and only pass 2: the knob below withholds exactly that sighting.
  verdict=$(_ff_pass "$project" "$deadline")
  if [ -n "$verdict" ]; then
    _ff_fail "$marker" "the first branch pass: $verdict"
    return 0
  fi
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" 2>/dev/null \
    | _ff_json "next((b.get('repo_id') for b in d.get('branches', []) if b.get('name') == 'main'), '')")
  if [ -z "$repo" ]; then
    _ff_fail "$marker" "after a branch pass the project lists no main to read from"
    return 0
  fi
  if [ "${SMOKE_FAST_FORWARD_SEEN_AHEAD:-1}" = "0" ]; then
    together="fast-forward"
    c yellow "        $FAST_FORWARD_AHEAD is pushed together with the fast-forward (SMOKE_FAST_FORWARD_SEEN_AHEAD=0) — $marker must FAIL"
  fi
  # $together is empty or one word, unquoted on purpose: absent, it must not become an empty argument.
  # shellcheck disable=SC2086
  _ff_step "$marker" "$FAST_FORWARD_AHEAD could not be cut" _ff_cut "$host" "$FAST_FORWARD_AHEAD" main ff_ahead.py $together
  [ -z "$_FF_FAILED" ] || return 0
  verdict=$(_ff_pass "$project" "$deadline")
  if [ -n "$verdict" ]; then
    _ff_fail "$marker" "the pass after $FAST_FORWARD_AHEAD was pushed: $verdict"
    return 0
  fi

  ahead_word="ffahead$tag"
  late_word="fflate$tag"
  if [ -z "$(_ff_write "$project" "$repo" "$FAST_FORWARD_AHEAD" "smoke $ahead_word")" ]; then
    _ff_fail "$marker" "an entry could not be written on $FAST_FORWARD_AHEAD"
    return 0
  fi
  before=$(_ff_read_from_main "$project" "$repo" "$ahead_word")

  # smoke/ff-late and the fast-forward of main onto it, in one step: no pass ever sees it ahead.
  _ff_step "$marker" "main could not be fast-forwarded" _ff_cut "$host" "$FAST_FORWARD_LATE" "$FAST_FORWARD_AHEAD" ff_late.py fast-forward
  [ -z "$_FF_FAILED" ] || return 0
  verdict=$(_ff_pass "$project" "$deadline")
  if [ -n "$verdict" ]; then
    _ff_fail "$marker" "the pass after the fast-forward: $verdict"
    return 0
  fi
  after=$(_ff_read_from_main "$project" "$repo" "$ahead_word")

  if [ -z "$before" ] || [ -z "$after" ]; then
    _ff_fail "$marker" "the knowledge listing for a reader on main could not be read (before: '${before}', after: '${after}')"
  elif [ "${before%% *}" != "0" ]; then
    _ff_fail "$marker" \
      "a reader on main was given the entry on $FAST_FORWARD_AHEAD BEFORE the fast-forward (total ${before%% *}) — a read after it then proves nothing about the merge"
  elif [ "${after%% *}" = "1" ]; then
    c green "  PASS  fast-forward[knowledge-reaches-the-default]: hidden from main before the fast-forward, read from main one pass after it"
    PASS=$((PASS + 1))
  else
    _ff_fail "$marker" \
      "one pass after main was fast-forwarded onto $FAST_FORWARD_AHEAD a reader on main is given ${after%% *} of its 1 entry — the merge was not recorded"
  fi

  if [ -z "$(_ff_write "$project" "$repo" "$FAST_FORWARD_LATE" "smoke $late_word")" ]; then
    _ff_fail "fast-forward[unproven-is-named]" "an entry could not be written on $FAST_FORWARD_LATE"
    return 0
  fi
  late=$(_ff_read_from_main "$project" "$repo" "$late_word")
  named=no
  case ",${late#* }," in
    *",$FAST_FORWARD_LATE,"*) named=yes ;;
  esac
  if [ "${late%% *}" = "0" ] && [ "$named" = "yes" ]; then
    c green "  PASS  fast-forward[unproven-is-named]: a branch never seen ahead keeps its knowledge, and the reader on main is told the merge cannot be proven"
    PASS=$((PASS + 1))
  else
    _ff_fail "fast-forward[unproven-is-named]" \
      "for the entry on $FAST_FORWARD_LATE a reader on main got '${late:-nothing}' (total, then the branches called unproven), not 0 naming $FAST_FORWARD_LATE"
  fi
  return 0
}
