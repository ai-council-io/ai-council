#!/usr/bin/env bash
# Gate section 16h, its SUBJECT: a project that has lines of work, built by the gate for itself.
#
# Sourced by e2e-smoke.sh and never run alone: it reads BASE, smoke_curl, c and the
# PASS/FAIL/ERRORS counters the gate owns, and it hands 16h two variables back —
# RV_PROJECT (the project whose lines 16h asks about) and RV_BODY (that project's listing).
#
# ## Why this exists
#
# The smoke analyses the bundled fixture, which is not a git tree ON PURPOSE (its README: the
# no-git shape of a `local` project is a supported one, and the gate covers it). So the smoke's
# own project has no branches, and every assertion 16h makes about a LINE sat behind "this project
# has no branches" — a declared skip whose condition is never false on the gate's own stand.
# Counted 2026-09-23 over the 16 gate logs on the development machine: that skip in 16 of 16 runs;
# not one of the eleven line markers (`review-state[known-line|ghost-line]`, `review-branch[…]`)
# had ever run in the gate. Each had been seen red only offline, against a stub that handed the
# smoke's project a listing — the gate's real input was never the one tested.
#
# ## What the gate builds
#
# `scripts/run-tests.sh e2e` prepares a copy of the fixture as a git repository with three lines,
# and this leg analyses it as a project of its own:
#
#   main                 the base: the analysis checks it out, so `is_base` marks it
#   smoke/active-line    a commit made NOW, and the leg READS on it as its developer does — through
#                        the hook's road (`context-for-path?branch=`) — so the pass after that read
#                        builds its overlay. The one line a review can start a RUN on: the arm of
#                        `review-branch` no gate run had ever reached
#   smoke/dormant-line   a commit dated 2020 that nobody reads on — no pass builds it until somebody
#                        asks: the first review of a new line, and the order it places
#
# Why the read (KR-20). The lines were committed and only then seen by the branch sweep, so each is
# «born» at its one commit: a line still at the tip it was first recorded at is nobody's work, and no
# pass builds it (KR-19). What makes a line work is a person on it — the read path stamps the reader
# (`reader_seen_at`) and orders the overlay. A gate that waited for the active line to be built without
# reading on it would be waiting for a product that builds overlays nobody asked for; the product does
# not, and must not be changed so that the gate passes.
#
# Measured on the stand 2026-09-23: analysis started 19:43:21; the pass after it (trigger
# `analysis`) ran 19:43:42–19:43:43 — ordered 1, rebuilt 1, dormant 1, errors 0; the listing named
# all three lines, the active one with its overlay, by 19:43:53.
#
# ## What it does NOT do
#
# * It does not judge a REVIEW. The run 16h starts on the active line runs under the project's
#   reviewer (ADR-165: no request names one, and nobody chose one here, so the default) — a real
#   review; the section only holds that the run did not die on the address it was started with.
#   Whether a real reviewer finds a real violation is leg 16y's promise, and 16y waits for this
#   run to end before its own starts on the same line.
# * On a stand with NO host worker that run waits for a pickup nobody makes, until its own budget,
#   after 16h has moved on and section 17 has deleted the project. Section 15d says when the worker
#   is absent; this leg does not repeat it.
# * One repository, three lines. A project with several repositories — where a line's name is not
#   unique — is not exercised here.
# * The lines come from the pass that follows the analysis, and the active line's overlay from the
#   pass after the leg's read on it, so passes that are slow but correct can miss the budget and read
#   as `review-lines[lines-recorded]` red. Measured at ~20 s on the stand; the budget is 300 s
#   (SMOKE_REVIEW_LINES_BUDGET).
# * It cannot see the read's two writes: the listing names an overlay, never who asked for it. The
#   stamp and the order are written by a task graph-service starts before it answers the read
#   (`_order_overlay_for_reader`), and the pass the leg presses afterwards plans later still.
#
# ## What is asserted here
#
#   review-lines[analysed]        the project's analysis reached COMPLETED inside the budget. Not
#                                 reaching a terminal state is a FAILURE, never "still going"
#   review-lines[lines-recorded]  its listing names the base line, a line whose overlay is built,
#                                 and a non-base line with none — the three inputs 16h needs — after
#                                 the pass that recorded the lines ended, the leg read on the active
#                                 line, and one more pass ran (KR-20)
#
# Everything else is asserted by 16h itself, on the project handed back — and, last in 16h, by
# `review_lines_branch_pass` at the end of this file: a line pushed AFTER the analysis, and the
# branch pass that must bring it (ADR-168, markers `branch-pass[…]`).
#
# ## The skip, and why it is not the biased kind
#
# Unset SMOKE_REVIEW_LINES_REPO_PATH means `run-tests.sh` had no host-side /projects to write —
# a gate pointed at a remote install. That is a property of the environment, never of the review
# road, so it cannot switch the section off where the road breaks. `SMOKE_REVIEW_LINES_LEG=0`
# switches the leg off by hand (the offline fixture does, outside the scenarios written for it).
# Either way 16h declares a WARN that names which of the two it was.
#
# ## TO SEE IT RED
#
#   SMOKE_REVIEW_LINES_BUDGET=0      review-lines[analysed]: "the lines project's analysis is
#                                    RUNNING, not COMPLETED inside 0 s" — seen on the development
#                                    stand 2026-09-23 20:48 (208 passed, exactly this 1 failed); the
#                                    green run beside it, 20:35, was 221 passed with all 13 lines of
#                                    16h PASS
#   a fixture whose active line is dated outside the window as well
#                                    review-lines[lines-recorded]: no line has an overlay, so no
#                                    line can start a run — seen OFFLINE only, against the stub
#
# Offline, every marker here is reddened by TestTheLinesTheGateBuildsForItself in
# tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py.
#
# ## Cleanup
#
# The project is owned by the shell that runs this leg (smoke-projects.sh): section 17 removes it
# with the smoke's other projects, last and best-effort, so a failure there never masks one here,
# and a shell that ends before section 17 — a hand driver running 16h and 16zg, a gate stopped
# early — removes it on its way out. Until 2026-10-25 only section 17 did, and 11 of these projects
# from hand drivers were on the stand, each analysed again every night.

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"
# The active line and the file its commit adds — one definition with the fixture that makes them.
# shellcheck source=scripts/internal/review-planted-violation.sh
source "${BASH_SOURCE[0]%/*}/review-planted-violation.sh"

