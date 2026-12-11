#!/usr/bin/env bash
# review-range — a review of a line covers the line's OWN change (ADR-169).
#
# Sourced by e2e-smoke.sh after leg 16y and never run alone: it reads BASE, smoke_curl, c, the
# PASS/FAIL/ERRORS counters the gate owns, REVIEW_LINES_PROJECT_ID and RV_PROJECT (the project
# section 16h built and asked), SMOKE_REVIEW_LINES_HOST_PATH (the host side of its fixture) and
# section 15d's HOST_JOB_STATUS.
#
# ## Why
#
# 2026-09-25, production, read-only: the first review of big-crm's PROJ-10387 selected 270 files
# where the branch had written 24. It measured the change from the TIP of a develop that had
# moved 93 commits (294 files) since the branch was cut, so every one of those commits entered
# the branch's change with its sign reversed, and the review was of work nobody on the branch
# had done. PROJ-10387 had since been merged by a merge commit, and a review of a merged line from
# the base's tip is the diff of the base AFTER the merge — the wrong files entirely. Every unit
# test was green: no fixture had a base that moved.
#
# The lines fixture has both shapes now (`scripts/internal/review-lines-fixture.sh`): main moves
# after the active line is cut, and a second line is merged into main by a merge commit, after
# which main moves again.
#
# ## What is asserted — and what is read off git rather than off the product
#
#   review-range[own-change-only]
#       the stored review of 16h's active line selected ONE file, and names as the commit it was
#       reviewed from the one where the line left main — `git merge-base`, computed by this leg
#       in the fixture itself. A review from main's tip selects four files and names no such
#       commit.
#   review-range[merged-branch-reviews-its-mr]
#       the merged line's stored review selected ONE file, from the commit it left main at
#       (`git merge-base <merge>^1 <line>`), and names the merge commit that took it in — the
#       first commit of main's first-parent line that contains the line's tip. A review from
#       main's tip selects one file too, THE WRONG ONE — which is why the count alone is not
#       the assertion.
#   review-range[merged-review-outlives-its-overlay]
#       the merged line's review survives the rebuild of its overlay (ADR-171). The step moves
#       main by one commit in the fixture, runs the branch pass to its end, checks the pass
#       rebuilt the merged line's overlay against the new main, and reviews the line again:
#       that review must find the stored verdict of the line's file — its `rechecked_because`
#       names no "no stored result for this file" (the base moved, so the verdict is judged
#       again for "inputs moved", and never for having been deleted). The stand's big-crm mirror,
#       2026-09-27: the overlay rebuild after `acme-develop` moved took all 24 verdicts and the
#       finding of the merged PROJ-10387 and left its state reading "covered". The first review of the line
#       is the instrument's control: it must name that same reason once, or the step says it
#       evaluated nothing. It runs LAST of this leg's steps, because it moves main — and it is the
#       FIRST section to move it: section 16zg moves main too, after this one, and the knowledge
#       review's `old_base` reason compares a base line's TIP COMMIT TIME with each entry. So this
#       step's commit — to a file of its own, touching no entry's code — already makes the entries
#       16zf wrote old-base candidates, which is why that section measures its old base from the
#       writes rather than across its own sweep (`knowledge-review-leg.sh`, «Who else moves main»).
#
# ## What it does NOT do
#
# * Judge the reviewer. Each run goes through the host worker like any review, and its model
#   may answer, fail or be absent: a run whose every unit failed still records the range it
#   measured, and the range is all the first two steps read. Whether a reviewer finds anything
#   is 16y's. The outlives step reads more — a STORED verdict, which only a judged file leaves
#   (review_service.domain.persist keeps checked units only) — so it needs a reviewer that
#   answered: without a host worker it is skipped (below), and a first review that judged
#   nothing is "not evaluated" with its reasons, never blamed on the rebuild.
# * Cover a fast-forward merge (git keeps no record of where the line began — refused by name)
#   or a squash merge (reviewed from the merge-base, like a line not yet merged). Both are held
#   by unit tests on real git: tests/unit/test_shared/test_a_branch_is_reviewed_from_where_it_left_its_base.py.
# * Cover a line cut from a release branch: the base is the repository's default line. The
#   choice is ADR-169's, named there.
#
# ## The skips, and why they are not the biased kind
#
# Both are about where the section ran, never about the road: 16h asked the smoke's OWN project
# (a repository this gate did not make and knows no history of), or there is no host side of
# the fixture to read commits from (SMOKE_REVIEW_LINES_HOST_PATH unset — a gate pointed at a
# remote install).
#
# The outlives step alone also skips when section 15d found no host worker answering
# (HOST_JOB_STATUS other than 200) — the condition 16y and 17e skip on. It is another section's
# answer, a different job on the same queue, not this step's outcome, and 15d fails by itself
# without a worker, so the skip hides nothing (knowledge/note/86c979755e144bc3b660f7a0a36eea0b).
# The skip comes before main moves.
#
# ## What the outlives step costs
#
# One more branch pass (one overlay rebuilt) and one more review of one file, per gate run.
#
# ## TO SEE IT RED
#
# Offline, against the product as it was before ADR-169 — a review measured from the base's tip
# with no range recorded, a line not merged measured from the tip, a merged line reviewed without
# its merge — each marker is reddened on its own by
# tests/unit/test_release_gate/test_the_review_range_leg_sees_a_review_of_the_wrong_change.py,
# which sources this file and builds the fixture's history with the real function. The same file
# reddens the outlives step against the product before ADR-171 (the rebuild takes the verdict),
# and names it "not evaluated" when the pass did not rebuild, the first review recorded no
# reason, or the first review judged nothing; with no host worker it holds the skip.
#
# Live, on the stand, 2026-09-27: red once, for a defect this leg was not written for —
# review-range[merged-branch-reviews-its-mr] said "it selected None file(s) … reviewed from
# 'nothing'", because the merged line's review state was never stored (the reviewer quoted one
# line twice, the run composed one address twice and the writer refused the whole state; fixed in
# review_service.domain.run._one_per_address). Green 2/2 after that fix. The product before
# ADR-169 is not running anywhere a gate can reach, so red for THAT reason is offline only.
#
# Live, 2026-09-30 23:25–23:28 UTC: the outlives step red for a defect of its own. No
# agent-job-worker polled, so the merged line's first review judged nothing (Temporal:
# run_review_group ScheduleToStart timeout, OutOfBandUnreached) and stored nothing; the step
# checked only that the first review named "nothing stored", moved main, and read the second
# review's "nothing stored" as the rebuild taking the verdict — while graph-service logged the
# rebuild with pruned=0/0. Hence the 15d skip and the "judged" precondition above.
#
# Live, 2026-10-31 (release gate): review-range[merged-branch-reviews-its-mr] red on a correct
# product — "no review started on smoke/merged-line", not_started LINE_NOT_ANALYSED, "its
# analysis has been ordered". Since KR-19/KR-20 (2026-10-27) a line pushed once and read on by
# nobody is no pass's work, and the merged line is exactly that: no overlay until a review asks,
# and the first ask is the refusal that orders it (ADR-146). KR-20's live check saw the merged
# line bare and ran only 16h and the knowledge-review leg, so this leg met the rule first here.
# The leg now does what the refusal tells a person — one branch pass, then the same ask again
# (`_rr_review`); the offline test's stand-in refuses an unbuilt line the same way, and a pass
# that does not take the order stays red with the refusal quoted.

