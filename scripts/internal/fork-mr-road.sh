#!/usr/bin/env bash
# shellcheck shell=bash
#
# The fork road on any forge (ADR-181): a merge request opened from a fork is listed, mirrored and
# reviewed on its own line. The forge's half — the fixture repository, the scripted forge, the
# user's connection, the project and its analysis — is the calling leg's (github-fork-lib.sh inside
# leg 17i on the scripted GitHub, or a leg a build adds for a forge of its own), and so is how to
# see it red.
#
# ## What it asserts
#
# Written in GitLab's notation — merge request `!1` on the line `merge-requests/1`; on GitHub the
# same is pull request #1 on the line `pull/1`.
#
#   fork-mr[listed-on-its-line]        the open merge requests, read through the gateway, name
#                                      !1's line `merge-requests/1` and say it came from a fork —
#                                      read beside the control that !1 is listed at all, at F1;
#   fork-mr[mirrored-on-its-line]      after a branch pass, the project's branches hold
#                                      `merge-requests/1` at F1, numbered 1, cut from `main` as
#                                      RECORDED (the merge request's target), not guessed — read
#                                      beside the control that the same listing holds `main` at M2;
#   fork-mr[review-knows-the-line]     Review on `merge-requests/1` either runs or orders the line's
#                                      analysis (LINE_NOT_ANALYSED) — never LINE_UNKNOWN — read
#                                      beside the control that a line nobody opened
#                                      (`merge-requests/2`) IS refused LINE_UNKNOWN;
#   fork-mr[unread-is-not-reviewed]    the review state of !3, opened after the last branch pass and
#                                      read by no pass yet, is "never reviewed" — not "unavailable",
#                                      which is what keycloak's #53273 read on 2026-09-28 — read
#                                      beside the control that a branch nobody has DOES read
#                                      unavailable;
#   fork-mr[opened-since-built-in-one-pass]
#                                      Review on !3 answers LINE_UNKNOWN and orders the line although
#                                      the graph has none, and ONE branch pass then both brings
#                                      merge-requests/3 in and builds its overlay — read beside the
#                                      control that !4, brought in by the same pass and ordered by
#                                      nobody, stays unbuilt (ADR-181: a merge-request line is built
#                                      only on demand). Before 2026-09-29 the order could not be
#                                      placed, the line came in unbuilt, and the review asked again
#                                      needed a second pass;
#   fork-mr[request-outlives-the-page] (ADR-184) the refused Review on !3 is KEPT as the leg
#                                      user's request: !3's review state names an open request
#                                      by that user — read beside the control that !4, asked
#                                      about by nobody, has no request. Before 2026-09-29 what a
#                                      press left to do lived in the browser tab and died with it
#                                      (keycloak !53279);
#   fork-mr[requested-review-starts-by-itself]
#                                      after the one pass has built !3's line, nobody asks for !3
#                                      again: a tick of the MR sweep (its schedule triggered, as
#                                      leg 16n does) serves the request, starting the review and
#                                      closing the request as dispatched with the run — read
#                                      beside the control that !4 still has no request;
#   fork-mr[reviewed-on-the-fork-head] with a host worker (15d): after the pass the review ordered,
#                                      the review COMPLETES on F1, from M1, over the one file the
#                                      fork changed, with no unit failed. F1 is on no branch, so
#                                      the review's own clone reaches it only by asking the forge
#                                      for the commit itself (review_material.py).
#
# NOT an entry point, and not a leg: sourced by those legs, whose shell owns the smoke's counters,
# `c`, `warn`, `$BASE`, HOST_JOB_STATUS and `_mr_sweep_trigger` (mr-sweep-leg.sh).
#
# What the caller sets before `fork_mr_listed` and `fork_mr_road`, read through bash's dynamic
# scope:
#   FM_FORGE, FM_SIGIL            the forge's name and its sign for a number ("GitLab", "!")
#   FM_LISTING                    the gateway path of the repository's open merge requests
#   _FM_IID, _FM_LINE             the merge request opened from a fork, and its line
#   _FM_GHOST                     a line nobody opened
#   _FM_FRESH_IID, _FM_FRESH_LINE opened only by `_fm_open_since`, and asked about
#   _FM_IDLE_IID, _FM_IDLE_LINE   opened with it, and asked about by nobody
#   sha_m1 sha_f1 sha_m2 sha_f3 sha_f4   the fixture's commits (the calling leg draws them)
#   project_id, leg_user_id, run_tag
#   _fm_api METHOD PATH [BODY]    the leg user's call: the body, then the HTTP code on the last line
#   _fm_open_since                opens !FRESH and !IDLE on the forge; on failure returns 1 with
#                                 the reason in `fm_open_why`
#
# Both functions return 0 ALWAYS: they run under the smoke's `set -euo pipefail`. A step is judged
# only on the one before it having held; the caller cleans up after `fork_mr_road` returns.