REVIEW_LINES_PROJECT_ID=""
REVIEW_LINES_PROJECT_NAME=""

# `_rl_json <python expression over d>` — reads JSON on stdin, prints the expression or "".
_rl_json() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    raise SystemExit
print(eval(sys.argv[1]))' "$1" 2>/dev/null || true
}

# `_rl_has_lines` — reads a listing on stdin; prints "yes" when it names the three inputs 16h asks
# about (a base line, a non-base line whose overlay is built, a non-base live line with none), and
# otherwise one line saying what it holds, for the failure record.
_rl_has_lines() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    print("an answer that is not a listing"); raise SystemExit
rows = d.get("branches") if isinstance(d, dict) else d
rows = [r for r in rows or [] if r.get("repo_id") and r.get("name")]
def built(r):
    return bool((r.get("overlay") or {}).get("computed_from"))
base = [r for r in rows if r.get("is_base")]
with_overlay = [r for r in rows if not r.get("is_base") and built(r)]
bare = [r for r in rows if not r.get("is_base") and not built(r)
        and (r.get("status") or "active") == "active"]
if base and with_overlay and bare:
    print("yes")
else:
    print("%d line(s): %s" % (len(rows), ", ".join(
        "%s%s%s" % (r["name"], " (base)" if r.get("is_base") else "",
                    " (overlay)" if built(r) else "") for r in rows) or "none"))' 2>/dev/null \
    || echo "an unreadable listing"
}