_rr_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

_rr_git() {
  git -C "$SMOKE_REVIEW_LINES_HOST_PATH" "$@" 2>/dev/null
}

# `_rr_field <json> <key>` — one string field of a JSON answer, or nothing.
_rr_field() {
  printf '%s' "$1" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get(sys.argv[1]) or "")' "$2" 2>/dev/null || true
  return 0
}

# `_rr_dispatch <url>` — asks for a review of the line at <url>; prints the gateway's handle.
_rr_dispatch() {
  smoke_curl -s -X POST -H "Content-Type: application/json" -d '{}' "$1/review-branch" \
    2>/dev/null || echo ""
  return 0
}

# `_rr_review <project> <repo> <line>` — reviews the line and prints its stored review state, or
# one line starting with "!" that says why there is none. Never returns non-zero.
#
# A line no pass has built yet is refused with `not_started` = LINE_NOT_ANALYSED, and the refusal
# orders its analysis and says how to have it sooner: sync the branches. The merged line is such a
# line — pushed once and read on by nobody, so no pass is its until a review asks (KR-19, KR-20).
# The leg does what that sentence tells a person: one branch pass, followed to its end, then the
# same ask again. Only the field is read, never the words beside it.
_rr_review() {
  local project="$1" repo="$2" line="$3"
  local url="$BASE/api/v1/projects/$project/repos/$repo/branches/$line"
  local budget="${SMOKE_REVIEW_RANGE_BUDGET:-900}" poll="${SMOKE_REVIEW_RANGE_POLL:-5}"
  local dispatch run_id state reply deadline after=""
  dispatch=$(_rr_dispatch "$url")
  run_id=$(_rr_field "$dispatch" run_id)
  if [ -z "$run_id" ] && [ "$(_rr_field "$dispatch" not_started)" = "LINE_NOT_ANALYSED" ]; then
    _rr_sweep "$project" >/dev/null
    after=" even after the branch pass its first ask ordered"
    dispatch=$(_rr_dispatch "$url")
    run_id=$(_rr_field "$dispatch" run_id)
  fi
  if [ -z "$run_id" ]; then
    printf '!no review started on %s%s: %s\n' "$line" "$after" "${dispatch:0:300}"
    return 0
  fi
  deadline=$((SECONDS + budget))
  state=""
  while :; do
    reply=$(smoke_curl -s "$BASE/api/v1/projects/$project/review-runs/$run_id" 2>/dev/null \
      || echo "")
    state=$(printf '%s' "$reply" | python3 -c \
      'import json,sys; print(json.load(sys.stdin).get("state") or "")' 2>/dev/null || echo "")
    if [ -n "$state" ] && [ "$state" != "RUNNING" ]; then
      break
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      break
    fi
    sleep "$poll"
  done
  if [ "$state" != "COMPLETED" ]; then
    printf '!the review of %s is %s, not COMPLETED inside %s s: %s\n' \
      "$line" "${state:-unanswered}" "$budget" "${reply:0:300}"
    return 0
  fi
  smoke_curl -s "$url/review-state" 2>/dev/null || echo "!the review state of $line is unreadable"
  return 0
}