# shellcheck disable=SC2317  # helpers are called from the road, not fall-through
# shellcheck disable=SC2154  # the caller's variables, named above

# `_fm_json <python expression over d>` — reads JSON on stdin, prints the expression or "".
_fm_json() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    raise SystemExit
print(eval(sys.argv[1]))' "$1" 2>/dev/null || true
}

# `_fm_listed <HTTP code> <head sha>` — judges the gateway's open-merge-request listing on stdin:
# "ok", "control<TAB>why" (!1 is not there to judge) or "fail<TAB>why".
_fm_listed() {
  python3 -c '
import json, sys
code, head, iid, line, sigil = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
name = "%s%d" % (sigil, iid)
try:
    d = json.load(sys.stdin)
except ValueError:
    print("control\tthe listing answered HTTP %s with something that is not JSON" % code); raise SystemExit
if code != "200" or not isinstance(d, dict):
    print("control\tthe listing answered HTTP %s: %s" % (code, json.dumps(d)[:300])); raise SystemExit
listed = [m for m in d.get("merge_requests") or [] if isinstance(m, dict) and m.get("number") == iid]
if not listed:
    print("control\tthe listing holds no %s (%d merge request(s))" % (name, len(d.get("merge_requests") or [])))
elif listed[0].get("head_sha") != head:
    print("control\t%s is listed at %s, not at the head the forge holds (%s)" % (name, str(listed[0].get("head_sha"))[:12], head[:12]))
elif "line" not in listed[0]:
    print("fail\t%s is listed with no line at all — only its source branch %r" % (name, listed[0].get("source_branch")))
elif listed[0].get("line") != line or listed[0].get("source_is_fork") is not True:
    print("fail\t%s is listed on line %r, source_is_fork=%r" % (name, listed[0].get("line"), listed[0].get("source_is_fork")))
else:
    print("ok")' "$1" "$2" "$_FM_IID" "$_FM_LINE" "$FM_SIGIL" 2>/dev/null || printf 'control\tthe listing could not be read\n'
}

# `_fm_mirrored <HTTP code> <M2> <F1>` — judges the project's branch listing on stdin:
# "ok<TAB>repo id", "control<TAB>why" (the listing could not be read) or "fail<TAB>why".
# A listing that READS but holds no `main` at M2 is a FAIL, not an unverified control: the pass
# before it said it ended well, and a pass that loses the base line while bringing merge requests
# in is exactly the defect a skip here would hide.
_fm_mirrored() {
  python3 -c '
import json, sys
code, base, head, iid, line = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("control\tthe branch listing answered HTTP %s with something that is not JSON" % code); raise SystemExit
if code != "200" or not isinstance(d, dict) or not isinstance(d.get("branches"), list):
    print("control\tthe branch listing answered HTTP %s: %s" % (code, json.dumps(d)[:300])); raise SystemExit
rows = [r for r in d["branches"] if isinstance(r, dict)]
main = [r for r in rows if r.get("name") == "main"]
if not main or main[0].get("tip_sha") != base:
    print("fail\tafter a pass that ended well the branches do not hold main at %s: %s" % (
        base[:12], ", ".join("%s@%s" % (r.get("name"), str(r.get("tip_sha"))[:12]) for r in rows) or "no branches"))
    raise SystemExit
mine = [r for r in rows if r.get("name") == line]
if not mine:
    print("fail\tno %s among the %d branches: %s" % (line, len(rows), ", ".join(sorted(str(r.get("name")) for r in rows))))
    raise SystemExit
r = mine[0]
wrong = []
if r.get("tip_sha") != head:
    wrong.append("at %s, not the fork head %s" % (str(r.get("tip_sha"))[:12], head[:12]))
if r.get("merge_request") != iid:
    wrong.append("numbered %r, not %d" % (r.get("merge_request"), iid))
if r.get("parent") != "main" or r.get("parent_inferred") is not False:
    wrong.append("cut from %r (inferred=%r), not recorded from main" % (r.get("parent"), r.get("parent_inferred")))
if (r.get("status") or "active") != "active":
    wrong.append("status %r" % r.get("status"))
print("fail\t%s is %s" % (line, "; ".join(wrong)) if wrong else "ok\t%s" % (r.get("repo_id") or ""))' \
    "$1" "$2" "$3" "$_FM_IID" "$_FM_LINE" 2>/dev/null || printf 'control\tthe branch listing could not be read\n'
}