# `_rl_read_on_active_line` — the leg reads on the active line as its developer does (KR-20), and prints ""
# once one more pass has ended after the read, otherwise why not. The passes run under the branch pass's own
# budget (SMOKE_BRANCH_PASS_BUDGET), as every other press of the button in the gate does. In order:
#   * the pass after the analysis, followed to its END — start-or-join joins it while it runs, and a pass
#     that planned its overlays before the read cannot build what the read orders;
#   * a read on the line through the hook's own road (`context-for-path` with `branch=`): the reader is
#     stamped and the overlay ordered by graph-service (`_order_overlay_for_reader`). A line the graph does
#     not hold yet is stamped by nothing, so the line must be in the listing first;
#   * one more pass, which plans after the read and builds what it ordered.
_rl_read_on_active_line() {
  local budget="${SMOKE_BRANCH_PASS_BUDGET:-300}" deadline answer said repo code path line
  deadline=$(( $(date +%s) + budget ))
  answer=$(_bp_press "$REVIEW_LINES_PROJECT_ID" "$deadline")
  said=$(_bp_ended_well "$answer" "$budget")
  if [ -n "$said" ]; then
    printf 'the pass after the analysis did not end well: %s' "$said"
    return 0
  fi
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$REVIEW_LINES_PROJECT_ID/branches" 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    raise SystemExit
rows = d.get("branches") if isinstance(d, dict) else d
print(next((r.get("repo_id") or "" for r in rows or [] if isinstance(r, dict) and r.get("name") == sys.argv[1]), ""))' \
    "$REVIEWER_LINE_BRANCH" 2>/dev/null || true)
  if [ -z "$repo" ]; then
    printf 'the pass after the analysis did not record %s, so nobody could read on it' "$REVIEWER_LINE_BRANCH"
    return 0
  fi
  path=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$REVIEWER_LINE_PATH")
  line=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$REVIEWER_LINE_BRANCH")
  code=$(smoke_curl -s -o /dev/null -w '%{http_code}' \
    "$BASE/api/v1/projects/$REVIEW_LINES_PROJECT_ID/context-for-path?path=$path&repo_id=$repo&branch=$line" \
    2>/dev/null || echo "000")
  if [ "$code" != "200" ]; then
    printf 'the read on %s through the hook'"'"'s road answered HTTP %s' "$REVIEWER_LINE_BRANCH" "$code"
    return 0
  fi
  answer=$(_bp_press "$REVIEW_LINES_PROJECT_ID" "$deadline")
  said=$(_bp_ended_well "$answer" "$budget")
  [ -z "$said" ] || printf 'the pass after the read on %s did not end well: %s' "$REVIEWER_LINE_BRANCH" "$said"
}

_rl_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# `review_lines_leg` — builds the project, waits for its analysis and its lines, and on success
# sets RV_PROJECT and RV_BODY for 16h. Never returns non-zero: under `set -euo pipefail` a leg that
# did would end the whole gate, and every section after it with it.
review_lines_leg() {
  local budget="${SMOKE_REVIEW_LINES_BUDGET:-300}" poll="${SMOKE_REVIEW_LINES_POLL:-3}"
  local name body code job deadline reply status error listing verdict
  name="smoke-review-lines-$(date +%s)"
  body=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/projects" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$SMOKE_REVIEW_LINES_REPO_PATH\",\"language\":\"python\"}" \
    2>/dev/null || echo "")
  code="${body##*$'\n'}"
  body="${body%$'\n'*}"
  REVIEW_LINES_PROJECT_ID=$(printf '%s' "$body" | _rl_json "d.get('id') or ''")
  if [ -z "$REVIEW_LINES_PROJECT_ID" ]; then
    _rl_fail "review-lines[analysed]" \
      "the project for the lines fixture could not be created (HTTP ${code:-?}): ${body:0:200}"
    return 0
  fi
  REVIEW_LINES_PROJECT_NAME="$name"
  smoke_own_project "$REVIEW_LINES_PROJECT_ID" "$name"

  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/analysis" \
    -d "{\"project_id\":\"$REVIEW_LINES_PROJECT_ID\"}" 2>/dev/null || echo "")
  job=$(printf '%s' "$body" | _rl_json "d.get('job_id') or ''")
  if [ -z "$job" ]; then
    _rl_fail "review-lines[analysed]" "its analysis did not start: ${body:0:200}"
    return 0
  fi

  deadline=$(( $(date +%s) + budget ))
  status=""
  error=""
  while :; do
    reply=$(smoke_curl -s "$BASE/api/v1/analysis/$job" 2>/dev/null || echo "")
    status=$(printf '%s' "$reply" | _rl_json "d.get('status') or ''")
    error=$(printf '%s' "$reply" | _rl_json "d.get('error_message') or ''")
    case "$status" in COMPLETED|FAILED|CANCELLED) break ;; esac
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "$poll"
  done
  if [ "$status" != "COMPLETED" ]; then
    _rl_fail "review-lines[analysed]" \
      "the lines project's analysis is ${status:-unreadable}, not COMPLETED inside ${budget} s${error:+: $error}"
    c yellow "        16h's line assertions did not run: with no completed analysis there is no base line to ask about"
    return 0
  fi
  c green "  PASS  review-lines[analysed]: the lines project's analysis COMPLETED"
  PASS=$((PASS + 1))

  # The lines come from the branch pass the analysis starts when it finishes, and the active line's
  # overlay from the pass after the leg's read on it (KR-20): both may land a moment AFTER the job reads
  # COMPLETED. Waited for, inside what is left of the same budget.
  verdict=$(_rl_read_on_active_line)
  if [ -n "$verdict" ]; then
    _rl_fail "review-lines[lines-recorded]" "$verdict"
    RV_PROJECT="$REVIEW_LINES_PROJECT_ID"
    RV_BODY=$(smoke_curl -s "$BASE/api/v1/projects/$REVIEW_LINES_PROJECT_ID/branches" 2>/dev/null || echo "")
    return 0
  fi
  # The build the read ordered starts only now: it gets the section's budget of its own.
  deadline=$(( $(date +%s) + budget ))
  while :; do
    listing=$(smoke_curl -s "$BASE/api/v1/projects/$REVIEW_LINES_PROJECT_ID/branches" \
      2>/dev/null || echo "")
    verdict=$(printf '%s' "$listing" | _rl_has_lines)
    [ "$verdict" = "yes" ] && break
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "$poll"
  done
  if [ "$verdict" = "yes" ]; then
    c green "  PASS  review-lines[lines-recorded]: the listing names the base, a line with its overlay built, and a line with none"
    PASS=$((PASS + 1))
  else
    _rl_fail "review-lines[lines-recorded]" \
      "the pass after the read on $REVIEWER_LINE_BRANCH did not leave the three lines inside ${budget} s — the listing holds $verdict"
  fi
  # Handed to 16h either way: what CAN be asked of the lines that are there is still asked —
  # the refusals need no overlay.
  RV_PROJECT="$REVIEW_LINES_PROJECT_ID"
  RV_BODY="$listing"
  return 0
}