# `_rr_verdict <state json> <path> <from> <merged in>` — "ok", or the sentence saying what the
# stored review covers instead.
_rr_verdict() {
  printf '%s' "$1" | python3 -c '
import json, sys
path, reviewed_from, merged_in = sys.argv[1:4]
raw = sys.stdin.read()
if raw.startswith("!"):
    print(raw[1:].strip()); raise SystemExit
try:
    coverage = (json.loads(raw) or {}).get("coverage") or {}
except ValueError:
    print("the review state is not JSON: " + raw[:200]); raise SystemExit
problems = []
if coverage.get("selected") != 1:
    problems.append("it selected %r file(s), not the line'"'"'s own 1 (%s)" % (coverage.get("selected"), path))
if (coverage.get("reviewed_from_sha") or "") != reviewed_from:
    problems.append("it says it was reviewed from %r, not from %s where the line left main"
                    % (coverage.get("reviewed_from_sha") or "nothing", reviewed_from[:12]))
if (coverage.get("merged_in_sha") or "") != merged_in:
    problems.append("it names %r as the merge that took it in, not %r"
                    % (coverage.get("merged_in_sha") or "nothing", merged_in[:12] or "none"))
print("; ".join(problems) or "ok")' "$2" "$3" "$4" 2>/dev/null || echo "an unreadable review state"
  return 0
}

#: What the planner says of a file with no stored verdict (`reconcile.decide_reuse`) — the one
#: reason the outlives step reads. Pinned to the producer by the offline test, so a reworded
#: reason reddens that test instead of turning the step into a check of nothing.
RANGE_NOTHING_STORED="no stored result for this file"
#: What the outlives step adds to main, to move the base under the merged line.
RANGE_BASE_MOVES_AGAIN_PATH="review_base_moves_again.py"

# `_rr_nothing_stored <state json>` — how many files the stored review judged again because
# nothing was stored for them; empty when the state says nothing readable about it.
_rr_nothing_stored() {
  printf '%s' "$1" | python3 -c '
import json, sys
try:
    coverage = (json.loads(sys.stdin.read()) or {}).get("coverage") or {}
except ValueError:
    raise SystemExit
reasons = coverage.get("rechecked_because")
if isinstance(reasons, dict):
    print(int(reasons.get(sys.argv[1], 0)))' "$RANGE_NOTHING_STORED" 2>/dev/null || true
  return 0
}

# `_rr_move_base` — one commit on main in the host side of the fixture, the way a base line
# moves on under a branch merged into it. Prints main's new tip, or nothing when git refused.
_rr_move_base() {
  local ident=(-c user.email=smoke@ai-council.local -c "user.name=AI Council smoke")
  printf 'def base_moves_again_marker():\n    return "again"\n' \
    > "$SMOKE_REVIEW_LINES_HOST_PATH/$RANGE_BASE_MOVES_AGAIN_PATH" 2>/dev/null || return 0
  git -C "$SMOKE_REVIEW_LINES_HOST_PATH" add -A >/dev/null 2>&1 || return 0
  git -C "$SMOKE_REVIEW_LINES_HOST_PATH" "${ident[@]}" commit -q \
    -m "the base moves on after the merged line was reviewed" >/dev/null 2>&1 || return 0
  _rr_git rev-parse main || true
  return 0
}

# `_rr_sweep <project>` — the branch pass, followed to its end the way the page follows it: a
# second POST attaches to the pass still running (ADR-146). Prints the last answer.
_rr_sweep() {
  local project="$1" budget="${SMOKE_REVIEW_RANGE_BUDGET:-900}" poll="${SMOKE_REVIEW_RANGE_POLL:-5}"
  local deadline=$((SECONDS + budget)) body running
  while :; do
    body=$(smoke_curl -s -X POST "$BASE/api/v1/projects/$project/branches/sync" 2>/dev/null \
      || echo "")
    running=$(printf '%s' "$body" | python3 -c '
import json, sys
print("running" if json.load(sys.stdin).get("still_running") else "done")' 2>/dev/null \
      || echo "unreadable")
    if [ "$running" != "running" ] || [ "$SECONDS" -ge "$deadline" ]; then
      break
    fi
    sleep "$poll"
  done
  printf '%s' "$body"
  return 0
}

# `_rr_overlay_base <branches json> <line>` — the commit of main the line's overlay was last
# built against, or nothing.
_rr_overlay_base() {
  printf '%s' "$1" | python3 -c '
import json, sys
d = json.load(sys.stdin)
rows = d.get("branches") if isinstance(d, dict) else d
row = next((r for r in rows or [] if r.get("name") == sys.argv[1]), None) or {}
print((row.get("overlay") or {}).get("base_computed_from") or "")' "$2" 2>/dev/null || true
  return 0
}

# `_rr_judged <state json>` — "ok" when the review judged every file it selected, or the phrase
# saying how many it judged and why the rest were not. Only a judged file stores a verdict
# (review_service.domain.persist keeps checked units only), so it is the outlives step's
# precondition: a first review that judged nothing leaves the rebuild nothing to take.
_rr_judged() {
  printf '%s' "$1" | python3 -c '
import json, sys
try:
    coverage = (json.loads(sys.stdin.read()) or {}).get("coverage") or {}
except ValueError:
    print("left a review state that is not JSON"); raise SystemExit
selected, checked = coverage.get("selected"), coverage.get("checked")
if isinstance(selected, int) and selected > 0 and checked == selected:
    print("ok"); raise SystemExit
reasons = coverage.get("reasons") or {}
why = "; ".join("%s (%s)" % (reason, count) for reason, count in sorted(reasons.items()))
print("judged %r of its %r file(s)%s" % (checked, selected, ": " + why if why else ", naming no reason"))' \
    2>/dev/null || echo "left an unreadable review state"
  return 0
}

# `_rr_outlived <state json> <path>` — "ok" when the review after the rebuild found the stored
# verdict, or the sentence saying what it found instead.
_rr_outlived() {
  printf '%s' "$1" | python3 -c '
import json, sys
path, nothing_stored = sys.argv[1:3]
raw = sys.stdin.read()
if raw.startswith("!"):
    print(raw[1:].strip()); raise SystemExit
try:
    coverage = (json.loads(raw) or {}).get("coverage") or {}
except ValueError:
    print("the review state is not JSON: " + raw[:200]); raise SystemExit
reasons = coverage.get("rechecked_because")
if coverage.get("selected") != 1:
    print("it selected %r file(s), not the line'"'"'s own 1 (%s)" % (coverage.get("selected"), path))
elif not isinstance(reasons, dict):
    print("the stored review carries no rechecked_because, so what it found stored cannot be told")
elif reasons.get(nothing_stored):
    print("the review after the rebuild found no stored verdict for %s — the overlay'"'"'s rebuild "
          "took it (rechecked_because %s)" % (path, json.dumps(reasons, sort_keys=True)))
else:
    print("ok")' "$2" "$RANGE_NOTHING_STORED" 2>/dev/null || echo "an unreadable review state"
  return 0
}

# `_rr_outlives <project> <repo> <first review state>` — the step behind
# review-range[merged-review-outlives-its-overlay]; see the header.
_rr_outlives() {
  local project="$1" repo="$2" first="$3"
  local marker="review-range[merged-review-outlives-its-overlay]"
  local stored judged before tip sweep ended built second verdict
  # Without a reviewer nothing is stored, and the next review names "nothing stored" whatever
  # the rebuild did — the one reading this step exists to catch. The condition is section
  # 15d's answer, a different job on the same queue, never this step's own outcome, and 15d
  # fails by itself when no worker polls, so the skip hides nothing. Before main moves: a
  # skipped step changes nothing.
  if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
    c yellow "  SKIP  $marker — section 15d found no host worker answering (HTTP ${HOST_JOB_STATUS:-none}):"
    c yellow "        no review can store a verdict, so that a merged line's review outlives its overlay's rebuild was NOT verified"
    return 0
  fi
  stored=$(_rr_nothing_stored "$first")
  if [ "$stored" != "1" ]; then
    _rr_fail "$marker" "not evaluated: the first review of $RANGE_MERGED_LINE did not name \"$RANGE_NOTHING_STORED\" once (read: ${stored:-nothing}), so the reason this step reads is not recorded and its absence later would prove nothing"
    return 0
  fi
  judged=$(_rr_judged "$first")
  if [ "$judged" != "ok" ]; then
    _rr_fail "$marker" "not evaluated: the first review of $RANGE_MERGED_LINE $judged — only a judged file stores a verdict, so the rebuild had nothing to take and \"$RANGE_NOTHING_STORED\" after it would prove nothing"
    return 0
  fi
  # A main that did not move leaves the overlay current: no rebuild, nothing pruned, and a
  # product that loses the review passes as surely as one that keeps it.
  before=$(_rr_git rev-parse main || true)
  tip=$(_rr_move_base)
  if [ -z "$tip" ] || [ "$tip" = "$before" ]; then
    _rr_fail "$marker" "not evaluated: main could not be moved in the fixture at $SMOKE_REVIEW_LINES_HOST_PATH"
    return 0
  fi
  sweep=$(_rr_sweep "$project")
  ended=$(printf '%s' "$sweep" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("failed" if d.get("failed") else "running" if d.get("still_running") else "done")' \
    2>/dev/null || echo "unreadable")
  if [ "$ended" != "done" ]; then
    _rr_fail "$marker" "not evaluated: the branch pass after main moved is $ended: ${sweep:0:300}"
    return 0
  fi
  built=$(_rr_overlay_base "$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" \
    2>/dev/null || echo "")" "$RANGE_MERGED_LINE")
  if [ "$built" != "$tip" ]; then
    _rr_fail "$marker" "not evaluated: the pass did not rebuild $RANGE_MERGED_LINE's overlay against the moved main (built against ${built:-nothing}, main is ${tip:0:12}) — without the rebuild, a product that loses the review answers like one that keeps it"
    return 0
  fi
  second=$(_rr_review "$project" "$repo" "$RANGE_MERGED_LINE")
  verdict=$(_rr_outlived "$second" "$RANGE_MERGED_PATH")
  if [ "$verdict" = "ok" ]; then
    c green "  PASS  $marker: main moved and the pass rebuilt the merged line's overlay, and the next review still found its stored verdict"
    PASS=$((PASS + 1))
  else
    _rr_fail "$marker" "$verdict"
  fi
  return 0
}

# Never returns non-zero, like every leg here.
review_range_leg() {
  if [ -z "${REVIEW_LINES_PROJECT_ID:-}" ] || [ "${RV_PROJECT:-}" != "${REVIEW_LINES_PROJECT_ID:-}" ]; then
    c yellow "  SKIP  review-range[own-change-only], review-range[merged-branch-reviews-its-mr], review-range[merged-review-outlives-its-overlay] — 16h asked the smoke's own project"
    c yellow "        whose history this gate did not write; what a review of a line COVERS was NOT checked"
    return 0
  fi
  if [ -z "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ]; then
    c yellow "  SKIP  review-range[own-change-only], review-range[merged-branch-reviews-its-mr], review-range[merged-review-outlives-its-overlay] — SMOKE_REVIEW_LINES_HOST_PATH is unset"
    c yellow "        no host side of the lines fixture to read commits from; what a review COVERS was NOT checked"
    return 0
  fi
  local project="$REVIEW_LINES_PROJECT_ID" repo state verdict fork merge merge_fork
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" 2>/dev/null | python3 -c '
import json, sys
d = json.load(sys.stdin)
rows = d.get("branches") if isinstance(d, dict) else d
print(next((r["repo_id"] for r in rows or [] if r.get("repo_id")), ""))' 2>/dev/null || echo "")
  if [ -z "$repo" ]; then
    _rr_fail "review-range[own-change-only]" "the lines project lists no repository to review a line in"
    _rr_fail "review-range[merged-branch-reviews-its-mr]" "the lines project lists no repository to review a line in"
    return 0
  fi

  fork=$(_rr_git merge-base main "$REVIEWER_LINE_BRANCH" || true)
  state=$(_rr_review "$project" "$repo" "$REVIEWER_LINE_BRANCH")
  verdict=$(_rr_verdict "$state" "$REVIEWER_LINE_PATH" "$fork" "")
  if [ -z "$fork" ]; then
    _rr_fail "review-range[own-change-only]" "the fixture names no commit where $REVIEWER_LINE_BRANCH left main"
  elif [ "$verdict" = "ok" ]; then
    c green "  PASS  review-range[own-change-only]: the active line is reviewed as its own one file, from ${fork:0:12} where it left main"
    PASS=$((PASS + 1))
  else
    _rr_fail "review-range[own-change-only]" "$verdict"
  fi

  merge=$(_rr_git rev-list --first-parent --ancestry-path "$RANGE_MERGED_LINE..main" | tail -1 || true)
  merge_fork=""
  [ -z "$merge" ] || merge_fork=$(_rr_git merge-base "$merge^1" "$RANGE_MERGED_LINE" || true)
  state=$(_rr_review "$project" "$repo" "$RANGE_MERGED_LINE")
  verdict=$(_rr_verdict "$state" "$RANGE_MERGED_PATH" "$merge_fork" "$merge")
  if [ -z "$merge" ] || [ -z "$merge_fork" ]; then
    _rr_fail "review-range[merged-branch-reviews-its-mr]" "the fixture names no merge commit for $RANGE_MERGED_LINE"
  elif [ "$verdict" = "ok" ]; then
    c green "  PASS  review-range[merged-branch-reviews-its-mr]: the merged line is reviewed as its merge request was, ${merge_fork:0:12}..its tip, as merged in ${merge:0:12}"
    PASS=$((PASS + 1))
  else
    _rr_fail "review-range[merged-branch-reviews-its-mr]" "$verdict"
  fi
  # LAST, because it moves main: every step above measures ranges against the fixture as built.
  _rr_outlives "$project" "$repo" "$state"
  return 0
}