# `_fm_state <HTTP code>` — judges a review-state answer on stdin: "never" (no coverage and no
# reason: nobody has reviewed the line), "unavailable<TAB>reason", "reviewed<TAB>coverage" or
# "unreadable<TAB>why".
_fm_state() {
  python3 -c '
import json, sys
code = sys.argv[1]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("unreadable\tthe review state answered HTTP %s with something that is not JSON" % code); raise SystemExit
if code != "200" or not isinstance(d, dict) or "unavailable_reason" not in d:
    print("unreadable\tthe review state answered HTTP %s: %s" % (code, json.dumps(d)[:300])); raise SystemExit
if d.get("unavailable_reason"):
    print("unavailable\t%s" % str(d["unavailable_reason"]).replace("\t", " ").replace("\n", " ")[:300])
elif d.get("coverage") is not None:
    print("reviewed\t%s" % json.dumps(d["coverage"])[:200])
else:
    print("never")' "$1" 2>/dev/null || printf 'unreadable\tthe review state could not be read\n'
}

# `_fm_request <HTTP code>` — what a review-state answer on stdin says about a person's request for
# the line (ADR-184): "open<TAB>requested by", "dispatched<TAB>run id", "<other state><TAB>", "none"
# (nobody asked), "unsaid" (a product that says nothing about requests: no `activity` at all) or
# "unreadable<TAB>why" (the request, or the whole answer, could not be read).
_fm_request() {
  python3 -c '
import json, sys
code = sys.argv[1]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("unreadable\tthe review state answered HTTP %s with something that is not JSON" % code); raise SystemExit
if code != "200" or not isinstance(d, dict):
    print("unreadable\tthe review state answered HTTP %s: %s" % (code, json.dumps(d)[:300])); raise SystemExit
a = d.get("activity")
if not isinstance(a, dict):
    print("unsaid"); raise SystemExit
if a.get("request_unreadable_reason"):
    print("unreadable\t%s" % str(a["request_unreadable_reason"]).replace("\t", " ")[:300]); raise SystemExit
r = a.get("request")
if not isinstance(r, dict):
    print("none"); raise SystemExit
state = str(r.get("state") or "")
print("%s\t%s" % (state, r.get("requested_by", "") if state == "open" else r.get("run_id", "")))' \
    "$1" 2>/dev/null || printf 'unreadable\tthe review state could not be read\n'
}

# `_fm_built <HTTP code> <F3> <F4>` — judges the branch listing on stdin after the one pass that
# followed Review's order on !3: "ok", "control<TAB>why" (the listing shows no unordered merge-
# request line left unbuilt, so it cannot tell a built line from one that is not) or "fail<TAB>why".
# Built means what review-service reads before it dispatches (`ReviewMaterialAddress.ends_resolved`):
# the overlay was computed at the line's tip, against a base on record.
_fm_built() {
  python3 -c '
import json, sys
code, fresh_sha, idle_sha, fresh, idle = sys.argv[1:6]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("control\tthe branch listing answered HTTP %s with something that is not JSON" % code); raise SystemExit
if code != "200" or not isinstance(d, dict) or not isinstance(d.get("branches"), list):
    print("control\tthe branch listing answered HTTP %s: %s" % (code, json.dumps(d)[:300])); raise SystemExit
rows = {r.get("name"): r for r in d["branches"] if isinstance(r, dict)}
def built(r):
    o = r.get("overlay") or {}
    return bool(o.get("computed_from")) and o.get("computed_from") == r.get("tip_sha") and bool(o.get("base_computed_from"))
def seen(r):
    o = r.get("overlay") or {}
    return json.dumps({k: o.get(k) for k in ("computed_from", "base_computed_from", "reason")})
i = rows.get(idle)
if i is None or i.get("tip_sha") != idle_sha:
    print("control\tthe pass did not bring %s in at %s, so no unordered merge-request line is there to compare with" % (idle, idle_sha[:12])); raise SystemExit
if built(i):
    print("control\t%s, which nobody ordered, was built too (overlay %s): this listing cannot tell an order obeyed from a pass that builds every line" % (idle, seen(i))); raise SystemExit
f = rows.get(fresh)
if f is None:
    print("fail\tthe pass brought %s in but not %s" % (idle, fresh)); raise SystemExit
if f.get("tip_sha") != fresh_sha:
    print("fail\t%s is at %s, not at its head %s" % (fresh, str(f.get("tip_sha"))[:12], fresh_sha[:12])); raise SystemExit
if not built(f):
    print("fail\tthe pass brought %s in and left it unbuilt (overlay %s): the order Review placed before the line existed did not reach the pass, so the review asked again needs a second one" % (fresh, seen(f)))
    raise SystemExit
print("ok")' "$1" "$2" "$3" "$_FM_FRESH_LINE" "$_FM_IDLE_LINE" 2>/dev/null || printf 'control\tthe branch listing could not be read\n'
}