# ## A line pushed AFTER the analysis, and the pass that brings it (ADR-168)
#
# `review_lines_branch_pass <repo id>` — called by 16h once it has asked its lines, on the project
# built above. Everything 16h asks is about lines that existed when the analysis ran; the promise a
# person relies on every day is about the NEXT one: push a branch, and one branch pass later review
# knows it.
#
# Production broke exactly that, and nothing in this gate could see it. 2026-09-25, read-only: the
# review of `PROJ-10387` would not start because every branch pass of its project had died on a
# heartbeat timeout since 22.09, before the pass's only graph write — a branch pushed in those
# three days never reached the graph, review refused it as LINE_UNKNOWN, and the page that pressed
# the button said "still running" for twenty minutes, because the button started a NEW pass
# whenever the one it waited for had died.
#
# ## What it does NOT do
#
# * It does not reproduce the production death. A three-line fixture has nothing to be slow on:
#   whether the sweep stays audible on a repository of a thousand branches is held by
#   tests/unit/test_orchestrator/test_the_sweep_is_never_silent_for_long.py, on real git, and on
#   the stand by the big-crm mirror. This leg holds the ROAD: that a pass started after a push ends,
#   says how it ended, and leaves the pushed line known to review.
# * The pushed line is dated 2020 and nobody reads on it, so no pass builds its overlay and no review
#   RUN starts on it (16h's active line already carries the one real run). Two grounds, either enough:
#   its date is outside the activity window, and it is still at the tip it was first recorded at
#   (KR-19) with no reader on it (KR-20). "Known to review" is therefore asserted
#   as the first review's own answer, LINE_NOT_ANALYSED — the line is on record and its analysis
#   ordered — never as a review that ran.
# * One repository. A line pushed into one repository of several is not exercised here.
#
# ## What is asserted
#
#   branch-pass[pass-finished]                 a pass the button started ran to its END inside
#                                              the budget and did not fail. The button follows
#                                              the run it was handed (`follow_run_id`) the way the
#                                              page does, so a pass that died is reported with ITS
#                                              cause; still running at the budget is a FAILURE
#   branch-pass[new-branch-becomes-reviewable] a line pushed into the fixture after that is
#                                              refused as LINE_UNKNOWN before the next pass — the
#                                              leg's own control — and as LINE_NOT_ANALYSED after it
#
# Two passes, and the first is not decoration: the button joins a pass that is already running
# (start-or-join), and the one the analysis started may still be ending. A pass that listed the
# refs BEFORE the push cannot bring the line, so the leg first lets whatever is running end, and
# only then pushes and presses again.
#
# ## The skips, and why they are not the biased kind
#
# Both are about where the section ran, never about the road: no host side of the fixture to push
# into (SMOKE_REVIEW_LINES_HOST_PATH unset — a gate pointed at a remote install), or the section
# asked the smoke's OWN project, a repository the gate did not make and must not write into.
#
# ## TO SEE IT RED
#
#   SMOKE_NEW_LINE_PUSH=0          nothing is pushed, so the pass has nothing to bring and review
#                                  still refuses the line: branch-pass[new-branch-becomes-reviewable]
#                                  "…still answers ':LINE_UNKNOWN' for smoke/pushed-after-analysis"
#                                  — seen on the development stand 2026-09-25 10:54 UTC (3 passed,
#                                  exactly this 1 failed); the green run beside it, 10:52, was
#                                  4 passed. Both through the leg's own functions, not the whole gate
#
# `branch-pass[pass-finished]` has been seen red OFFLINE only. `SMOKE_BRANCH_PASS_BUDGET=0` reddens
# a pass that outlives the gateway's first 60-second answer, and on this three-line fixture none
# does — so on the stand that knob stays green, and saying otherwise would be a claim nobody ran.
#
# Offline, each marker is reddened by TestAPassBringsALinePushedAfterTheAnalysis in
# tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py — a pass that
# dies, one that never ends, one that ends without writing the line, and a line known too early.