# `_fm_pass_verdict <HTTP code> <budget>` — "" when the pass answer on stdin ended well, else the
# sentence saying what it was.
_fm_pass_verdict() {
  python3 -c '
import json, sys
code, budget = sys.argv[1], sys.argv[2]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("the branch pass answered HTTP %s with something that is not a pass" % code); raise SystemExit
if not isinstance(d, dict) or "still_running" not in d:
    print("the branch pass answered HTTP %s: %s" % (code, json.dumps(d)[:300]))
elif d.get("still_running"):
    print("the branch pass (run %s) is still running after %s s" % (d.get("run_id") or "?", budget))
elif d.get("failed"):
    print("the branch pass (run %s) failed: %s" % (d.get("run_id") or "?", d.get("failure") or "no cause given"))' \
    "$1" "$2" 2>/dev/null || echo "the branch pass's answer could not be read"
}

# `_fm_run_verdict <M1> <F1>` — "ok" when the run on stdin COMPLETED on the fork's change, else
# what it was.
_fm_run_verdict() {
  python3 -c '
import json, sys
base, head = sys.argv[1], sys.argv[2]
try:
    d = json.load(sys.stdin)
except ValueError:
    print("the review run could not be read"); raise SystemExit
state = d.get("state") or "unanswered"
if state == "RUNNING":
    print("the review is still running after SMOKE_FORK_MR_REVIEW_BUDGET"); raise SystemExit
if state != "COMPLETED":
    print("the review ended %s: %s" % (state, d.get("failure_reason") or "no cause given")); raise SystemExit
cov = (d.get("result") or {}).get("coverage") or {}
wrong = []
if cov.get("reviewed_sha") != head:
    wrong.append("it reviewed %s, not the fork head %s" % (str(cov.get("reviewed_sha"))[:12] or "nothing", head[:12]))
if cov.get("reviewed_from_sha") != base:
    wrong.append("from %s, not from where the fork left main (%s)" % (str(cov.get("reviewed_from_sha"))[:12] or "nowhere", base[:12]))
if cov.get("selected") != 1:
    wrong.append("over %r file(s), where the fork changed one" % cov.get("selected"))
if cov.get("failed"):
    wrong.append("%s unit(s) failed: %s" % (cov.get("failed"), cov.get("reasons") or {}))
print("; ".join(wrong) if wrong else "ok")' "$1" "$2" 2>/dev/null || echo "the review run could not be read"
}