BRANCH_PASS_LINE="smoke/pushed-after-analysis"

# `_bp_press <project> <deadline>` — presses the branch button and follows the run it is handed
# until that run ends or the deadline passes. Prints the last answer.
_bp_press() {
  local project="$1" deadline="$2" poll="${SMOKE_BRANCH_PASS_POLL:-1}" answer run_id="" named
  while :; do
    if [ -n "$run_id" ]; then
      answer=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
        -d "{\"follow_run_id\":\"$run_id\"}" \
        "$BASE/api/v1/projects/$project/branches/sync" 2>/dev/null || echo "")
    else
      answer=$(smoke_curl -s -X POST "$BASE/api/v1/projects/$project/branches/sync" \
        2>/dev/null || echo "")
    fi
    named=$(printf '%s' "$answer" | _rl_json "d.get('run_id') or ''")
    [ -z "$named" ] || run_id="$named"
    [ "$(printf '%s' "$answer" | _rl_json "'yes' if d.get('still_running') else 'no'")" = "yes" ] \
      || break
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "$poll"
  done
  printf '%s' "$answer"
}

# `_bp_ended_well <answer> <budget>` — "" when the answer is a pass that ended and did not fail,
# otherwise the sentence that says what it was.
_bp_ended_well() {
  printf '%s' "$1" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    print("the button answered something that is not a pass: " + sys.argv[2][:200]); raise SystemExit
if not isinstance(d, dict) or "still_running" not in d:
    print("the button answered something that is not a pass: " + json.dumps(d)[:200])
elif d.get("still_running"):
    print("the pass (run %s) is still running after %s s, not finished" % (d.get("run_id") or "?", sys.argv[1]))
elif d.get("failed"):
    print("the pass (run %s) failed: %s" % (d.get("run_id") or "?", d.get("failure") or "no cause given"))' \
    "$2" "$1" 2>/dev/null || echo "the button's answer could not be read"
}

# `_bp_refusal <project> <repo> <line>` — "run_id:not_started" of the review handle for the line.
_bp_refusal() {
  local encoded
  encoded=$(python3 -c 'import sys, urllib.parse; print("/".join(urllib.parse.quote(s, safe="") for s in sys.argv[1].split("/")))' "$3")
  smoke_curl -s -X POST -H "Content-Type: application/json" -d '{}' \
    "$BASE/api/v1/projects/$1/repos/$2/branches/$encoded/review-branch" 2>/dev/null \
    | _rl_json "(d.get('run_id') or '') + ':' + (d.get('not_started') or '')"
}

# `_bp_push <host dir> <line>` — the line, committed on top of `main` in the host fixture WITHOUT
# touching its checkout: a temporary index, `commit-tree` and `update-ref`, so a reader of the
# working tree never sees another branch's files. Prints nothing on success, else what git said.
_bp_push() {
  local host="$1" line="$2" scratch out rc had_errexit=0
  case $- in *e*) had_errexit=1 ;; esac
  scratch=$(mktemp -d)
  # Plainly, never as a condition: bash suspends `set -e` inside one, and a step that failed
  # halfway would then report success.
  set +e
  out=$( (
    set -e
    export GIT_INDEX_FILE="$scratch/index"
    git -C "$host" read-tree main
    blob=$(printf 'def pushed_line_marker():\n    return "pushed"\n' \
      | git -C "$host" hash-object -w --stdin)
    git -C "$host" update-index --add --cacheinfo "100644,$blob,review_pushed_line.py"
    tree=$(git -C "$host" write-tree)
    # Dated 2020 like the dormant line, so no pass builds it — see "What it does NOT do".
    commit=$(GIT_AUTHOR_DATE="2020-01-02T00:00:00Z" GIT_COMMITTER_DATE="2020-01-02T00:00:00Z" \
      git -C "$host" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" \
      commit-tree "$tree" -p main -m "a line pushed after the analysis")
    git -C "$host" update-ref "refs/heads/$line" "$commit"
  ) 2>&1 )
  rc=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  rm -rf "$scratch"
  [ "$rc" = "0" ] || printf '%s' "${out:-git exited $rc}"
}