# Asks for a branch pass and follows the run it is handed, as the page does (ADR-168): "" when
# the pass ended well, else the sentence saying what it was.
_fm_pass() {
  local answer="" run="" named="" still="" budget="${SMOKE_FORK_MR_PASS_BUDGET:-600}" deadline=""
  deadline=$(( $(date +%s) + budget ))
  while :; do
    if [ -n "$run" ]; then
      answer=$(_fm_api POST "/api/v1/projects/$project_id/branches/sync" "{\"follow_run_id\":\"$run\"}")
    else
      answer=$(_fm_api POST "/api/v1/projects/$project_id/branches/sync")
    fi
    # Parsed into variables, and only then tested: no pipeline decides anything in this
    # function, whose leg also removes its own scratch (test_a_pipeline_never_gates_destruction).
    named=$(printf '%s' "${answer%$'\n'*}" | _fm_json "d.get('run_id') or ''")
    still=$(printf '%s' "${answer%$'\n'*}" | _fm_json "'yes' if d.get('still_running') else 'no'")
    if [ -n "$named" ]; then run="$named"; fi
    if [ "$still" != "yes" ]; then
      break
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then break; fi
    sleep "${SMOKE_POLL_INTERVAL:-5}"
  done
  printf '%s' "${answer%$'\n'*}" | _fm_pass_verdict "${answer##*$'\n'}" "$budget"
}
# `_fm_review <line>` — the review handle for the line: "run id<US>not_started<US>sentence",
# separated by the unit separator (0x1f) rather than a tab: bash folds runs of a WHITESPACE
# separator, so an empty run id before a tab would hand its place to the refusal.
_fm_review() {
  local encoded="" answer=""
  encoded=$(python3 -c 'import sys, urllib.parse; print("/".join(urllib.parse.quote(s, safe="") for s in sys.argv[1].split("/")))' "$1")
  answer=$(_fm_api POST "/api/v1/projects/$project_id/repos/$repo_id/branches/$encoded/review-branch" '{}')
  printf '%s' "${answer%$'\n'*}" | _fm_json \
    "(d.get('run_id') or '') + chr(31) + (d.get('not_started') or '') + chr(31) + (d.get('unavailable_reason') or '').replace(chr(10), ' ')[:300]"
}
# `_fm_wait_run <run id>` — polls the run until it names a state other than RUNNING or the
# budget runs out; prints the last answer. An empty read is not an answer.
_fm_wait_run() {
  local answer="" seen="" deadline=""
  deadline=$(( $(date +%s) + ${SMOKE_FORK_MR_REVIEW_BUDGET:-900} ))
  while :; do
    answer=$(_fm_api GET "/api/v1/projects/$project_id/review-runs/$1")
    seen=$(printf '%s' "${answer%$'\n'*}" | _fm_json "d.get('state') or ''")
    if [ -n "$seen" ] && [ "$seen" != "RUNNING" ]; then break; fi
    if [ "$(date +%s)" -ge "$deadline" ]; then break; fi
    sleep "${SMOKE_POLL_INTERVAL:-5}"
  done
  printf '%s' "${answer%$'\n'*}"
}
# `_fm_state_of <line>` — the line's stored review state, judged by `_fm_state`.
_fm_state_of() {
  local encoded="" answer=""
  encoded=$(python3 -c 'import sys, urllib.parse; print("/".join(urllib.parse.quote(s, safe="") for s in sys.argv[1].split("/")))' "$1")
  answer=$(_fm_api GET "/api/v1/projects/$project_id/repos/$repo_id/branches/$encoded/review-state")
  printf '%s' "${answer%$'\n'*}" | _fm_state "${answer##*$'\n'}"
}
# `_fm_request_of <line>` — the person's request for the line, judged by `_fm_request`.
_fm_request_of() {
  local encoded="" answer=""
  encoded=$(python3 -c 'import sys, urllib.parse; print("/".join(urllib.parse.quote(s, safe="") for s in sys.argv[1].split("/")))' "$1")
  answer=$(_fm_api GET "/api/v1/projects/$project_id/repos/$repo_id/branches/$encoded/review-state")
  printf '%s' "${answer%$'\n'*}" | _fm_request "${answer##*$'\n'}"
}
# requested-review-starts-by-itself (ADR-184): nobody asks for !3 again. The one pass built its
# line; a tick of the MR sweep — its schedule triggered, as the schedule itself would — must
# serve the request the press left: start the review and close the request with the run.
_fm_served_by_the_sweep() {
  local before="" trigger="" seen="" idle="" deadline=""
  before=$(_fm_request_of "$_FM_FRESH_LINE")
  case "$before" in
    open*|dispatched*) : ;;
    *)
      warn "fork-mr[requested-review-starts-by-itself] NOT verified" \
        "no request of $_FM_FRESH_LINE was there to serve (${before//$'\t'/: }) — see fork-mr[request-outlives-the-page]"
      return 0 ;;
  esac
  if ! declare -F _mr_sweep_trigger >/dev/null; then
    warn "fork-mr[requested-review-starts-by-itself] NOT verified" \
      "_mr_sweep_trigger (mr-sweep-leg.sh) is not loaded, so the sweep's tick could not be asked for"
    return 0
  fi
  trigger=$(_mr_sweep_trigger)
  if [ "$trigger" != "triggered" ]; then
    warn "fork-mr[requested-review-starts-by-itself] NOT verified" \
      "the sweep's tick was not asked for: $trigger"
    return 0
  fi
  # The poll ends on the request leaving "open" or on the budget, never on anything else: a
  # poll whose break names a failure state reads that failure as the end of waiting.
  deadline=$(( $(date +%s) + ${SMOKE_FORK_MR_SWEEP_BUDGET:-180} ))
  while :; do
    seen=$(_fm_request_of "$_FM_FRESH_LINE")
    case "$seen" in open*) : ;; *) break ;; esac
    if [ "$(date +%s)" -ge "$deadline" ]; then break; fi
    sleep "${SMOKE_POLL_INTERVAL:-5}"
  done
  idle=$(_fm_request_of "$_FM_IDLE_LINE")
  case "$seen" in
    dispatched$'\t'?*)
      if [ "$idle" = "none" ]; then
        c green "  PASS  fork-mr[requested-review-starts-by-itself] — the sweep served $FM_SIGIL$_FM_FRESH_IID's request with run ${seen#*$'\t'}, nobody asking again; $FM_SIGIL$_FM_IDLE_IID, never asked, has none"
        PASS=$((PASS + 1))
      else
        warn "fork-mr[requested-review-starts-by-itself] NOT verified" \
          "the control failed: $FM_SIGIL$_FM_IDLE_IID, asked about by nobody, answered '${idle//$'\t'/: }', not 'no request'"
      fi ;;
    *)
      _fm_fail "fork-mr[requested-review-starts-by-itself]" \
        "after the sweep's tick the request of $_FM_FRESH_LINE is '${seen//$'\t'/: }', not dispatched — nothing started the review it asked for" ;;
  esac
}