# Never returns non-zero, like every leg here.
review_lines_branch_pass() {
  local repo="$1" budget="${SMOKE_BRANCH_PASS_BUDGET:-300}" deadline answer verdict pushed
  local before after
  if [ -z "${REVIEW_LINES_PROJECT_ID:-}" ] || [ "${RV_PROJECT:-}" != "$REVIEW_LINES_PROJECT_ID" ]; then
    c yellow "  SKIP  branch-pass[pass-finished], branch-pass[new-branch-becomes-reviewable] — 16h asked the smoke's own project"
    c yellow "        a repository this gate did not make and must not write into; a line pushed after the analysis was NOT checked"
    return 0
  fi
  if [ -z "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ] || [ -z "$repo" ]; then
    c yellow "  SKIP  branch-pass[pass-finished], branch-pass[new-branch-becomes-reviewable] — SMOKE_REVIEW_LINES_HOST_PATH is unset"
    c yellow "        no host side of the lines fixture to push into; a line pushed after the analysis was NOT checked"
    return 0
  fi
  deadline=$(( $(date +%s) + budget ))

  # Let whatever is running end first: a pass that listed the refs before the push cannot bring it.
  answer=$(_bp_press "$REVIEW_LINES_PROJECT_ID" "$deadline")
  verdict=$(_bp_ended_well "$answer" "$budget")
  if [ -n "$verdict" ]; then
    _rl_fail "branch-pass[pass-finished]" "$verdict"
    c yellow "        branch-pass[new-branch-becomes-reviewable] was not asked: no pass ended to bring a line"
    return 0
  fi

  pushed=""
  if [ "${SMOKE_NEW_LINE_PUSH:-1}" = "1" ]; then
    pushed=$(_bp_push "$SMOKE_REVIEW_LINES_HOST_PATH" "$BRANCH_PASS_LINE")
  else
    c yellow "        the push is switched off (SMOKE_NEW_LINE_PUSH=0) — branch-pass[new-branch-becomes-reviewable] must FAIL"
  fi
  before=$(_bp_refusal "$REVIEW_LINES_PROJECT_ID" "$repo" "$BRANCH_PASS_LINE")

  answer=$(_bp_press "$REVIEW_LINES_PROJECT_ID" "$deadline")
  verdict=$(_bp_ended_well "$answer" "$budget")
  if [ -n "$verdict" ]; then
    _rl_fail "branch-pass[pass-finished]" "$verdict"
    c yellow "        branch-pass[new-branch-becomes-reviewable] was not asked: the pass after the push did not end well"
    return 0
  fi
  c green "  PASS  branch-pass[pass-finished]: the pass the button started ran to its end and did not fail"
  PASS=$((PASS + 1))

  after=$(_bp_refusal "$REVIEW_LINES_PROJECT_ID" "$repo" "$BRANCH_PASS_LINE")
  if [ -n "$pushed" ]; then
    _rl_fail "branch-pass[new-branch-becomes-reviewable]" \
      "the line could not be pushed into the fixture, so nothing was asked of the pass: ${pushed:0:200}"
  elif [ "$before" != ":LINE_UNKNOWN" ]; then
    _rl_fail "branch-pass[new-branch-becomes-reviewable]" \
      "review answered '${before:-nothing}' for $BRANCH_PASS_LINE before any pass had run after the push, not ':LINE_UNKNOWN' — the answer after the pass says nothing about the pass"
  elif [ "$after" = ":LINE_NOT_ANALYSED" ]; then
    c green "  PASS  branch-pass[new-branch-becomes-reviewable]: a line pushed after the analysis is known to review one pass later"
    PASS=$((PASS + 1))
  else
    _rl_fail "branch-pass[new-branch-becomes-reviewable]" \
      "one pass after the push review still answers '${after:-nothing}' for $BRANCH_PASS_LINE, not ':LINE_NOT_ANALYSED' (it answered '$before' before the pass)"
  fi
  return 0
}