_fm_fail() { # marker-or-subject, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# listed-on-its-line: what the Review page reads. Judged before the analysis the road needs.
fork_mr_listed() {
  local out="" verdict=""
  out=$(_fm_api GET "$FM_LISTING")
  verdict=$(printf '%s' "${out%$'\n'*}" | _fm_listed "${out##*$'\n'}" "$sha_f1")
  case "$verdict" in
    ok)
      c green "  PASS  fork-mr[listed-on-its-line] — $FM_SIGIL$_FM_IID from a fork is listed on $_FM_LINE"
      PASS=$((PASS + 1)) ;;
    fail*)
      _fm_fail "fork-mr[listed-on-its-line]" "${verdict#*$'\t'}" ;;
    *)
      _fm_fail "fork-mr[listed-on-its-line]" "the $FM_FORGE's open merge requests did not reach the gateway: ${verdict#*$'\t'}" ;;
  esac
  return 0
}

# The road after the project is analysed: mirrored-on-its-line, review-knows-the-line,
# unread-is-not-reviewed, request-outlives-the-page, opened-since-built-in-one-pass,
# requested-review-starts-by-itself and reviewed-on-the-fork-head.
fork_mr_road() {
  local out="" verdict="" control="" subject="" handle="" run_id="" status="" why="" what=""
  local repo_id="" fresh_run="" fresh_status="" fresh_why="" fm_open_why=""
  # ---- 9. mirrored-on-its-line: a branch pass brings the fork's head in -------------------
  why=$(_fm_pass)
  if [ -n "$why" ]; then
    _fm_fail "fork-mr: the branch pass" "$why"
    c yellow "        mirrored-on-its-line, review-knows-the-line, unread-is-not-reviewed, request-outlives-the-page, opened-since-built-in-one-pass, requested-review-starts-by-itself and reviewed-on-the-fork-head were not evaluated"
    return 0
  fi
  out=$(_fm_api GET "/api/v1/projects/$project_id/branches")
  verdict=$(printf '%s' "${out%$'\n'*}" | _fm_mirrored "${out##*$'\n'}" "$sha_m2" "$sha_f1")
  case "$verdict" in
    ok*)
      repo_id="${verdict#*$'\t'}"
      c green "  PASS  fork-mr[mirrored-on-its-line] — $_FM_LINE is at the fork head ${sha_f1:0:12}, recorded from main"
      PASS=$((PASS + 1)) ;;
    fail*)
      _fm_fail "fork-mr[mirrored-on-its-line]" "${verdict#*$'\t'}" ;;
    *)
      warn "fork-mr[mirrored-on-its-line] NOT verified" \
        "the control failed — ${verdict#*$'\t'} — so 'not there' cannot be read as an answer" ;;
  esac
  if [ -z "$repo_id" ]; then
    # The review road is addressed by repository, and the only place this leg learns its id is
    # the listing that just failed: any row of it names the one repository the project has.
    repo_id=$(printf '%s' "${out%$'\n'*}" | _fm_json \
      "next((r['repo_id'] for r in d.get('branches') or [] if isinstance(r, dict) and r.get('repo_id')), '')")
  fi
  if [ -z "$repo_id" ]; then
    warn "fork-mr[review-knows-the-line], [unread-is-not-reviewed], [request-outlives-the-page], [opened-since-built-in-one-pass], [requested-review-starts-by-itself] and [reviewed-on-the-fork-head] NOT verified" \
      "the branch listing named no repository to address a review to"
    return 0
  fi

  # ---- 10. review-knows-the-line ------------------------------------------------------------
  control=$(_fm_review "$_FM_GHOST")
  IFS=$'\x1f' read -r run_id status why <<<"$control"
  control="${run_id}:${status}"
  subject=$(_fm_review "$_FM_LINE")
  IFS=$'\x1f' read -r run_id status why <<<"$subject"
  if [ "$control" != ":LINE_UNKNOWN" ]; then
    warn "fork-mr[review-knows-the-line] NOT verified" \
      "the control failed: a line nobody opened ($_FM_GHOST) answered '$control', not ':LINE_UNKNOWN'"
  elif [ -n "$run_id" ] || [ "$status" = "LINE_NOT_ANALYSED" ]; then
    if [ -n "$run_id" ]; then what="started run $run_id"; else what="ordered its analysis"; fi
    c green "  PASS  fork-mr[review-knows-the-line] — Review on $_FM_LINE $what"
    PASS=$((PASS + 1))
  else
    _fm_fail "fork-mr[review-knows-the-line]" \
      "Review on $_FM_LINE answered ${status:-nothing}${why:+: $why}"
    c yellow "        unread-is-not-reviewed, request-outlives-the-page, opened-since-built-in-one-pass, requested-review-starts-by-itself and reviewed-on-the-fork-head were not evaluated"
    return 0
  fi

  # ---- 11. a merge request opened since the last pass ----------------------------------------
  # The forge now lists the fresh and the idle merge request beside the first — what keycloak's
  # #53273 looked like to Council on 2026-09-28, opened a minute after the hourly pass had listed
  # the forge. No pass has read them.
  if ! _fm_open_since; then
    warn "fork-mr[unread-is-not-reviewed], [request-outlives-the-page], [opened-since-built-in-one-pass], [requested-review-starts-by-itself] and [reviewed-on-the-fork-head] NOT verified" \
      "the $FM_FORGE did not come back listing $FM_SIGIL$_FM_FRESH_IID and $FM_SIGIL$_FM_IDLE_IID: ${fm_open_why:-no reason given}"
    return 0
  fi

  # unread-is-not-reviewed. The control is a branch nobody has, which must still read unavailable:
  # without it, "never reviewed" here could be a reader that stopped saying unavailable at all.
  control=$(_fm_state_of "smoke/no-such-branch-$run_tag")
  subject=$(_fm_state_of "$_FM_FRESH_LINE")
  case "$control" in
    unavailable*)
      if [ "$subject" = "never" ]; then
        c green "  PASS  fork-mr[unread-is-not-reviewed] — $FM_SIGIL$_FM_FRESH_IID, read by no pass yet, reads as never reviewed"
        PASS=$((PASS + 1))
      else
        _fm_fail "fork-mr[unread-is-not-reviewed]" \
          "the review state of $_FM_FRESH_LINE, which no pass has read yet, answered ${subject%%$'\t'*}: ${subject#*$'\t'}"
      fi ;;
    *)
      warn "fork-mr[unread-is-not-reviewed] NOT verified" \
        "the control failed: a branch nobody has answered '${control//$'\t'/: }', not unavailable" ;;
  esac

  # opened-since-built-in-one-pass. Review is asked before any pass has read !3: it must answer
  # LINE_UNKNOWN and order the line anyway, and ONE pass must then bring it in AND build it.
  handle=$(_fm_review "$_FM_FRESH_LINE")
  IFS=$'\x1f' read -r fresh_run fresh_status fresh_why <<<"$handle"

  # request-outlives-the-page (ADR-184). The press was refused: it must be KEPT as this leg's
  # user's request, where the sweep serves it after the page is gone. The control is !4, asked
  # about by nobody: it must have no request, or "open" here could be a product that says
  # "requested" about every line.
  if [ -z "$fresh_run" ]; then
    control=$(_fm_request_of "$_FM_IDLE_LINE")
    subject=$(_fm_request_of "$_FM_FRESH_LINE")
    if [ "$control" = "none" ]; then
      if [ "$subject" = "open"$'\t'"$leg_user_id" ]; then
        c green "  PASS  fork-mr[request-outlives-the-page] — the refused Review on $FM_SIGIL$_FM_FRESH_IID is kept as this user's open request; $FM_SIGIL$_FM_IDLE_IID, never asked, has none"
        PASS=$((PASS + 1))
      else
        _fm_fail "fork-mr[request-outlives-the-page]" \
          "after Review on $_FM_FRESH_LINE was refused, its review state names '${subject//$'\t'/: }', not this user's open request — what the press asked for lives only in the page that pressed"
      fi
    else
      warn "fork-mr[request-outlives-the-page] NOT verified" \
        "the control failed: $FM_SIGIL$_FM_IDLE_IID, asked about by nobody, answered '${control//$'\t'/: }', not 'no request'"
    fi
  else
    warn "fork-mr[request-outlives-the-page] NOT verified" \
      "Review on $_FM_FRESH_LINE started run $fresh_run, so nothing was left to outlive the page"
  fi

  if [ -z "$fresh_run" ] && [ "$fresh_status" = "LINE_UNKNOWN" ]; then
    why=$(_fm_pass)
    if [ -n "$why" ]; then
      _fm_fail "fork-mr[opened-since-built-in-one-pass]" "the one pass after Review's order did not end well: $why"
      c yellow "        requested-review-starts-by-itself was not evaluated: it serves a request on a line this pass did not build"
    else
      out=$(_fm_api GET "/api/v1/projects/$project_id/branches")
      verdict=$(printf '%s' "${out%$'\n'*}" | _fm_built "${out##*$'\n'}" "$sha_f3" "$sha_f4")
      case "$verdict" in
        ok)
          c green "  PASS  fork-mr[opened-since-built-in-one-pass] — Review ordered $FM_SIGIL$_FM_FRESH_IID before the graph had it, and one pass brought $_FM_FRESH_LINE in built; $FM_SIGIL$_FM_IDLE_IID, ordered by nobody, stayed unbuilt"
          PASS=$((PASS + 1))
          _fm_served_by_the_sweep ;;
        fail*)
          _fm_fail "fork-mr[opened-since-built-in-one-pass]" "${verdict#*$'\t'}"
          c yellow "        requested-review-starts-by-itself was not evaluated: it serves a request on a line this pass did not build" ;;
        *)
          warn "fork-mr[opened-since-built-in-one-pass] NOT verified" \
            "the control failed — ${verdict#*$'\t'}"
          c yellow "        requested-review-starts-by-itself was not evaluated: it serves a request on a line this pass did not build" ;;
      esac
    fi
  elif [ -z "$fresh_run" ] && [ "$fresh_status" = "LINE_NOT_ANALYSED" ]; then
    # A pass this leg did not start — the stand's own schedule — read the forge first and brought
    # the line in, so there was no moment left in which the graph lacked it.
    warn "fork-mr[opened-since-built-in-one-pass] NOT verified" \
      "a pass this leg did not run brought $_FM_FRESH_LINE in before Review was asked, so ordering a line the graph lacks was not exercised"
    c yellow "        requested-review-starts-by-itself was not evaluated: it serves a request on a line this pass did not build"
  else
    _fm_fail "fork-mr[opened-since-built-in-one-pass]" \
      "Review on $_FM_FRESH_LINE, read by no pass yet, answered ${fresh_run:+run $fresh_run }${fresh_status:-nothing}${fresh_why:+: $fresh_why}"
    c yellow "        requested-review-starts-by-itself was not evaluated: it serves a request on a line this pass did not build"
  fi

  # ---- 12. reviewed-on-the-fork-head ---------------------------------------------------------
  if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
    c yellow "  SKIP  fork-mr[reviewed-on-the-fork-head] — section 15d found no host worker answering (HTTP ${HOST_JOB_STATUS:-none}):"
    c yellow "        that the review's clone fetches a fork's head by id and reviews it from the fork point is NOT verified"
    return 0
  fi
  if [ -z "$run_id" ]; then
    # Step 10 ORDERED the line's analysis, and the pass of step 11 ran after the order, so the
    # line is usually built already: ask again first, and run a pass only when it is still not —
    # what one press of Review does on the page (ADR-181, 2026-09-29).
    handle=$(_fm_review "$_FM_LINE")
    IFS=$'\x1f' read -r run_id status why <<<"$handle"
    if [ -z "$run_id" ] && [ "$status" = "LINE_NOT_ANALYSED" ]; then
      why=$(_fm_pass)
      if [ -n "$why" ]; then
        _fm_fail "fork-mr[reviewed-on-the-fork-head]" "the pass the review ordered did not end well: $why"
        return 0
      fi
      handle=$(_fm_review "$_FM_LINE")
      IFS=$'\x1f' read -r run_id status why <<<"$handle"
    fi
    if [ -z "$run_id" ]; then
      _fm_fail "fork-mr[reviewed-on-the-fork-head]" \
        "after the pass the review ordered, Review on $_FM_LINE still answered ${status:-nothing}${why:+: $why}"
      return 0
    fi
  fi
  verdict=$(_fm_wait_run "$run_id" | _fm_run_verdict "$sha_m1" "$sha_f1")
  if [ "$verdict" = "ok" ]; then
    c green "  PASS  fork-mr[reviewed-on-the-fork-head] — reviewed ${sha_m1:0:12}..${sha_f1:0:12}, the fork's one file"
    PASS=$((PASS + 1))
  else
    _fm_fail "fork-mr[reviewed-on-the-fork-head]" "run $run_id: $verdict"
  fi
  return 0
}
