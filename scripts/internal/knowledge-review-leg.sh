#!/usr/bin/env bash
# 16zf / 16zg — knowledge review: a new entry is compared with its neighbours, the code an entry was
# written on is kept, and the reader is told what review found — on its own line and on a line whose
# code differs (KC-2.20, KC-2.19, ADR-195; scenarios S-1 and S-4 of the KC-2 spec).
#
# Sourced by e2e-smoke.sh and never run alone. It reads BASE, smoke_curl, c, warn, the
# PASS/FAIL/WARN/ERRORS counters, section 15d's HOST_JOB_STATUS, and the lines project section 16h
# builds (REVIEW_LINES_PROJECT_ID, RV_PROJECT, RV_REPO, SMOKE_REVIEW_LINES_HOST_PATH). It presses
# the branch button through review-lines-leg.sh's own `_bp_press` / `_bp_ended_well` — one
# definition of "a pass ran to its end".
#
# ## What it does NOT do (read first)
#
# * **It does not see the vector index choose well.** B says in so many words that it replaces A, so
#   the index ranks A among B's nearest; that the index finds most replacements is not what this
#   shows — measured, it does not (ADR-195, amendment KC-2.20).
# * **One of its claims is the model's.** `[superseded-carries-the-reviewer-s-words]` needs the reviewer
#   to say that B replaces A. It holds that the reviewer's words reach the reader, not what they say.
# * **It does not see the reviewer judge U well.** S-4 with a checked entry needs a verdict on U twice —
#   on main after main moved, and on the line cut from it — and either verdict is the model's; the leg
#   holds that each was asked, came and reached the reader on its own line, not what it said.
# * **Without a host worker there is no reviewer.** Section 15d says so and goes red itself; this
#   leg then holds R-KR-36 instead — the health page says review is not working and names why —
#   and declares the verdict half unverified.
#
# ## Why it is two calls
#
# An entry is compared with its neighbours only after it has been quiet for
# `claim_reviews.DEFAULT_QUIET_WINDOW` (ten minutes, R-KR-01/06). `knowledge_review_plant` writes
# right after 16h has built the lines project; `knowledge_review_leg` runs after 16n, so most of the
# window passes under other sections and the leg waits only for what is left.
#
# ## The road, as the product runs it
#
#   plant  schedules `claim-review-sweep` and `knowledge-review-dispatch` exist (R-KR-37)
#          one sweep opens the project's review: the old base is marked compared (KC-2.20)
#          A  — "items have no reorder point" (false about the fixture's code)
#          U  — "`total_on_hand` sums `on_hand`" (true on main)
#          B  — "items restock at their reorder point; this replaces A" (names A)
#          H  — "`total_on_hand` skips items with nothing on hand", written HELD by HK-D25's table with the
#               other line as its author's line (false on main, true on that line)
#          a line cut from main NOW with `total_on_hand` rewritten, and a branch pass: it completes
#            the entries' anchors and builds that line's overlay
#          a sweep keeps the code each entry was written on, raises no code task for a save, and
#            raises nothing for the other line: its `total_on_hand` differs from the code U was
#            written on, but no review checked U on any code (R-KR-30, KC-2.20)
#   check  the quiet window passes; a sweep compares the new entries with their neighbours and
#            raises the pair (S-1, R-KR-01); the dispatch schedule is triggered
#          a verdict for the pair on main, which applies itself: nobody applies a verdict (KR-32)
#          `context-for-path` — the hook's own road — on main and on the other line
#          S-4 with a checked entry (KC-2.27): main moves under U — a line inside `total_on_hand`
#            that changes its code and not its meaning, committed in the fixture's checkout — and the
#            project is analysed again the way 16h analysed it; a sweep raises a code task for U on
#            main; its verdict comes and applies itself, so U is checked on main's new code
#          a second line is cut from the NEW main with `total_on_hand` rewritten, a branch pass builds
#            its overlay, and a sweep raises a review of U there (`borrowed_code_differs`: the line
#            moved past the code U was checked on); its verdict comes, and a reader on that line is
#            told what the review there found — not main's verification
#
# Both schedules are triggered by `temporal schedule trigger --overlap-policy BufferOne` inside the
# stack's temporal container, as mr-sweep-leg.sh does: the road the product runs, never a
# hand-started workflow, and a trigger landing on a running tick is not dropped.
#
# ## What is asserted
#
#   knowledge-review[switched-on]           both schedules exist — knowledge review ships on (R-KR-37)
#   knowledge-review[entries-taken]         the four entries are written (201 each)
#   knowledge-review[other-line-built]      the line with other code has its overlay after the leg read on
#                                           it as its developer does and one more pass ran (KR-20)
#   knowledge-review[a-save-raises-no-code-check]
#                                           after the entries are anchored and swept, no code task was
#                                           raised for their line: a save is no reason (R-KR-01)
#   knowledge-review[a-save-queues-no-old-base]
#                                           nor did it queue them as the old base: main's commit is
#                                           older than the entries just written (KC-3.1, R-KR-01)
#   knowledge-review[unchecked-is-not-reviewed-on-other-code]
#                                           the same sweep raised no review for the other line: U was
#                                           checked on no code, so its code differing there is a label,
#                                           not a review (R-KR-30) — 2026-10-07 the stand raised 10 710
#                                           such reviews on 25 branches before this held
#   knowledge-review[pair-raised]           after the quiet window a sweep raises a pair task
#                                           (R-KR-01, R-KR-43)
#   knowledge-review[verdict-reached]       the pair has a verdict on main inside the budget (with a
#                                           host worker)
#   knowledge-review[short-call-answered]   that verdict says the SHORT CALL answered it — a pair
#                                           task is the short call's, and nothing comes after it
#                                           (KR-8, KR-65). A pair the queue closed at its lease because
#                                           review had already set A aside (R-KR-49: A's own code task
#                                           was answered "outdated" first) has no answer to read: a
#                                           WARN «NOT judged» naming the request, its cause and when
#   knowledge-review[says-why-it-waits]     without one: the project is `waiting_for_worker` and
#                                           names the cause (R-KR-36)
#   knowledge-review[applied-on-its-own]    every verdict the leg waited for stands in main's journal
#                                           as applied — none held: the leg's project names no second
#                                           opinion, and nothing applies a held verdict (KR-32)
#   knowledge-review[superseded-carries-the-reviewer-s-words]
#                                           reading inventory/models.py on main, B stands and A is
#                                           only what B superseded (S-1); both sides of the
#                                           supersession carry the reviewer's words (KR-41, KR-42).
#                                           Not judged, with the same WARN, when the pair was closed
#                                           at its lease that way: no supersession was asked about
#   knowledge-review[other-code-reader-is-not-told-verified]
#                                           reading reporting/service.py on the other line, U arrives
#                                           marked as checked on no code — never as verified
#   knowledge-review[main-moved-raises-a-code-task]
#                                           after main moved under U and was analysed again, a code task
#                                           stands for U that did not stand before the move (R-KR-02) —
#                                           read from the store, for whichever reason the sweep raised
#                                           it: a verdict recorded while that analysis was rewriting
#                                           the line is asked about again by the next sweep, and not
#                                           always as `code_changed` (KR-66) — no worker needed. With
#                                           a host worker, a code task of U's that stands before the
#                                           move is answered first, the same wait the pair's verdicts
#                                           get: taken only after the analysis, its verdict would be
#                                           about the moved code and leave nothing to raise (KR-65)
#   knowledge-review[a-code-task-waits-for-the-code-window]
#                                           the code task raised above is not due until a code window
#                                           after the commit that raised it (KR-6) — a day's series of
#                                           commits is one review of the last of them; read off the
#                                           request's own deadline, because the leg cannot wait six
#                                           hours and must not re-configure the stand to be quicker
#   knowledge-review[asking-lifts-the-code-wait]
#                                           and a person asking for that entry makes it due at once
#                                           (R-KR-53, invariant 6: a request is outside the budget AND
#                                           outside the wait)
#   knowledge-review[a-decision-is-not-re-reviewed]
#                                           with U's position on main a DECISION, the sweep raises no
#                                           code task for it and closes the standing one with its
#                                           cause (R-KR-58), and a reader of reporting/service.py is
#                                           told the code under the decision moved — never that
#                                           review found it holding
#   knowledge-review[old-base-queued]       the entries no review checked are queued as the old base
#                                           now that main's code is newer than them (KC-3.1, R-KR-07)
#                                           — counted as the growth since the writes, where the
#                                           marker above measured none, because the sweep that queues
#                                           them is this leg's own only when nothing moved main
#                                           earlier (see «Who else moves main» below) — no worker
#                                           needed
#   knowledge-review[a-measurement-is-asked-for]
#                                           a person asks for the running measurement now (R-KR-20,
#                                           R-KR-53): the answer and the health page agree on which set,
#                                           and the page says it is asked — no worker needed
#   knowledge-review[checked-on-main]       U's code task has a verdict on main, applied (with a host
#                                           worker)
#   knowledge-review[other-code-is-raised]  the line cut from the new main moved past the code U was
#                                           checked on, the leg read on it, and the sweep raised its review
#                                           there (R-KR-30, KR-20)
#   knowledge-review[other-code-is-reviewed]
#                                           that review's verdict came, and a reader of
#                                           reporting/service.py on the line gets U's position on THAT
#                                           line — never main's verification carried over
#   knowledge-review[a-verdict-is-carried]
#                                           main moves under U only in `carry_bait` — code U is bound to
#                                           and its verdict did not read — and the sweep carries U's
#                                           verdict to the new commit with no model (KR-12): a journal row
#                                           of tier carry, U verified on the new sha, no new answer to apply
#   knowledge-review[what-agents-read-goes-first]
#                                           main moves under U once more and its code task stands; U
#                                           delivered on the hook's own road and reported only by NAME
#                                           weighs nothing; reported WHOLE, it weighs its standing
#                                           request once the access aggregate is rolled up and the
#                                           sweep has read it; and the settings page counts it among
#                                           what waits, over the days the sweep was told (KR-9). The
#                                           ORDER that weight buys is read by no route — it is held by
#                                           TestWhatAgentsReadIsReviewedFirst on a real Neo4j; this
#                                           step holds that the weight the order reads reaches the
#                                           request on the road the product runs — and the same page
#                                           says what waits by kind, code tasks and pairs adding up to
#                                           what waits, read once with a pair standing and once with
#                                           U's code task standing, so that neither kind can pass as a
#                                           constant (KR-27) — no worker needed. With a pair standing
#                                           the page is read between two readings of the store, while
#                                           the pair's sweep runs, and held to the pairs both name; a
#                                           pair a dispatch answered before any such reading leaves
#                                           that half a WARN «NOT judged», neither green nor red (KR-66)
#   knowledge-review[code-tasks-answered-by-the-agent]
#                                           every code task is asked of the agent, never of the short
#                                           call (KR-65): the FIRST answer to E's code task says
#                                           `agent`, and so does the first answer to a code task of
#                                           A, B or U on main wherever there is one — a check
#                                           completed from git after it, or a later task, is not that
#                                           answer. It reads each entry's own rows of the journal, so
#                                           which tasks shared a run does not change what it judges
#   knowledge-review[a-held-entry-goes-to-its-author-s-line]
#                                           H, held (HK-D25), is answered «does not hold» on main and stays
#                                           held; the review then asks the line its author's checkouts
#                                           reported on, where H holds, and H stands there released — off
#                                           main, handed to a reader of reporting/service.py on that line
#                                           (HK-D25, second amendment). Both answers are the model's: the
#                                           fixture is plain on each line, and a red names the reviewer's
#                                           words. With a host worker
#
# ## Skips, and why none is the biased kind
#
# Every skip is a property of the gate's environment: no lines project (16h says why), no docker or
# no temporal container to trigger from (the sweep runs hourly — no gate waits that long), no
# host-side lines fixture to push the other line into (S-4 only), no host worker to answer (S-4 with a
# checked entry stops after its code task; 15d is red then). None of them correlates with the review
# road breaking. `SMOKE_KNOWLEDGE_REVIEW_LEG=0` switches the leg off by hand.
#
# One skip is a property of time: `other-code-reader-is-not-told-verified` asks its reader before the
# entries' quiet window passes, and when 16zg begins after that window the product may have rightly
# checked U already — then the unchecked reader has no subject, and the step says so instead of
# judging the right answer as a lie. A broken product cannot hide behind it: the skip needs an answer
# to U's code task in main's journal, and `verified_on_code` on that line stays red.
#
# ## Who else moves main
#
# This leg moves the fixture's main itself, so it is the last section to read the lines fixture:
# section 17 deletes the project next, and `run-tests.sh` builds the fixture anew for every run. It
# is NOT the first to move it. Section 16zd's outlives step commits on main before this leg runs
# (`review-range-leg.sh::_rr_move_base`, whenever 15d found a host worker), and the reason `old_base`
# reads the base line's TIP COMMIT TIME against the entry — not the entry's own code — so that
# commit, to a file of its own, already makes every entry here a candidate, and the pair's sweep
# queues them. No text is queued twice (`OLD_BASE_SCOPE_CYPHER`), so the growth across this leg's own
# sweep is then zero: `old-base-queued` therefore measures the growth since the writes. The gate of
# 2026-10-14 failed on exactly that, with nothing wrong in the product.
#
# ## TO SEE IT RED
#
#   AI_COUNCIL_CLAIM_REVIEW_SWEEP_ENABLED=false on the orchestrator
#                                     knowledge-review[switched-on]: "claim-review-sweep is not a
#                                     schedule of this install" — knowledge review is off
#   SMOKE_KNOWLEDGE_REVIEW_BUDGET=1   knowledge-review[verdict-reached], with the health row
#   SMOKE_KNOWLEDGE_REVIEW_QUIET=0    knowledge-review[pair-raised]: swept before the entries are
#                                     quiet, nothing is compared
#   SMOKE_KNOWLEDGE_REVIEW_ANALYSIS_BUDGET=1
#                                     knowledge-review[main-moved-raises-a-code-task]: "main did not
#                                     move under U: the analysis is RUNNING after 1 s — total_on_hand's
#                                     fingerprint on main: before the move …, after the analysis …; U's
#                                     requests: …; U's position on main: …; raised_by_reason …". Every
#                                     red of that marker carries those facts, read from the store before
#                                     section 17 deletes the project (KR-64)
#   SMOKE_KNOWLEDGE_REVIEW_HELD_LINE=smoke/nobody-codes-here
#                                     knowledge-review[a-held-entry-goes-to-its-author-s-line]: "… its
#                                     author's line was never answered" — H keeps a line nobody works on as
#                                     its author's, and the review rightly asks none
#
# Offline, every marker is reddened by
# tests/unit/test_release_gate/test_the_knowledge_review_leg_sees_a_verdict_that_never_reached_the_reader.py,
# and the held entry's by test_the_knowledge_review_leg_sees_a_held_entry_left_off_its_author_s_line.py.

KR_SWEEP_SCHEDULE="claim-review-sweep"
KR_DISPATCH_SCHEDULE="knowledge-review-dispatch"
KR_SWEEP_WORKFLOW="ClaimReviewSweepWorkflow"
#: The line whose code differs from main's: `total_on_hand` rewritten, committed now.
KR_OTHER_LINE="smoke/knowledge-review-other-code"
#: The line cut from main AFTER main moved and U was checked there (S-4 with a checked entry, KC-2.27).
KR_CHECKED_LINE="smoke/knowledge-review-checked-entry"
#: Seconds an entry must be quiet before review takes it — `claim_reviews.DEFAULT_QUIET_WINDOW`.
#: The offline test holds the two equal.
KR_QUIET_WINDOW_S=600
#: Seconds a CODE task waits after the commit that raised it — `claim_reviews.DEFAULT_CODE_QUIET_WINDOW`
#: (KR-6). The offline test holds the two equal. The leg cannot wait it out, and raising it on the
#: stand would put the gate on a configuration the product does not ship, so the two steps below read
#: the deadline the sweep WROTE instead of watching the clock pass it.
KR_CODE_QUIET_WINDOW_S=21600
#: How long a triggered sweep may take before the leg calls it late: the activity's own allowance
#: (`claim_review_sweep.CLAIM_REVIEW_SWEEP_BUDGET_S`) — a sweep inside it is not a failure. The first
#: sweep with detection 0 took ~6 minutes on the stand (2026-10-07), past the 300 s this was before.
#: The offline test holds the two equal.
KR_SWEEP_BUDGET_S=1800
#: The schedule that folds raw hook events into the access aggregate the queue's weights are read
#: from — `orchestrator_service.main.ROLLUP_KNOWLEDGE_ACCESS_SCHEDULE_ID`. The offline test holds the
#: two equal.
KR_ROLLUP_SCHEDULE="rollup-knowledge-access"
#: Seconds the leg waits for that fold to show a render report it posted.
KR_ROLLUP_BUDGET_S=300

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-mcp-lib.sh"


# What the plant hands the check. Empty project — nothing was planted; KR_PLANT_NOTE says why.
KR_PROJECT=""
KR_REPO=""
KR_PLANTED_AT=0
KR_PLANT_NOTE=""
KR_A=""
KR_B=""
KR_U=""
#: 1 once U's code task on main has an applied verdict (`checked-on-main`): what the carry step
#: needs — a code verdict that read something, on main's current code.
KR_U_CHECKED_ON_MAIN=0
#: The entry whose code task the leg makes sure is answered: its claim rests on a method its position
#: CALLS, which once made the short call hand it to the agent (KR-8). Since KR-65 the agent is asked
#: about every code task, and E is the one this leg is certain to raise (the old base's, once main
#: moves past the entries).
KR_E=""
#: "yes" when the other line's overlay is built; otherwise why S-4 is not asked.
KR_OTHER_LINE_BUILT=""
#: Why a write's tree reading was not taken ("" when every one was): without it the entry has no point
#: for ten minutes and a line cut from that commit is handed nothing (BR-3.1, defect 064ccd252).
KR_TREE_NOTE=""
#: How many entries stood queued as the old base at the moment the entries had just been written —
#: when main's code was still older than them, and `a-save-queues-no-old-base` holds there are none.
#: The old base is judged as the growth from THIS count, never from one taken later: by then another
#: section may have moved main (16zd) and a sweep may have queued them already, and no text is ever
#: queued twice (KC-3.1, `OLD_BASE_SCOPE_CYPHER`).
KR_OLD_BASE_AT_PLANT=0
#: What the last `_kr_sweep_watching` has to say: "" when its run completed.
KR_SWEEP_SAID=""
#: KR-27's half «with a pair» (KR-66): "judged" once the settings page was read between two readings
#: of the store that named the same pairs waiting, and what the store said when it could not be read.
KR_PAIR_MOMENT=""
KR_PAIR_UNREAD=""
#: How often `_kr_pair_moment` reads the page again when the store changed under it, per look.
KR_PAIR_REREADS=3
#: H — written HELD by HK-D25's table, keeping the other line as its author's line: false on main's
#: `total_on_hand`, true on the other line's. KR_H_NOTE says why it was not planted held ("" when it was);
#: KR_H_LINE is the author's line it keeps (`SMOKE_KNOWLEDGE_REVIEW_HELD_LINE` names another to see it red).
KR_H=""
KR_H_NOTE=""
KR_H_LINE=""
#: Why the queue closes a standing request about an entry review already set aside, at its lease
#: (R-KR-49) — `claim_reviews.CAUSE_DISMISSED`, held equal by the offline test.
KR_CAUSE_DISMISSED="review already marked this entry outdated or replaced on this line, and its text has not changed since — it is not reviewed again until it does (R-KR-49)"

_kr_pass() { # marker, sentence
  c green "  PASS  $1: $2"
  PASS=$((PASS + 1))
}

_kr_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# `_kr_py <python over d> [args…]` — reads JSON on stdin as `d` (None when it is not JSON; the
# text itself is `raw`) and prints what the code prints. Never fails.
_kr_py() {
  local code="$1"
  shift
  python3 -c '
import json, sys
raw = sys.stdin.read()
try:
    d = json.loads(raw or "null")
except ValueError:
    d = None
args = sys.argv[2:]
exec(sys.argv[1])' "$code" "$@" 2>/dev/null || true
}

# `_kr_temporal <args…>` — the stack's own temporal CLI, from inside its container. Sets
# KR_TEMPORAL_RC (127: there is no CLI to ask, and KR_TEMPORAL_SAYS says why) and KR_TEMPORAL_SAYS.
_kr_temporal() {
  local cid="" ip=""
  local -a cids=() ips=()
  KR_TEMPORAL_RC=127
  KR_TEMPORAL_SAYS=""
  if ! command -v docker >/dev/null 2>&1; then
    KR_TEMPORAL_SAYS="no docker on this host"
    return 0
  fi
  mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=temporal" 2>/dev/null || true)
  cid="${cids[0]:-}"
  if [ -z "$cid" ]; then
    KR_TEMPORAL_SAYS="no temporal container of this stack"
    return 0
  fi
  # 127.0.0.1 is refused inside that container; the CLI must dial the container's own address.
  read -r -a ips <<<"$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$cid" 2>/dev/null || true)"
  ip="${ips[0]:-}"
  if [ -z "$ip" ]; then
    KR_TEMPORAL_SAYS="the temporal container has no address"
    return 0
  fi
  KR_TEMPORAL_SAYS=$(docker exec "$cid" temporal --address "$ip:7233" \
    --namespace "${SMOKE_TEMPORAL_NAMESPACE:-ai-council}" "$@" 2>&1) && KR_TEMPORAL_RC=0 || KR_TEMPORAL_RC=$?
  return 0
}

# `_kr_trigger <schedule>` — prints "" when the schedule was triggered, else why not.
_kr_trigger() {
  _kr_temporal schedule trigger --schedule-id "$1" --overlap-policy BufferOne
  if [ "$KR_TEMPORAL_RC" = "0" ]; then
    return 0
  fi
  printf 'temporal did not trigger %s: %s' "$1" "${KR_TEMPORAL_SAYS:0:200}"
}

# `_kr_sweep_watching <watch>` — triggers the sweep and waits for a run that STARTED after the trigger
# to end; before each look at the run it calls <watch> — a function of this leg, or "" — which is how
# a step reads the store WHILE the sweep runs (KR-66). Sets KR_SWEEP_SAID: "" when a run completed,
# else what happened. A run started earlier does not count: it may have read the project before the
# entries existed. Never inside `$(…)`: what <watch> set would be lost with the subshell.
_kr_sweep_watching() {
  local watch="$1" since budget="${SMOKE_KNOWLEDGE_REVIEW_SWEEP_BUDGET:-$KR_SWEEP_BUDGET_S}" poll="${SMOKE_KNOWLEDGE_REVIEW_POLL:-5}"
  local deadline state
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  KR_SWEEP_SAID=$(_kr_trigger "$KR_SWEEP_SCHEDULE")
  [ -z "$KR_SWEEP_SAID" ] || return 0
  deadline=$(( $(date +%s) + budget ))
  while :; do
    [ -z "$watch" ] || "$watch"
    _kr_temporal workflow list -o json --limit 5 \
      --query "WorkflowType='$KR_SWEEP_WORKFLOW' AND StartTime >= '$since'"
    state=$(printf '%s' "$KR_TEMPORAL_SAYS" | _kr_py '
rows = d if isinstance(d, list) else []
statuses = [str(r.get("status") or "") for r in rows if isinstance(r, dict)]
if any(s.endswith("_COMPLETED") for s in statuses):
    print("completed")
elif any(s and not s.endswith("_RUNNING") for s in statuses):
    print("ended " + ", ".join(s.rsplit("_", 1)[-1].lower() for s in statuses))
elif statuses:
    print("running")
else:
    print("not started")')
    case "$state" in
      completed) return 0 ;;
      ended*)
        KR_SWEEP_SAID="the sweep started at or after $since ${state#ended }"
        return 0
        ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      KR_SWEEP_SAID="the sweep triggered at $since is ${state:-unreadable} after $budget s"
      return 0
    fi
    sleep "$poll"
  done
}

# `_kr_sweep` — `_kr_sweep_watching` with nothing to watch. Prints "" when a run completed, else what
# happened.
_kr_sweep() {
  _kr_sweep_watching ""
  printf '%s' "$KR_SWEEP_SAID"
}

# `_kr_health` — the project's row of the health page as JSON, "" when it has none.
_kr_health() {
  smoke_curl -s "$BASE/api/v1/admin/knowledge-review" 2>/dev/null | _kr_py '
rows = d.get("projects") if isinstance(d, dict) else None
row = next((r for r in rows or [] if isinstance(r, dict) and r.get("project_id") == args[0]), None)
print(json.dumps(row) if row else "")' "$1"
}

# `_kr_waiting <health row>` — how many reviews the project waits on or holds in a run; 0 for no
# row. Always a number: a blank in `[ "$n" -gt 0 ]` is an error, and inside `if` an error reads as
# "no".
_kr_waiting() {
  local n
  n=$(printf '%s' "$1" | _kr_py 'print(int((d or {}).get("waiting") or 0) + int((d or {}).get("leased") or 0))')
  case "$n" in
    ''|*[!0-9]*) printf '0' ;;
    *) printf '%s' "$n" ;;
  esac
}

# `_kr_raised <health row> <reason>` — how many requests the project raised for <reason> inside the
# health window (`raised_by_reason`, KC-2.20). Always a number.
_kr_raised() {
  local n
  n=$(printf '%s' "$1" | _kr_py 'print(int(((d or {}).get("raised_by_reason") or {}).get(args[0]) or 0))' "$2")
  case "$n" in
    ''|*[!0-9]*) printf '0' ;;
    *) printf '%s' "$n" ;;
  esac
}

# `_kr_write <project> <title> <content> <pattern>…` — sets KR_WROTE_CODE and KR_WROTE_FQN.
_kr_write() {
  local project="$1" title="$2" content="$3" body answer
  shift 3
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[1], "content": sys.argv[2], "format": "markdown",
                  "tags": ["smoke-knowledge-review"], "affected_patterns": sys.argv[3:]}))' \
    "$title" "$content" "$@")
  answer=$(smoke_curl -s -w '\n%{http_code}' -X POST -H "Content-Type: application/json" -d "$body" \
    "$BASE/api/v1/projects/$project/knowledge" 2>/dev/null || printf '\n000')
  KR_WROTE_CODE="${answer##*$'\n'}"
  KR_WROTE_FQN=$(printf '%s' "${answer%$'\n'*}" | _kr_py 'print((d or {}).get("fqn") or "")')
  _kr_tree_reading "$project" "$KR_WROTE_FQN"
}

# `_kr_tree_reading <project> <fqn>` — the writer's tree, as the `knowledge-tree` hook reports it after an
# agent's write: read, clean, standing on the fixture's HEAD (R-KR-55, BR-3.1). Without it a REST write
# gets its point only when `anchor_points.NO_READING_GRACE` has passed (ten minutes), and an anchor with
# no point is given to its own line only (ADR-233) — so a line cut from that very commit is handed
# nothing at all, which is the live red of 2026-12-09 (defect 064ccd252,
# `knowledge/note/aa982beb75524daaa5e3f9b77bac6cd6`). Sets KR_TREE_NOTE to why it was not taken, if it was.
_kr_tree_reading() {
  local project="$1" fqn="$2" head="" body="" code=""
  [ -n "$fqn" ] || return 0
  # No host side of the lines fixture: no line is cut either, so there is no commit to stand on.
  [ -n "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ] || return 0
  # `--verify`: a plain `rev-parse HEAD` prints the word back when it cannot resolve it, and that word
  # would travel to the server as a commit. `|| true` because the leg is sourced under `set -e` and a
  # failing substitution in an assignment would end the run instead of skipping the reading.
  head=$(git -C "$SMOKE_REVIEW_LINES_HOST_PATH" rev-parse --verify HEAD 2>/dev/null || true)
  if [ -z "$head" ]; then
    KR_TREE_NOTE="the fixture's HEAD could not be read, so no tree reading for ${fqn##*/} was sent"
    return 0
  fi
  body=$(python3 -c '
import json, sys
print(json.dumps({"fqns": [sys.argv[1]], "tree": {"state": "read", "head": sys.argv[2], "dirty": []}}))' \
    "$fqn" "$head")
  code=$(smoke_curl -s -o /dev/null -w '%{http_code}' -X POST -H "Content-Type: application/json" -d "$body" \
    "$BASE/api/v1/projects/$project/knowledge-tree" 2>/dev/null || printf '000')
  [ "$code" = "200" ] || KR_TREE_NOTE="the tree reading for ${fqn##*/} was not taken (HTTP $code)"
  return 0
}

# `_kr_write_held <project> <title> <content> <author line> <pattern>…` — a new entry written HELD by HK-D25's
# table, as mcp-server writes one for a session whose branch it did not measure while the person's checkouts
# report on <author line> (`unmeasured_write.placement_fields`): the hold kept only if the entry binds code.
# Through REST, whose writer-rule fields let a caller hold its OWN new entry; the road that MEASURES those
# fields is leg 16u's (cells 4 and 4d). Sets KR_H, and KR_H_NOTE to why it is not held ("" when it is).
_kr_write_held() {
  local project="$1" title="$2" content="$3" line="$4" body answer code
  shift 4
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[1], "content": sys.argv[2], "format": "markdown",
                  "tags": ["smoke-knowledge-review"], "affected_patterns": sys.argv[4:],
                  "line_unmeasured": "the smoke writes it as a session whose branch was not measured",
                  "held_reason": "the smoke holds it until its branch is established",
                  "hold_only_if_bound": True, "held_author_lines": [sys.argv[3]]}))' \
    "$title" "$content" "$line" "$@")
  answer=$(smoke_curl -s -w '\n%{http_code}' -X POST -H "Content-Type: application/json" -d "$body" \
    "$BASE/api/v1/projects/$project/knowledge" 2>/dev/null || printf '\n000')
  code="${answer##*$'\n'}"
  KR_H=$(printf '%s' "${answer%$'\n'*}" | _kr_py 'print((d or {}).get("fqn") or "")')
  KR_H_NOTE=$(printf '%s' "${answer%$'\n'*}" | _kr_py '
d = d if isinstance(d, dict) else {}
if not d.get("fqn"):
    print("H was not written: HTTP " + args[0] + " " + raw[:200])
elif not d.get("held_reason"):
    print("H was written NOT held although it binds code (" + raw[:200] + ") — HK-D25 holds it by the table")
elif args[1] not in (d.get("held_author_lines") or []):
    print("H is held without its author'"'"'s line " + args[1] + ": " + json.dumps(d.get("held_author_lines")))' \
    "$code" "$line")
}

# `_kr_entry <fqn>` — the entry as `GET …/knowledge/{fqn}` answers it, "" when it cannot be read.
_kr_entry() {
  smoke_curl -s "$BASE/api/v1/projects/$KR_PROJECT/knowledge/$1" 2>/dev/null || echo ""
}

# `_kr_read_on_new_line <project> <repo> <line> <deadline> <budget>` — a line just pushed, brought in and
# read on as its developer would (KR-20). Prints "" once a pass after the read has ended well, else why not.
#
# Why the read. The line was committed and only then pushed, so the branch sweep first sees it with its
# work on it and records that commit as its first tip: a line still at it is nobody's work, and no pass
# builds it (KR-19). Work on a line is a person on it — the read path stamps the reader (`reader_seen_at`)
# and orders the overlay. The leg reads through the hook's own road (`_kr_context_in`, `context-for-path`
# with `branch=`), and the product is not changed so that the gate passes. In order:
#   * the pass the caller pressed after the push has ended (followed to its end by `_bp_press`); if the
#     listing does not name the line yet, that pass joined one that listed the refs before the push, and
#     one more press brings the line in — a read on a line the graph does not hold stamps nothing;
#   * the read;
#   * one more pass, which plans after the read and builds what it ordered. The stamp and the order are
#     written by a task graph-service starts before it answers the read (`_order_overlay_for_reader`).
_kr_read_on_new_line() {
  local project="$1" repo="$2" line="$3" deadline="$4" budget="$5" answer said listed
  listed=$(_kr_line_built "$project" "$line")
  if [ "$listed" = "the listing does not name $line" ]; then
    answer=$(_bp_press "$project" "$deadline")
    said=$(_bp_ended_well "$answer" "$budget")
    if [ -n "$said" ]; then
      printf 'the pass that brings %s in did not end well: %s' "$line" "$said"
      return 0
    fi
  fi
  answer=$(_kr_context_in "$project" "$repo" "reporting/service.py" "$line")
  if [ "$(printf '%s' "$answer" | _kr_py 'print("yes" if isinstance(d, dict) and "knowledge" in d else "no")')" != "yes" ]; then
    printf 'the read on %s through the hook'"'"'s road was not answered with a context: %s' "$line" "${answer:0:200}"
    return 0
  fi
  answer=$(_bp_press "$project" "$deadline")
  said=$(_bp_ended_well "$answer" "$budget")
  [ -z "$said" ] || printf 'the pass after the read on %s did not end well: %s' "$line" "$said"
}

# `_kr_push <host dir> [line]` — a line (the other line by default), committed NOW on top of `main`
# with `total_on_hand` rewritten, without touching the fixture's checkout (a temporary index,
# `commit-tree`, `update-ref` — the plumbing `_bp_push` uses). Prints "" on success, else what git said.
_kr_push() {
  local host="$1" line="${2:-$KR_OTHER_LINE}" scratch out rc had_errexit=0
  case $- in *e*) had_errexit=1 ;; esac
  scratch=$(mktemp -d)
  # Plainly, never as a condition: bash suspends `set -e` inside one.
  set +e
  out=$( (
    set -e
    export GIT_INDEX_FILE="$scratch/index"
    git -C "$host" read-tree main
    git -C "$host" show main:reporting/service.py > "$scratch/service.py"
    python3 - "$scratch/service.py" <<'PY'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
old = "    return sum(item.on_hand for item in items)\n"
if old not in text:
    sys.exit("main's total_on_hand is not the one this leg rewrites")
open(path, "w", encoding="utf-8").write(text.replace(
    old, "    return sum(item.on_hand for item in items if item.on_hand > 0)\n"))
PY
    blob=$(git -C "$host" hash-object -w "$scratch/service.py")
    git -C "$host" update-index --cacheinfo "100644,$blob,reporting/service.py"
    tree=$(git -C "$host" write-tree)
    # Committed now: inside the activity window. The commit is the line's first recorded tip, so the pass
    # builds its overlay only once somebody reads on it (`_kr_read_on_new_line`, KR-20).
    commit=$(git -C "$host" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" \
      commit-tree "$tree" -p main -m "total_on_hand skips items with nothing on hand")
    git -C "$host" update-ref "refs/heads/$line" "$commit"
  ) 2>&1 )
  rc=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  rm -rf "$scratch"
  [ "$rc" = "0" ] || printf '%s' "${out:-git exited $rc}"
}

# `_kr_move_main <host dir>` — main moves under U: a line inside `total_on_hand` that changes its code
# and not its meaning, committed in the fixture's CHECKOUT — an analysis of a local project reads the
# working tree, so a ref moved alone would be analysed as the old code. Prints "" on success, else why.
_kr_move_main() {
  local host="$1" out rc had_errexit=0
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( (
    set -e
    [ "$(git -C "$host" symbolic-ref --short HEAD)" = "main" ] || { echo "the fixture's checkout is not on main"; exit 1; }
    python3 - "$host/reporting/service.py" <<'PY'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
anchor = "    return sum(item.on_hand for item in items)\n"
if anchor not in text:
    sys.exit("main's total_on_hand is not the one this leg moves")
open(path, "w", encoding="utf-8").write(text.replace(
    anchor, "    # Every item counts, whatever its stock: the same sum, said once more.\n" + anchor, 1))
PY
    git -C "$host" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" \
      commit -q -am "total_on_hand says what it counts"
  ) 2>&1 )
  rc=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  [ "$rc" = "0" ] || printf '%s' "${out:-git exited $rc}"
}

# `_kr_move_main_away <host dir>` — a commit on the fixture's `main` that changes `carry_bait` in
# reporting/service.py: code U is bound to and no entry's text names, so U's verdict did not read it
# (KR-12). Prints "" on success, else what failed.
_kr_move_main_away() {
  local host="$1" out rc had_errexit=0
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( (
    set -e
    [ "$(git -C "$host" symbolic-ref --short HEAD)" = "main" ] || { echo "the fixture's checkout is not on main"; exit 1; }
    python3 - "$host/reporting/service.py" <<'PY'
import sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
anchor = "    return len(items)\n"
if anchor not in text:
    sys.exit("main's carry_bait is not the one this leg moves")
open(path, "w", encoding="utf-8").write(text.replace(
    anchor, "    # Counts the items, not their stock.\n" + anchor, 1))
PY
    git -C "$host" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" \
      commit -q -am "carry_bait says what it counts"
  ) 2>&1 )
  rc=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  [ "$rc" = "0" ] || printf '%s' "${out:-git exited $rc}"
}

# `_kr_analyse <project>` — analyses the project again the way 16h analysed it, and waits for the
# job to end. Prints "" when it completed, else what it did.
_kr_analyse() {
  local body job reply status="" deadline budget="${SMOKE_KNOWLEDGE_REVIEW_ANALYSIS_BUDGET:-600}"
  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/analysis" \
    -d "{\"project_id\":\"$1\"}" 2>/dev/null || echo "")
  job=$(printf '%s' "$body" | _kr_py 'print((d or {}).get("job_id") or "")')
  if [ -z "$job" ]; then
    printf 'the analysis did not start: %s' "${body:0:200}"
    return 0
  fi
  deadline=$(( $(date +%s) + budget ))
  while :; do
    reply=$(smoke_curl -s "$BASE/api/v1/analysis/$job" 2>/dev/null || echo "")
    status=$(printf '%s' "$reply" | _kr_py 'print(str((d or {}).get("status") or "").upper())')
    case "$status" in
      COMPLETED) return 0 ;;
      FAILED|CANCELLED)
        printf 'the analysis ended %s: %s' "$status" "$(printf '%s' "$reply" | _kr_py 'print(str((d or {}).get("error_message") or "")[:200])')"
        return 0
        ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      printf 'the analysis is %s after %s s' "${status:-unreadable}" "$budget"
      return 0
    fi
    sleep "${SMOKE_KNOWLEDGE_REVIEW_POLL:-5}"
  done
}

# `_kr_line_built <project> [line]` — "yes" when the listing shows the line (the other line by
# default) with its overlay built, otherwise what it shows of it.
_kr_line_built() {
  smoke_curl -s "$BASE/api/v1/projects/$1/branches" 2>/dev/null | _kr_py '
rows = d.get("branches") if isinstance(d, dict) else d
row = next((r for r in rows or [] if isinstance(r, dict) and r.get("name") == args[0]), None)
if row is None:
    print("the listing does not name " + args[0])
elif (row.get("overlay") or {}).get("computed_from"):
    print("yes")
else:
    print(args[0] + " is listed with no overlay built")' "${2:-$KR_OTHER_LINE}"
}

# Never returns non-zero, like every leg here.
knowledge_review_plant() {
  local project="${1:-}" repo="${2:-}" said="" missing="" answer="" verdict="" budget="" deadline=0
  local row="" title_a="" title_b="" title_u="" title_e="" stamp="" built=""
  KR_PROJECT=""
  KR_PLANT_NOTE=""
  KR_OTHER_LINE_BUILT=""
  KR_H=""
  KR_H_NOTE=""
  if [ "${SMOKE_KNOWLEDGE_REVIEW_LEG:-1}" = "0" ]; then
    KR_PLANT_NOTE="the leg is switched off (SMOKE_KNOWLEDGE_REVIEW_LEG=0)"
    c yellow "  SKIP  knowledge-review leg (SMOKE_KNOWLEDGE_REVIEW_LEG=0) — that a verdict reaches the reader is NOT verified on this run"
    return 0
  fi
  if [ -z "$project" ] || [ -z "$repo" ]; then
    KR_PLANT_NOTE="16h built no lines project for review to read lines of (its own SKIP says why)"
    c yellow "  SKIP  knowledge-review: $KR_PLANT_NOTE"
    return 0
  fi

  _kr_temporal schedule list -o json
  if [ "$KR_TEMPORAL_RC" = "127" ]; then
    KR_PLANT_NOTE="$KR_TEMPORAL_SAYS"
    warn "knowledge-review NOT checked: $KR_TEMPORAL_SAYS" \
      "the sweep runs hourly and this gate cannot trigger it; no verdict was asked for"
    return 0
  fi
  missing=$(printf '%s' "$KR_TEMPORAL_SAYS" | _kr_py '
ids = {str(r.get("scheduleId") or "") for r in d or [] if isinstance(r, dict)} if isinstance(d, list) else None
if ids is None:
    print("the schedule list could not be read: " + raw[:100])
else:
    print(", ".join(s for s in args if s not in ids))' "$KR_SWEEP_SCHEDULE" "$KR_DISPATCH_SCHEDULE")
  if [ "$KR_TEMPORAL_RC" != "0" ] || [ -n "$missing" ]; then
    _kr_fail "knowledge-review[switched-on]" \
      "${missing:-the schedules could not be listed: ${KR_TEMPORAL_SAYS:0:200}} — not a schedule of this install, so knowledge review is off (R-KR-37)"
    KR_PLANT_NOTE="knowledge review is not switched on"
    return 0
  fi
  _kr_pass "knowledge-review[switched-on]" "$KR_SWEEP_SCHEDULE and $KR_DISPATCH_SCHEDULE are schedules of this install"

  # The epoch first: an entry saved before the project's first sweep is the old base, not new work.
  said=$(_kr_sweep)
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[a-save-raises-no-code-check]" "the sweep that opens the project's review did not finish: $said"
    KR_PLANT_NOTE="the project's review never opened"
    return 0
  fi

  stamp="$$-$(date +%s)"
  title_a="Smoke knowledge review A $stamp: items have no reorder point"
  title_u="Smoke knowledge review U $stamp: total_on_hand sums the stock on hand"
  title_b="Smoke knowledge review B $stamp: items restock at their reorder point"
  title_e="Smoke knowledge review E $stamp: restock_report lists what the method it calls decides"
  _kr_write "$project" "$title_a" \
    "Inventory items carry no reorder point: \`Item\` in inventory/models.py holds only a SKU and a count on hand, so nothing in the code can tell which items need restocking." \
    "needs_restock" "inventory/models.py"
  KR_A="$KR_WROTE_FQN"
  answer="A: HTTP $KR_WROTE_CODE"
  _kr_write "$project" "$title_u" \
    "\`total_on_hand\` in reporting/service.py returns the sum of \`on_hand\` over every item it is given." \
    "total_on_hand" "carry_bait"
  KR_U="$KR_WROTE_FQN"
  answer="$answer, U: HTTP $KR_WROTE_CODE"
  _kr_write "$project" "$title_b" \
    "This entry replaces «$title_a» ($KR_A), which said items had no reorder point; that conclusion is withdrawn. Each \`Item\` in inventory/models.py carries \`reorder_at\`, and \`Item.needs_restock\` is true when \`on_hand\` is at or below it." \
    "needs_restock" "inventory/models.py"
  KR_B="$KR_WROTE_FQN"
  answer="$answer, B: HTTP $KR_WROTE_CODE"
  # E's claim is the comparison inside the method `restock_report` calls, in another module: the entry
  # once written so the short call had to hand it to the agent (KR-8). Its code task is the old base's,
  # raised once main moves past the entries, and `code-tasks-answered-by-the-agent` reads its answer.
  _kr_write "$project" "$title_e" \
    "\`restock_report\` in reporting/service.py returns an item's SKU exactly when that item's stock on hand has fallen to or below its reorder point; the report's meaning is that comparison, which is not written in the report but in the method it calls on each item." \
    "restock_report" "reporting/service.py"
  KR_E="$KR_WROTE_FQN"
  answer="$answer, E: HTTP $KR_WROTE_CODE"
  # H — held by HK-D25's table, the other line kept as its author's: what it says is false on main and
  # true on the other line once `_kr_push` below rewrites `total_on_hand` there. Written BEFORE that line's
  # commit, so the line's code is not older than it (R-KR-01). `_kr_held_on_the_author_line` judges it.
  KR_H_LINE="${SMOKE_KNOWLEDGE_REVIEW_HELD_LINE:-$KR_OTHER_LINE}"
  _kr_write_held "$project" "Smoke knowledge review H $stamp: total_on_hand skips items with nothing on hand" \
    "\`total_on_hand\` in reporting/service.py leaves out every item with nothing on hand: it sums \`on_hand\` only over the items whose \`on_hand\` is above zero." \
    "$KR_H_LINE" "total_on_hand" "reporting/service.py"
  # git keeps a commit's time in whole seconds: the line's commit, made within the second H was written,
  # would read as older than H, and H would wait on that line for good (R-KR-01).
  sleep 1
  if [ -z "$KR_A" ] || [ -z "$KR_U" ] || [ -z "$KR_B" ] || [ -z "$KR_E" ]; then
    _kr_fail "knowledge-review[entries-taken]" "not every entry was written ($answer)"
    KR_PLANT_NOTE="the entries were not written"
    return 0
  fi
  _kr_pass "knowledge-review[entries-taken]" "four entries written ($answer)"
  # A reading the stand refused is said here, not discovered later as a reader that got nothing: the
  # entry then has no point for ten minutes and no descendant line sees it (BR-3.1).
  [ -z "$KR_TREE_NOTE" ] || warn "knowledge-review: ${KR_TREE_NOTE}" \
    "an entry with no tree reading has no point for ten minutes, and a line cut from its commit is handed nothing — the reader on the other line is red for that, not the product"
  # The next whole second: `date +%s` drops the fraction, and a floor would let the window end early.
  KR_PLANTED_AT=$(( $(date +%s) + 1 ))

  # The other line, then one pass: it completes the entries' anchors and records the line. Then the leg reads
  # on the line as its developer does, and one more pass builds its overlay (`_kr_read_on_new_line`, KR-20).
  if [ -z "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ]; then
    KR_OTHER_LINE_BUILT="SMOKE_REVIEW_LINES_HOST_PATH is unset: no host side of the lines fixture to cut the line in"
  else
    said=$(_kr_push "$SMOKE_REVIEW_LINES_HOST_PATH")
    [ -z "$said" ] || KR_OTHER_LINE_BUILT="the line could not be cut: ${said:0:200}"
  fi
  budget="${SMOKE_BRANCH_PASS_BUDGET:-300}"
  deadline=$(( $(date +%s) + budget ))
  answer=$(_bp_press "$project" "$deadline")
  verdict=$(_bp_ended_well "$answer" "$budget")
  if [ -n "$verdict" ]; then
    _kr_fail "knowledge-review[a-save-raises-no-code-check]" "the branch pass that anchors the entries did not end well: $verdict"
    KR_PLANT_NOTE="the entries were never anchored"
    return 0
  fi
  if [ -z "$KR_OTHER_LINE_BUILT" ]; then
    said=$(_kr_read_on_new_line "$project" "$repo" "$KR_OTHER_LINE" "$deadline" "$budget")
    if [ -n "$said" ]; then
      _kr_fail "knowledge-review[other-line-built]" "$said"
      KR_OTHER_LINE_BUILT="its overlay was not built: $said"
    fi
  fi
  if [ -z "$KR_OTHER_LINE_BUILT" ]; then
    # The overlay is built by the work the pass orders, which ends after the pass does.
    while :; do
      built=$(_kr_line_built "$project")
      [ "$built" != "yes" ] || break
      [ "$(date +%s)" -lt "$deadline" ] || break
      sleep "${SMOKE_KNOWLEDGE_REVIEW_POLL:-5}"
    done
    if [ "$built" = "yes" ]; then
      KR_OTHER_LINE_BUILT="yes"
      _kr_pass "knowledge-review[other-line-built]" "$KR_OTHER_LINE has its overlay — a reader there reads other code"
    else
      _kr_fail "knowledge-review[other-line-built]" "${built:-the listing could not be read} after ${budget} s"
      KR_OTHER_LINE_BUILT="its overlay was not built"
    fi
  fi

  said=$(_kr_sweep)
  row=$(_kr_health "$project")
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[a-save-raises-no-code-check]" "the sweep after the writes did not finish: $said"
    KR_PLANT_NOTE="the sweep after the writes did not finish"
    return 0
  fi
  # A save is no reason (R-KR-01): the entries' code is kept, and nothing on their own line moved.
  if [ "$(_kr_raised "$row" code_changed)" -gt 0 ] || [ "$(_kr_raised "$row" code_caught_up)" -gt 0 ]; then
    _kr_fail "knowledge-review[a-save-raises-no-code-check]" \
      "the sweep raised a code task for entries that were only saved — health row: ${row:-none}"
  else
    _kr_pass "knowledge-review[a-save-raises-no-code-check]" \
      "the three anchored entries were swept and no code task was raised for their line"
  fi
  # Nor does a save queue the old base (KC-3.1): main's commit is older than the entries just
  # written, and older code may not hold what they describe (R-KR-01). This count is also what
  # `old-base-queued` measures its growth from, once main's code is no longer older than them.
  KR_OLD_BASE_AT_PLANT=$(_kr_raised "$row" old_base)
  if [ "$KR_OLD_BASE_AT_PLANT" -gt 0 ]; then
    _kr_fail "knowledge-review[a-save-queues-no-old-base]" \
      "the sweep queued $KR_OLD_BASE_AT_PLANT entries as the old base on a line whose code is older than them — health row: ${row:-none}"
  else
    _kr_pass "knowledge-review[a-save-queues-no-old-base]" \
      "main's code is older than the entries just written, and none of them was queued as the old base"
  fi
  # U was written on main's `total_on_hand`, the other line rewrote it, and no review checked U on
  # any code: the difference is the other line's label, not a review there (R-KR-30).
  if [ "$KR_OTHER_LINE_BUILT" != "yes" ]; then
    warn "knowledge-review[unchecked-is-not-reviewed-on-other-code] NOT checked: $KR_OTHER_LINE_BUILT" \
      "a line whose code differs from the code U was written on was not asked about"
  elif [ "$(_kr_raised "$row" borrowed_code_differs)" -gt 0 ]; then
    _kr_fail "knowledge-review[unchecked-is-not-reviewed-on-other-code]" \
      "the sweep raised $(_kr_raised "$row" borrowed_code_differs) review(s) because $KR_OTHER_LINE's code differs from code no review checked — every branch would review every entry — health row: ${row:-none}"
  else
    _kr_pass "knowledge-review[unchecked-is-not-reviewed-on-other-code]" \
      "$KR_OTHER_LINE's total_on_hand differs from the code U was written on, and no review was raised for it: U was checked on no code"
  fi
  KR_PROJECT="$project"
  KR_REPO="$repo"
  return 0
}

# `_kr_verdicts` — one line per verdict on main about A or B: "main <entry> applied" (a delta in the
# line's journal) or "main <entry> held <request>" (a journal row of a verdict its second opinion did
# not confirm, which nothing applies — KR-32).
_kr_verdicts() {
  _kr_line_verdicts main "$KR_A" "$KR_B"
}

# `_kr_missing <verdict line>…` — what the leg still waits for, or nothing when the pair's verdict came.
_kr_missing() {
  [ "$#" -gt 0 ] && [ -n "$1" ] || printf 'the pair has no verdict on main'
}

# `_kr_journal <branch> [entry]` — <branch>'s journal of this project as the route answers it ("" when
# it cannot be read): applied and undone marks, and held verdicts, newest first.
_kr_journal() {
  local branch entry
  branch=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1")
  entry=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "${2:-}")
  smoke_curl -s "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review/journal?repo_id=$KR_REPO&branch=$branch&entry_fqn=$entry&limit=200" \
    2>/dev/null || echo ""
}

# `_kr_pair_progress` — the state of «B replaces A» on main while the journal has no answer.
# An unfinished request or an answer that has yet to reach the journal gives its status.
# The R-KR-49 closure gives the request, time and cause. An unreadable or unrelated row gives nothing.
_kr_pair_progress() {
  # The separator goes in through a variable: a bare `~` as the replacement of `${row// ~ /~}` is
  # tilde-expanded to $HOME by bash, and no field would ever match.
  local rows="" row="" other="" fqn="" state="" at="" cause="" progress="" sep=$'\x1f'
  rows=$(_kr_store_text "$_KR_PAIR_TASKS_OF" "$KR_B")
  case "$rows" in
    none|error:*|"no neo4j container"*) return 0 ;;
  esac
  while :; do
    row="${rows%% | *}"
    row="${row#\"}"; row="${row%\"}"
    IFS="$sep" read -r other fqn state at cause <<<"${row// ~ /$sep}"
    if [ "$other" = "$KR_A" ]; then
      case "$state" in
        pending|leased|answered) progress="$state" ;;
        obsolete)
          if [ "$cause" = "$KR_CAUSE_DISMISSED" ]; then
            printf 'the pair task %s was closed at its lease at %s, not asked: %s' "$fqn" "$at" "$cause"
            return 0
          fi
          ;;
      esac
    fi
    [ "${rows#* | }" != "$rows" ] || break
    rows="${rows#* | }"
  done
  printf '%s' "$progress"
  return 0
}

# `_kr_line_verdicts <branch> <entry>…` — the verdicts on <branch> about the given entries, read off
# the line's journal alone: it lists a verdict once the product judged it — applied, or held (KR-32) —
# so a verdict not judged yet is waited for, never mistaken for one. Until KR-32 the leg read the
# proposals page too and applied what waited there; nothing applies a verdict now.
_kr_line_verdicts() {
  local line="$1"
  shift
  _kr_journal "$line" | _kr_py '
line, mine = args[0], set(args[1:])
rows = ((d or {}).get("deltas") or []) if isinstance(d, dict) else []
for delta in rows:
    if delta.get("entry_fqn") in mine and delta.get("op") in ("add", "change") and not delta.get("undone_at"):
        print(line, delta["entry_fqn"], "applied")
        mine.discard(delta["entry_fqn"])
for held in rows:
    if held.get("entry_fqn") in mine and held.get("op") == "held":
        print(line, held["entry_fqn"], "held", held.get("request_fqn") or "")
        mine.discard(held["entry_fqn"])' "$line" "$@"
}

# `_kr_why_held <branch> <request>` — what the journal row of a held verdict says holds it.
_kr_why_held() {
  _kr_journal "$1" | _kr_py '
rows = ((d or {}).get("deltas") or []) if isinstance(d, dict) else []
row = next((r for r in rows if r.get("op") == "held" and r.get("request_fqn") == args[0]), None)
print(("; ".join(row.get("held_because") or []) or "no reason recorded") if row else "no held row in the journal")' "$2"
}

# `_kr_held <line>…` — the held verdicts among the verdict lines. Sets KR_HELD (" <entry> (<why>)" per
# held verdict); called plainly, never in `$(…)`: the variable would die with the subshell.
_kr_held() {
  local line branch entry state request
  KR_HELD=""
  for line in "$@"; do
    read -r branch entry state request <<<"$line"
    [ "$state" = "held" ] || continue
    KR_HELD="$KR_HELD ${entry##*/} ($(_kr_why_held "$branch" "$request"))"
  done
  return 0
}

# `_kr_context <path> <branch> [session]` — what the hook's road hands a reader of <path> on <branch>.
# With a session, the gateway records the delivery and answers its `delivery_id` — what the hook
# names in its render report; without one it records nothing, as for a hook that sends none.
_kr_context() {
  _kr_context_in "$KR_PROJECT" "$KR_REPO" "$@"
}

# `_kr_context_in <project> <repo> <path> <branch> [session]` — the same read in a project the plant has not
# handed over yet (KR_PROJECT is set only once the plant succeeded).
_kr_context_in() {
  local project="$1" repo="$2" path branch session=""
  path=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$3")
  branch=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$4")
  [ -z "${5:-}" ] || session="&session_id=$5"
  smoke_curl -s "$BASE/api/v1/projects/$project/context-for-path?path=$path&repo_id=$repo&branch=$branch$session" \
    2>/dev/null || echo ""
}

# `_kr_hook_text <path> <branch>` — what the Read hook is handed about that file on that line: the
# stand's mcp-server renders the same read (`POST /hooks/file-context`, HK-1.2), asked as the leg's
# caller. Prints "" when the gate cannot name the stand's mcp-server or the render did not answer.
_kr_hook_text() {
  local mcp path branch
  mcp="$(smoke_mcp_url)"
  [ -n "$mcp" ] || return 0
  path=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1")
  branch=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$2")
  smoke_curl -s -X POST -H "Content-Type: application/json" \
    --data-binary "{\"project\":\"$KR_PROJECT\",\"budget_chars\":180000}" \
    "$mcp/hooks/file-context?path=$path&repo_id=$KR_REPO&branch=$branch" 2>/dev/null \
    | python3 -c 'import json, sys
try:
    print(json.load(sys.stdin).get("text") or "")
except (ValueError, AttributeError):
    print("")' 2>/dev/null || true
}

# `_kr_claim <context> <entry>` — that entry's claim as the reader got it, as JSON: "absent" when
# the entry did not arrive, "{}" when it arrived as its body with no position.
_kr_claim() {
  printf '%s' "$1" | _kr_py '
entries = (d or {}).get("knowledge") if isinstance(d, dict) else None
entry = next((e for e in entries or [] if isinstance(e, dict) and e.get("fqn") == args[0]), None)
print("absent" if entry is None else json.dumps(entry.get("claim") or {}))' "$2"
}

# `knowledge-review[code-tasks-answered-by-the-agent]` (KR-65). Never returns non-zero, like every leg
# here.
#
# Every code task is asked of the agent: the short call is asked about pairs only, and nothing comes
# after the agent. So the FIRST answer to a code task — the one asked about the position as planted
# (`_kr_first_tier … code`; a check completed from git after it, or a later task, is not that answer) —
# says `agent`, for every entry that has one on main. E is the subject the leg makes sure of: its code
# task is the old base's, queued once main moved past the entries, and asked for here when no answer is
# there yet. A, B and U are judged wherever main's journal holds a code answer about them; one without
# is named, not judged. Each entry's own rows are read, so which tasks shared a run changes nothing.
#
# What a red here means: a code task answered by the short call — a worker older than KR-65, or the
# route broken; an answer that names no tier; or E's code task never answered at all.
_kr_code_tasks_answered_by_the_agent() {
  local marker="knowledge-review[code-tasks-answered-by-the-agent]"
  local said="" tier="" row="" entry="" letter="" short="" silent="" other="" asked="" unasked=""
  if [ -z "$KR_E" ]; then
    c yellow "        SKIP  $marker — E was not planted; that a code task is the agent's is NOT verified"
    return 0
  fi
  said=$(_kr_sweep)
  if [ -n "$said" ]; then
    _kr_fail "$marker" "the sweep that queues E's code task did not finish: $said"
    return 0
  fi
  # E's code task is the old base's, and that road needs the line's tip newer than the entries — the
  # move of main `_kr_checked_entry` makes. With nothing queued as the old base there is no task to
  # read, and whatever stopped that is already somebody else's red: declared skip, never a second.
  row=$(_kr_health "$KR_PROJECT")
  if [ "$(_kr_raised "$row" old_base)" -lt 1 ]; then
    c yellow "        SKIP  $marker — nothing was queued as the old base, so E has no code task; that a code task is the agent's is NOT verified"
    return 0
  fi
  # E's code task is usually answered by now: the dispatch `_kr_checked_entry` waits on takes it with
  # U's. Then its first answer is judged as it stands and nothing is asked — a review asked now would
  # be about the position that answer rewrote.
  if [ "$(_kr_first_tier main "$KR_E" code)" = "(no row)" ]; then
    # Its code task is the old base's: it waits the entry's quiet window only, long past by now
    # (`claim_reviews._not_before`) — asking takes it first and outside the budget (R-KR-53).
    _kr_ask_again "$marker" "$KR_E"
    _kr_await main "$KR_E"
    if [ -n "$KR_AWAIT_SHORT" ]; then
      if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
        warn "$marker NOT checked: section 15d found no host worker" \
          "that a code task is asked of the agent is NOT verified on this run"
        return 0
      fi
      _kr_fail "$marker" "$KR_AWAIT_SHORT"
      return 0
    fi
  fi
  for letter in E A B U; do
    case "$letter" in
      E) entry="$KR_E" ;; A) entry="$KR_A" ;; B) entry="$KR_B" ;; U) entry="$KR_U" ;;
    esac
    tier=$(_kr_first_tier main "$entry" code)
    case "$tier" in
      agent) asked="${asked:+$asked, }$letter" ;;
      short) short="${short:+$short, }$letter" ;;
      "(silent)") silent="${silent:+$silent, }$letter" ;;
      "(no row)") unasked="${unasked:+$unasked, }$letter" ;;
      *) other="${other:+$other, }$letter (${tier:-?})" ;;
    esac
  done
  if [ -n "$short" ]; then
    _kr_fail "$marker" \
      "the first answer to the code task of $short on main was the short call's — every code task is the agent's (KR-65), so the short call was asked about one"
  elif [ -n "$silent" ]; then
    _kr_fail "$marker" "the first answer to the code task of $silent names no tier, so nothing says the agent was asked (KR-8)"
  elif [ -n "$other" ]; then
    _kr_fail "$marker" "the first answer to the code task of $other names a tier that is neither of a review's two (KR-8)"
  elif [ "${asked%%,*}" != "E" ]; then
    _kr_fail "$marker" \
      "no answer to a code task about E is on main's journal — no row says whether E still holds, so who answered could not be read at all"
  else
    _kr_pass "$marker" \
      "the first answer to the code task of $asked on main is the agent's — the short call was asked about none${unasked:+ (no code answer on main about $unasked)}"
  fi
  return 0
}

# `_kr_holds <branch> <entry>` — what the FIRST answer to a code task about <entry> on <branch> said: its
# `still_holds` and the reviewer's reason ("no — <why>"), or "(no row)". Held rows count: a held verdict
# is an answer too (KR-32), and the hold is then judged on its own.
_kr_holds() {
  _kr_journal "$1" "$2" | _kr_py '
deltas = ((d or {}).get("deltas") or []) if isinstance(d, dict) else []
answers = sorted(
    (r.get("applied_at") or "", (r.get("verdict") or {})) for r in deltas
    if r.get("entry_fqn") == args[0] and (r.get("verdict") or {}).get("still_holds")
)
if answers:
    verdict = answers[0][1]
    print(str(verdict.get("still_holds")) + " — " + str(verdict.get("reason") or "no reason given"))
else:
    print("(no row)")' "$2"
}

# `_kr_where_h_stands` — "" when H is released and stands on its author's line and not on main; else what
# `GET …/knowledge/{H}` shows instead.
_kr_where_h_stands() {
  _kr_entry "$KR_H" | _kr_py '
d = d if isinstance(d, dict) else None
if d is None:
    print("H could not be read: " + raw[:200])
else:
    branches = [str(b) for b in d.get("branches") or []]
    wrong = []
    if d.get("held_reason"):
        wrong.append("still held: " + str(d.get("held_reason")))
    if args[0] not in branches:
        wrong.append("not on " + args[0])
    if "main" in branches:
        wrong.append("still on main")
    if wrong:
        print("; ".join(wrong) + " (branches " + json.dumps(branches) + ")")' "$KR_H_LINE"
}

# `knowledge-review[a-held-entry-goes-to-its-author-s-line]` (HK-D25, second amendment). Never returns
# non-zero, like every leg here.
#
# H was written held by the table, keeping the other line as the line its author's checkouts reported on.
# The default line is asked first: it says H does not hold on main's `total_on_hand`, and H stays held. Then
# the review asks the author's line, where H holds; the entry is placed on that line and released — no
# longer held, not on main — and a reader of reporting/service.py on the line is handed it. The step reads
# on the line first, as its developer would, so the line is one somebody works on (KR-20), and asks for H
# by name (R-KR-53) on each line: its tasks are the old base's and wait no code window, but the daily budget
# may still leave them for later.
#
# What a red here means, by what it names: the default line never answered (no task, or nobody took it);
# it answered «holds» (the reviewer's — the fixture is false there); it said «no» and the hold went anyway;
# no verdict on the author's line (`claim_author_lines` raised nothing there — its requests are printed);
# a verdict there and H still held, left on main or not placed; the line's reader not handed H.
_kr_held_on_the_author_line() {
  local marker="knowledge-review[a-held-entry-goes-to-its-author-s-line]" holds="" said="" where="" row=""
  local requests=""
  if [ -n "$KR_H_NOTE" ]; then
    _kr_fail "$marker" "$KR_H_NOTE"
    return 0
  fi
  if [ -z "$KR_H" ]; then
    c yellow "        SKIP  $marker — H was not planted; that a held entry goes to its author's line is NOT verified"
    return 0
  fi
  if [ "$KR_OTHER_LINE_BUILT" != "yes" ]; then
    c yellow "        SKIP  $marker — the author's line was not built ($KR_OTHER_LINE_BUILT); that a held entry goes to it is NOT verified"
    return 0
  fi
  row=$(_kr_health "$KR_PROJECT")
  if [ "$(_kr_raised "$row" old_base)" -lt 1 ]; then
    c yellow "        SKIP  $marker — nothing was queued as the old base, so the default line was never asked about H; that a held entry goes to its author's line is NOT verified"
    return 0
  fi
  if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
    warn "$marker NOT checked: section 15d found no host worker" \
      "nobody answers the default line about H, so its author's line is never asked"
    return 0
  fi
  holds=$(_kr_holds main "$KR_H")
  if [ "$holds" = "(no row)" ]; then
    _kr_ask_again "$marker" "$KR_H"
    _kr_await main "$KR_H"
    if [ -n "$KR_AWAIT_SHORT" ]; then
      _kr_fail "$marker" "the default line was never answered about H: $KR_AWAIT_SHORT — H's requests: $(_kr_store_text "$_KR_REQUESTS_OF" "$KR_H")"
      return 0
    fi
    holds=$(_kr_holds main "$KR_H")
  fi
  case "$holds" in
    "no — "*) ;;
    *)
      _kr_fail "$marker" "the default line was answered «$holds» about H — main's total_on_hand sums every item, so H does not hold there and its author's line is never asked"
      return 0 ;;
  esac
  # The product may have gone the whole road already — the sweeps and dispatches of the steps above ask the
  # author's line too (live 2026-12-09: answered there before this step began). Then the outcome is judged
  # as it stands; only while that line has not answered must the hold still stand.
  holds=$(_kr_holds "$KR_H_LINE" "$KR_H")
  if [ "$holds" = "(no row)" ]; then
    where=$(_kr_entry "$KR_H" | _kr_py 'print("" if isinstance(d, dict) and d.get("held_reason") else raw[:300])')
    if [ -n "$where" ]; then
      _kr_fail "$marker" "the default line said H does not hold, its author's line has not answered, and H is no longer held: $where"
      return 0
    fi
    _kr_context reporting/service.py "$KR_H_LINE" >/dev/null
    said=$(_kr_sweep)
    if [ -n "$said" ]; then
      _kr_fail "$marker" "the sweep that asks H's author's line did not finish: $said"
      return 0
    fi
    _kr_ask_again "$marker" "$KR_H"
    _kr_await "$KR_H_LINE" "$KR_H"
    if [ -n "$KR_AWAIT_SHORT" ]; then
      requests=$(_kr_store_text "$_KR_REQUESTS_OF" "$KR_H")
      _kr_fail "$marker" "the default line said H does not hold, and its author's line was never answered: $KR_AWAIT_SHORT — H's requests: $requests"
      return 0
    fi
    holds=$(_kr_holds "$KR_H_LINE" "$KR_H")
  fi
  where=$(_kr_where_h_stands)
  if [ -n "$where" ]; then
    _kr_fail "$marker" "$KR_H_LINE was answered «$holds» about H, and H is $where"
    return 0
  fi
  if [ "$(_kr_claim "$(_kr_context reporting/service.py "$KR_H_LINE")" "$KR_H")" = "absent" ]; then
    _kr_fail "$marker" "H stands released on $KR_H_LINE, and a reader of reporting/service.py there is not handed it"
    return 0
  fi
  _kr_pass "$marker" \
    "main said H does not hold, $KR_H_LINE — its author's line — said «$holds», and H stands there released, off main, handed to the line's reader"
  return 0
}

# Never returns non-zero, like every leg here.
knowledge_review_leg() {
  if [ "${SMOKE_KNOWLEDGE_REVIEW_LEG:-1}" = "0" ]; then
    return 0
  fi
  if [ -z "$KR_PROJECT" ]; then
    c yellow "  SKIP  knowledge-review verdicts — ${KR_PLANT_NOTE:-nothing was planted}; that a verdict reaches the reader is NOT verified on this run"
    return 0
  fi
  _kr_pair_half
  _kr_checked_entry
  # Right after `_kr_checked_entry`, and before anything moves main: it reads U's verdict there.
  _kr_quotes_placed
  # Right after `_kr_checked_entry`, while U's verdict on main stands on main's current code: the
  # steps below move what U's verdict READ, and a verdict whose read code moved is never carried.
  _kr_carried
  # After `_kr_checked_entry`, whose verdict on U it reads past: the step moves main under U itself
  # and weighs the code task that move raises, which the code window keeps standing.
  _kr_read_goes_first
  # After `_kr_checked_entry`, because it is what moves the fixture's `main` past the entries: E's
  # code task is the old base's, and that road needs the line's tip newer than the entry.
  _kr_code_tasks_answered_by_the_agent
  # After the move of main past the entries, which queues H's default line as the old base with E's.
  _kr_held_on_the_author_line
  # Last: it closes U's code task on purpose, and every step above needs that task standing.
  _kr_decision_is_not_re_reviewed
  return 0
}

# `_kr_await <branch> <entry> [<sha>]` — triggers the dispatch and waits for a verdict on <branch>
# about <entry> — with <sha>, for the answer to a code task checked on that commit
# (`_kr_verdicts_on`). Sets KR_AWAITED to its verdict lines and KR_AWAIT_SHORT to why it stopped short
# ("" when a verdict came). Called plainly, never in `$(…)`: the variables would die with the subshell.
_kr_await() {
  local branch="$1" entry="$2" sha="${3:-}" deadline budget="${SMOKE_KNOWLEDGE_REVIEW_BUDGET:-1500}"
  local -a rows=()
  KR_AWAITED=""
  KR_AWAIT_SHORT=$(_kr_trigger "$KR_DISPATCH_SCHEDULE")
  if [ -n "$KR_AWAIT_SHORT" ]; then
    return 0
  fi
  deadline=$(( $(date +%s) + budget ))
  while :; do
    if [ -n "$sha" ]; then
      mapfile -t rows < <(_kr_verdicts_on "$branch" "$entry" "$sha")
    else
      mapfile -t rows < <(_kr_line_verdicts "$branch" "$entry")
    fi
    if [ "${#rows[@]}" -gt 0 ] && [ -n "${rows[0]}" ]; then
      KR_AWAITED=$(printf '%s\n' "${rows[@]}")
      return 0
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
      KR_AWAIT_SHORT=$(printf 'no verdict on %s about %s%s after %s s — health row: %s' "$branch" \
        "${entry##*/}" "${sha:+ checked on ${sha:0:12}}" "$budget" "$(_kr_health "$KR_PROJECT")")
      return 0
    fi
    sleep "${SMOKE_KNOWLEDGE_REVIEW_POLL:-10}"
  done
}

# `_kr_verdicts_on <branch> <entry> <sha>` — like `_kr_line_verdicts` for one entry, but only the
# answer to a CODE task checked on <sha>: a journal row whose verdict says whether the entry still
# holds (`still_holds`, as `_kr_first_tier` reads it) and whose state after names that commit. Any
# other verdict of the entry — an earlier answer on older code, a check completed from git, a carry,
# a pair — is not the one asked about. The first 12 hex digits are compared: the store and the
# fixture's git spell one commit alike there. A held code verdict of the entry ends the wait as
# "held": its row names no commit (nothing was applied, so there is no state after), and the leg's
# project names no second opinion, so a held verdict there is the product holding what nothing should.
_kr_verdicts_on() {
  _kr_journal "$1" "$2" | _kr_py '
def on(commit):
    return bool(commit) and str(commit)[:12] == sha[:12]
line, entry, sha = args
deltas = ((d or {}).get("deltas") or []) if isinstance(d, dict) else []
rows = [r for r in deltas if r.get("entry_fqn") == entry and (r.get("verdict") or {}).get("still_holds")]
applied = [r for r in rows if r.get("op") in ("add", "change") and not r.get("undone_at")
           and on((r.get("after") or {}).get("verified_commit"))]
held = [r for r in rows if r.get("op") == "held"]
if applied:
    print(line, entry, "applied")
elif held:
    print(line, entry, "held", held[0].get("request_fqn") or "")' "$1" "$2" "$3"
}

# `_kr_neo4j_cid` — a Neo4j container of this stack, or "". Named by the compose project, like the
# purge leg's own reader: the deadline a request waits on is a property of the store and no route
# carries it, so the two code-window steps read it there and declare a skip when they cannot.
_kr_neo4j_cid() {
  local -a cids=()
  mapfile -t cids < <(docker ps --filter "label=com.docker.compose.service=neo4j" --format '{{.Names}}' 2>/dev/null)
  echo "${cids[0]:-}"
}

# `_kr_cypher <cid> <query> <entry>` — what cypher-shell prints for <query>, and its exit status. The
# project and the entry travel as parameters, never pasted into the text; the password is read inside
# the container and never printed.
_kr_cypher() {
  printf '%s\n' "$2" | docker exec -i "$1" sh -c \
    'cypher-shell -u "${NEO4J_AUTH%%/*}" -p "${NEO4J_AUTH#*/}" --format plain --param "pid => \"$1\"" --param "entry => \"$2\""' \
    _ "$KR_PROJECT" "$3" 2>&1
}

# `_kr_store_text <query> [entry]` — the rows <query> returns, its header dropped, joined by " | ";
# "none" for no row (cypher-shell prints nothing then, not even the header); or why it could not ask.
# Bash only, no sed or paste: the offline test runs the leg on a PATH of the tools it names.
_kr_store_text() {
  local cid="" out="" joined="" row=""
  local -a rows=()
  cid=$(_kr_neo4j_cid)
  if [ -z "$cid" ]; then
    echo "no neo4j container to read it from"
    return 0
  fi
  out=$(_kr_cypher "$cid" "$1" "${2:-$KR_U}") || { echo "error: ${out:0:300}"; return 0; }
  mapfile -t rows <<<"$out"
  for row in "${rows[@]:1}"; do
    [ -n "$row" ] && joined="${joined:+$joined | }$row"
  done
  echo "${joined:-none}"
  return 0
}

#: What the red of `main-moved-raises-a-code-task` prints, read from the store before section 17
#: deletes the project (KR-64): on 2026-11-23 the gate went red there with none of it printed, and the
#: cause had to be measured by another run. The fingerprint is the base's node — a line's overlay
#: holds its own copy under another project scope.
_KR_ON_HAND_FINGERPRINT='// claim-reviews:on-hand-fingerprint
MATCH (f:Function)
WHERE f.project_id = $pid AND f.name = "total_on_hand"
RETURN coalesce(f.ast_fingerprint, "no fingerprint") AS fp;'
_KR_REQUESTS_OF='// claim-reviews:requests-of
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry
WITH r ORDER BY r.raised_at
RETURN coalesce(r.task, "code") + " " + coalesce(r.status, "?") + " ["
       + reduce(s = "", x IN coalesce(r.reasons, []) | s + CASE s WHEN "" THEN "" ELSE "," END + x)
       + "] raised " + coalesce(toString(r.raised_at), "?")
       + CASE WHEN coalesce(r.cause, "") = "" THEN "" ELSE " (" + r.cause + ")" END AS request;'
_KR_POSITION_OF='// claim-reviews:position-of
MATCH (k:KnowledgeEntry {fqn: $entry})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(b:Branch)
WHERE k.project_id = $pid AND b.name = "main"
RETURN coalesce(c.kind, "no kind") + " " + coalesce(c.verified_fingerprints, "{}")
       + " at " + coalesce(c.verified_commit, "no commit") AS position;'

# `_kr_on_hand_fingerprint` — main's `total_on_hand` fingerprint as the store holds it now.
_kr_on_hand_fingerprint() {
  _kr_store_text "$_KR_ON_HAND_FINGERPRINT" ""
}

# `_kr_code_tasks_raised_since <tasks before>` — U's standing code tasks (`_KR_CODE_TASKS_OF`)
# that are not among <tasks before>, as the store prints them, joined by " | "; nothing when there is
# none, "error: …" when the store could not be read. A task is told apart by its address: a reason the
# sweep added to a task that already stood is not a task the move raised.
_kr_code_tasks_raised_since() {
  local before=" | $1 | " rest="" task="" raised=""
  rest=$(_kr_store_text "$_KR_CODE_TASKS_OF")
  case "$rest" in
    none) return 0 ;;
    error:*|"no neo4j container"*)
      printf 'error: %s' "${rest#error: }"
      return 0 ;;
  esac
  while :; do
    task="${rest%% | *}"
    case "$before" in
      *" | ${task%% \[*} ["*) ;;
      *) raised="${raised:+$raised | }$task" ;;
    esac
    [ "$rest" != "$task" ] || break
    rest="${rest#* | }"
  done
  printf '%s' "$raised"
}

# `_kr_main_moved_facts <fingerprint before the move> <after the analysis>` — what tells the causes of
# a red `main-moved-raises-a-code-task` apart (KR-64): the fingerprint unchanged is the analysis; moved,
# with no code task, is review's — and then U's requests and U's position say which part of it.
_kr_main_moved_facts() {
  local raised=""
  raised=$(_kr_health "$KR_PROJECT" | _kr_py 'print(json.dumps((d or {}).get("raised_by_reason")) if isinstance(d, dict) else "no health row")')
  printf "total_on_hand's fingerprint on main: before the move %s, after the analysis %s; U's requests: %s; U's position on main: %s; raised_by_reason %s" \
    "$1" "$2" "$(_kr_store_text "$_KR_REQUESTS_OF")" "$(_kr_store_text "$_KR_POSITION_OF")" "${raised:-no health row}"
}

# `_kr_seconds <cid> <query> [entry]` — the single whole number <query> returns, "none" when it
# matches nothing, or "error: …". The project and the entry (U unless named) travel as parameters,
# never pasted into the text. A row comes back as the header line and the value; an empty result
# comes back as NOTHING, not even the header (cypher-shell 5.26, `--format plain`, measured
# 2026-10-27) — read as an error, it turned every "no such row" below into a red.
_kr_seconds() {
  local cid="$1" query="$2" entry="${3:-$KR_U}" out="" last=""
  out=$(_kr_cypher "$cid" "$query" "$entry") || { echo "error: ${out:0:300}"; return 0; }
  last="${out##*$'\n'}"
  if [[ "$last" =~ ^-?[0-9]+$ ]]; then
    echo "$last"
  elif [ -z "$out" ]; then
    echo "none"
  else
    echo "error: ${out:0:300}"
  fi
  return 0
}

#: Seconds between the commit the code task is about and the moment it may be taken. -1 when the
#: request carries no deadline at all, which is what the product did before KR-6; "none" when the
#: store holds no standing code task for U, which on a stand means the sweep raised none — and that
#: is already the red of `main-moved-raises-a-code-task` above, so a skip here covers no hole.
_KR_WAIT_FROM_EVENT='// claim-reviews:wait-from-event
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status = "pending"
  AND coalesce(r.task, "code") = "code"
WITH r ORDER BY r.raised_at DESC LIMIT 1
RETURN CASE WHEN coalesce(r.not_before, "") = "" THEN -1 ELSE
  duration.inSeconds(datetime(coalesce(r.event_at, r.raised_at)), datetime(r.not_before)).seconds
END AS n;'

#: Seconds from the moment the code task a person asked for may be taken until now: negative means
#: it still waits. Read whatever the task's status: asked for outside the budget, it can be leased and
#: answered before this read (seen live 2026-10-27, answered within the second of the ask), and its
#: deadline still says whether the ask lifted the wait — a wait the ask left standing keeps it pending.
_KR_WAIT_FROM_NOW='// claim-reviews:wait-from-now
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.requested_at IS NOT NULL
  AND coalesce(r.task, "code") = "code"
WITH r ORDER BY r.raised_at DESC LIMIT 1
RETURN CASE WHEN coalesce(r.not_before, "") = "" THEN 0 ELSE
  duration.inSeconds(datetime(r.not_before), datetime()).seconds
END AS n;'

#: U's position on main becomes a decision — the one property this step is about (R-KR-58). A kind
#: is a reviewer's word and no route sets one, so it is planted in the store, where the deadlines
#: above are read for the same reason. Its control is `main-moved-raises-a-code-task`, which saw the
#: same code move raise a task while this very position was not a decision.
_KR_MAKE_A_DECISION='// claim-reviews:plant-a-decision
MATCH (k:KnowledgeEntry {fqn: $entry})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(b:Branch)
WHERE k.project_id = $pid AND b.name = "main"
SET c.kind = "decision"
RETURN count(c) AS n;'

#: Code tasks for U a run could still take: a decision takes none.
_KR_STANDING_CODE_TASKS='// claim-reviews:standing-code-tasks
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status IN ["pending", "leased"]
  AND coalesce(r.task, "code") = "code"
RETURN count(r) AS n;'

#: U's code tasks on main that stand — waiting or in a run's hands — each with the reasons the sweep
#: wrote on it. `main-moved-raises-a-code-task` names no reason of its own: which reasons raise a code task is
#: the product's to say, and a verdict recorded while the analysis was rewriting the line is raised by
#: the next sweep for whichever of them holds then (KR-66).
_KR_CODE_TASKS_OF='// claim-reviews:code-tasks-of
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status IN ["pending", "leased"]
  AND coalesce(r.task, "code") = "code" AND r.line_fqn ENDS WITH "/main"
WITH r ORDER BY r.raised_at, r.fqn
RETURN r.fqn + " ["
       + reduce(s = "", x IN coalesce(r.reasons, []) | s + CASE s WHEN "" THEN "" ELSE "," END + x)
       + "]" AS task;'

#: The project's pair tasks that wait, as the settings page counts them (KR-27): the statuses and the
#: task are those of `claim_review_queue.QUEUE_CYPHER` — the offline test holds the two equal. One
#: row, "<how many> <which>", so that two readings that agree name the same pairs, not merely as many.
_KR_PAIRS_WAITING='// claim-reviews:pairs-waiting
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status IN ["pending", "leased"] AND r.task = "pair"
WITH r ORDER BY r.fqn
WITH collect(r.fqn) AS fqns
RETURN toString(size(fqns)) + " "
       + reduce(s = "", x IN fqns | s + CASE s WHEN "" THEN "" ELSE "," END + x) AS waiting;'

#: The project's newest pair tasks, with when each was raised and when answered — what the half «with
#: a pair» prints when it found no moment to judge. The leg's project holds a handful; the limit keeps
#: the line a line on a project that holds thousands.
_KR_PAIRS_OF='// claim-reviews:pairs-of
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.task = "pair"
WITH r ORDER BY r.raised_at DESC, r.fqn LIMIT 10
RETURN coalesce(r.status, "?") + " raised " + coalesce(toString(r.raised_at), "?")
       + " answered " + coalesce(toString(r.answered_at), "not yet") AS pair;'

#: The pair tasks about the entry, oldest first: the other entry, the request, its status, when it
#: ended (closed, answered, or raised when neither) and its cause — how «B replaces A» ended, which the
#: pair's two markers read before they judge (KR-65; `knowledge/note/c6b2e892f3914de08dccebfeaa6c30cf`).
_KR_PAIR_TASKS_OF='// claim-reviews:pair-tasks-of
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.task = "pair"
  AND r.line_fqn ENDS WITH "/main"
WITH r ORDER BY r.raised_at, r.fqn
RETURN coalesce(r.other_entry_fqn, "") + " ~ " + r.fqn + " ~ " + coalesce(r.status, "?") + " ~ "
       + coalesce(toString(coalesce(r.obsoleted_at, r.answered_at, r.raised_at)), "?") + " ~ "
       + coalesce(r.cause, "") AS task;'

#: Code tasks for U the sweep closed because the code does not check a decision.
_KR_CLOSED_BY_KIND='// claim-reviews:closed-by-kind
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status = "obsolete"
  AND coalesce(r.cause, "") CONTAINS "is not checked against code"
RETURN count(r) AS n;'

#: Requests about the entry still waiting or in a run's hands, of any task (KR-9).
_KR_STANDING_REQUESTS='// claim-reviews:standing-requests
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status IN ["pending", "leased"]
RETURN count(r) AS n;'

#: The weight the queue orders the entry's standing requests by — the sweep writes it on every one
#: (KR-9); a request that never carried one reads 0, as the queue reads it.
_KR_STANDING_WEIGHT='// claim-reviews:standing-weight
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status IN ["pending", "leased"]
RETURN coalesce(max(coalesce(r.delivered, 0)), -1) AS n;'

#: Requests of U raised at or after $since held out for the model (KR-12: one carryable shift in ten).
#: No route says it: a holdout is an ordinary code task until its answer is compared.
_KR_HELD_OUT='// claim-reviews:held-out
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.carry = "holdout"
RETURN count(r) AS n;'

# What U's verdict on main READ, from the store: how many symbols it named, and whether `carry_bait` is
# one of them (`checked_symbols` is a JSON list of identities). The store, not the claims page, decides
# the step's declared skips: a page that lost the field would say «nothing read» and turn the step into
# a skip — the one instrument blind exactly where the defect lives (2026-10-22, the gateway's row
# mapper dropped it). The page is then held to say the same.
_KR_U_READ_COUNT='// claim-reviews:read-count
MATCH (k:KnowledgeEntry {fqn: $entry})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(b:Branch)
WHERE c.project_id = $pid AND b.name = "main" AND coalesce(c.archived_at, "") = ""
WITH coalesce(c.checked_symbols, "[]") AS read
RETURN coalesce(max((size(split(read, "\"")) - 1) / 2), -1) AS n;'
_KR_U_READ_BAIT='// claim-reviews:read-bait
MATCH (k:KnowledgeEntry {fqn: $entry})-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(b:Branch)
WHERE c.project_id = $pid AND b.name = "main" AND coalesce(c.archived_at, "") = ""
RETURN coalesce(max(CASE WHEN coalesce(c.checked_symbols, "") CONTAINS "carry_bait\"" THEN 1 ELSE 0 END), -1) AS n;'

# U's newest answered code task on main (KR-13), read from the store — no route carries an answer's
# grounds whole: how many of its grounds quote code (source `code` or `diff`), how many of those the
# worker placed (`"line": ` — the key it writes beside `file`; inside a quote the marks are escaped, so
# a quoted `"line": ` is not counted), and how many placed quotes the capture could not hold (-1: the
# capture wrote no count, a graph-service older than KR-13).
_KR_U_QUOTED='// claim-reviews:quoted
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status = "answered"
  AND coalesce(r.task, "code") = "code" AND r.line_fqn ENDS WITH "/main"
WITH r ORDER BY r.answered_at DESC LIMIT 1
RETURN size(split(r.answer, "\"source\": \"code\"")) + size(split(r.answer, "\"source\": \"diff\"")) - 2 AS n;'
_KR_U_PLACED='// claim-reviews:placed
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status = "answered"
  AND coalesce(r.task, "code") = "code" AND r.line_fqn ENDS WITH "/main"
WITH r ORDER BY r.answered_at DESC LIMIT 1
RETURN size(split(r.answer, "\"line\": ")) - 1 AS n;'
_KR_U_UNANCHORED='// claim-reviews:unanchored
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn = $entry AND r.status = "answered"
  AND coalesce(r.task, "code") = "code" AND r.line_fqn ENDS WITH "/main"
WITH r ORDER BY r.answered_at DESC LIMIT 1
RETURN coalesce(r.grounds_unanchored, -1) AS n;'

# `knowledge-review[a-quote-is-placed]` (KR-13): U's verdict on main — the one `checked-on-main` saw
# applied — says where each of its quotes of code lies on main's commit, so the check its position is
# given can hold the code the verdict stands on; and the capture counted what that check could not
# hold. It proves the road (the worker places, graph-service counts); that the quoted symbol joins the
# check is held against a real Neo4j (`TestAQuotedSymbolJoinsTheCheck`), because which code a model
# quotes is not the leg's to choose. A declared skip when the verdict quoted no code — the reviewer's
# right, it may rest on the entry alone. Never returns non-zero.
_kr_quotes_placed() {
  local marker="knowledge-review[a-quote-is-placed]" cid="" quoted="" placed="" unanchored=""
  [ "$KR_U_CHECKED_ON_MAIN" = "1" ] || return 0  # `_kr_checked_entry` already said why U was not checked
  cid=$(_kr_neo4j_cid)
  if [ -z "$cid" ]; then
    _kr_fail "$marker" "no neo4j container to read U's verdict on main from"
    return 0
  fi
  quoted=$(_kr_seconds "$cid" "$_KR_U_QUOTED")
  placed=$(_kr_seconds "$cid" "$_KR_U_PLACED")
  unanchored=$(_kr_seconds "$cid" "$_KR_U_UNANCHORED")
  if ! [[ "$quoted" =~ ^[0-9]+$ && "$placed" =~ ^[0-9]+$ && "$unanchored" =~ ^-?[0-9]+$ ]]; then
    _kr_fail "$marker" "U's verdict on main could not be read from the store: ${quoted} / ${placed} / ${unanchored}"
    return 0
  fi
  if [ "$quoted" = "0" ]; then
    c yellow "        SKIP  $marker — U's verdict on main quoted no code (it rests on the entry alone, the reviewer's right), so nothing of it is placed; KR-13 is NOT verified on this run"
    return 0
  fi
  if [ "$placed" = "0" ]; then
    _kr_fail "$marker" "none of the ${quoted} quote(s) of code in U's verdict on main says where it lies — the host worker places none (is it older than KR-13?), so the check cannot hold the code the verdict stands on"
    return 0
  fi
  if [ "$unanchored" = "-1" ] || [ "$unanchored" -gt "$placed" ]; then
    _kr_fail "$marker" "the capture of U's verdict on main counted ${unanchored} of its ${placed} placed quote(s) as not held (-1: no count at all) — graph-service does not put the quoted code in the check"
    return 0
  fi
  _kr_pass "$marker" "U's verdict on main placed ${placed} of its ${quoted} quote(s) of code, and its check holds all but ${unanchored}"
}

# `knowledge-review[a-verdict-is-carried]` (KR-12): main moves under U only in `carry_bait`, which U is
# bound to and its verdict did not read; the sweep must carry U's verdict to the new commit with no
# model — a journal row of tier carry that leaves U verified on the new sha, and no answer of the
# model about U's code since the move. Two
# declared skips, both the product's right: the reviewer named `carry_bait` as code it read, or the
# shift was one held out for the model. Never returns non-zero.
_kr_carried() {
  local marker="knowledge-review[a-verdict-is-carried]" read="" since="" said="" sha="" cid="" held="" verdict=""
  [ "$KR_U_CHECKED_ON_MAIN" = "1" ] || return 0  # `_kr_checked_entry` already said why U was not checked
  if [ -z "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ]; then
    warn "$marker NOT checked: SMOKE_REVIEW_LINES_HOST_PATH is unset" "no host side of the lines fixture to move main in"
    return 0
  fi
  read=$(_kr_u_read)
  case "$read" in
    error:*)
      _kr_fail "$marker" "${read#error: }"
      return 0
      ;;
    bait)
      c yellow "        SKIP  $marker — U's verdict named carry_bait as code it read (the reviewer's right), so its move is no shift outside what the verdict read; a carry is NOT verified on this run"
      return 0
      ;;
    none)
      c yellow "        SKIP  $marker — U's verdict on main names no code it read, so nothing of it can be carried; a carry is NOT verified on this run"
      return 0
      ;;
  esac
  since=$(date -u +%Y-%m-%dT%H:%M:%S+00:00)
  said=$(_kr_move_main_away "$SMOKE_REVIEW_LINES_HOST_PATH")
  [ -n "$said" ] || said=$(_kr_analyse "$KR_PROJECT")
  [ -n "$said" ] || said=$(_kr_sweep)
  if [ -n "$said" ]; then
    _kr_fail "$marker" "main did not move under U outside what its verdict read: $said"
    return 0
  fi
  cid=$(_kr_neo4j_cid)
  [ -z "$cid" ] || held=$(_kr_seconds "$cid" "$_KR_HELD_OUT" "$KR_U")
  if [[ "$held" =~ ^[1-9][0-9]*$ ]]; then
    c yellow "        SKIP  $marker — the shift was held out for the model (one carryable shift in ten is, to measure the carry); a carry is NOT verified on this run"
    return 0
  fi
  sha=$(git -C "$SMOKE_REVIEW_LINES_HOST_PATH" rev-parse HEAD 2>/dev/null || echo "")
  verdict=$(_kr_carry_verdict "$since" "$sha")
  if [ -n "$verdict" ]; then
    _kr_fail "$marker" "$verdict"
    return 0
  fi
  _kr_pass "$marker" "main moved under U only in carry_bait, and the sweep carried U's verdict to ${sha:0:12} with no model"
}

# `_kr_u_read` — "bait", "none" or "" (read something, not `carry_bait`), decided by the store; or
# "error: …" when the store cannot say. Until KR-32 the Marks tab's page was read beside the store, to
# hold that a reader is told what the verdict read (KR-12); that tab is gone with its route.
_kr_u_read() {
  local cid="" count="" bait=""
  cid=$(_kr_neo4j_cid)
  [ -n "$cid" ] || { echo "error: no neo4j container to read what U's verdict read"; return 0; }
  count=$(_kr_seconds "$cid" "$_KR_U_READ_COUNT")
  bait=$(_kr_seconds "$cid" "$_KR_U_READ_BAIT")
  if ! [[ "$count" =~ ^[0-9]+$ && "$bait" =~ ^[01]$ ]]; then
    echo "error: what U's verdict on main read could not be read from the store: ${count} / ${bait}"
    return 0
  fi
  if [ "$bait" = "1" ]; then echo "bait"; elif [ "$count" = "0" ]; then echo "none"; else echo ""; fi
  return 0
}

# `_kr_carry_verdict <since> <sha>` — "" when U's verdict was carried to <sha> after <since>: a row of
# main's journal of tier carry whose state after verifies U on <sha>, and no answer of the model about
# U's code since (a code verdict of tier short or agent, applied or held); else what is missing, each
# named. Until KR-32 U's label was read off the Marks tab, and an answer "waiting to be applied" off
# the proposals page — which, with no second opinion, nothing ever waited on.
_kr_carry_verdict() {
  _kr_journal main "$KR_U" | _kr_py '
from datetime import datetime
since, sha, entry = datetime.fromisoformat(args[0]), args[1], args[2]
def after(at):
    try:
        return datetime.fromisoformat(str(at)) >= since
    except ValueError:
        return False
deltas = ((d or {}).get("deltas") or []) if isinstance(d, dict) else []
rows = [r for r in deltas if r.get("entry_fqn") == entry and after(r.get("applied_at"))]
carried = [r for r in rows if r.get("tier") == "carry"]
asked = [r for r in rows if r.get("tier") in ("short", "agent") and (r.get("verdict") or {}).get("still_holds")]
missing = []
if not carried:
    missing.append("no row of tier carry in the journal of main since the move (rows since: %s)"
                   % ([r.get("tier") for r in rows] or "none"))
elif not sha or not any(str((r.get("after") or {}).get("verified_commit") or "").startswith(sha[:12]) for r in carried):
    missing.append("the carry left U on main verified on %r, not on %s"
                   % ([(r.get("after") or {}).get("verified_commit") for r in carried], sha[:12]))
if asked:
    missing.append("the model answered about the code of U since the move (%s): the model was asked"
                   % ", ".join("%s %s" % (r.get("tier"), r.get("op")) for r in asked))
print("; ".join(missing))' "$1" "$2" "$KR_U"
}

# `_kr_shown <tier> <entry>` — how often the access aggregate holds <entry> reported in <tier>
# ("whole", "named"), as the gateway's `knowledge-access` route answers; "" when it cannot be read.
_kr_shown() {
  smoke_curl -s "$BASE/api/v1/telemetry/knowledge-access?project_id=$KR_PROJECT&limit=100" 2>/dev/null \
    | _kr_py '
items = (d or {}).get("items") if isinstance(d, dict) else None
item = next((i for i in items or [] if isinstance(i, dict) and i.get("fqn") == args[1]), None)
print(int((item or {}).get("shown_" + args[0]) or 0))' "$1" "$2"
}

# `_kr_report <hook event json>` — the HTTP status the gateway answers the hook's render report with.
# The one place the leg posts it, so one edit takes the whole report off the road.
_kr_report() {
  smoke_curl -s -o /dev/null -w '%{http_code}' -X POST -H "Content-Type: application/json" -d "$1" \
    "$BASE/api/v1/telemetry/hook-events" 2>/dev/null || printf '000'
}

# `_kr_show <tier> <path> <entry>` — one reading on the hook's own road: `context-for-path` with a
# fresh session (the gateway records the delivery and names it), the render report naming <entry> in
# <tier> (the shape the file render reports in), the access aggregate rolled up by its own schedule
# and read back until that tier counts one more, then a sweep — the pass that reads the weights.
# Prints "" when every hop answered, else the sentence of the one that did not.
_kr_show() {
  local tier="$1" path="$2" entry="$3" session="" context="" delivery="" body="" payload="" code="" said=""
  local before="" shown="" deadline=0
  local budget="${SMOKE_KNOWLEDGE_REVIEW_ROLLUP_BUDGET:-$KR_ROLLUP_BUDGET_S}" poll="${SMOKE_KNOWLEDGE_REVIEW_POLL:-5}"
  before=$(_kr_shown "$tier" "$entry")
  [[ "$before" =~ ^[0-9]+$ ]] || before=0
  session="smoke-kr-read-$tier-$$-$(date +%s)"
  context=$(_kr_context "$path" main "$session")
  delivery=$(printf '%s' "$context" | _kr_py 'print((d or {}).get("delivery_id") or "")')
  if [ -z "$delivery" ]; then
    printf 'reading %s on main with a session recorded no delivery — the hook would have no delivery_id to report against' "$path"
    return 0
  fi
  body=$(printf '%s' "$context" | _kr_py '
entries = (d or {}).get("knowledge") if isinstance(d, dict) else None
entry = next((e for e in entries or [] if isinstance(e, dict) and e.get("fqn") == args[0]), None)
print("yes" if entry and str(entry.get("content") or "").strip() else "")' "$entry")
  if [ "$body" != "yes" ]; then
    printf '%s did not arrive with its body to a reader of %s on main, so no hook could have shown it' "$entry" "$path"
    return 0
  fi
  payload=$(python3 -c '
import json, sys
print(json.dumps({"session_id": sys.argv[4], "event_type": "knowledge_rendered",
                  "payload": {"delivery_id": sys.argv[1], sys.argv[2]: sys.argv[3]}}))' \
    "$delivery" "$tier" "$entry" "$session")
  code=$(_kr_report "$payload")
  case "$code" in
    2??) ;;
    *)
      printf "the hook's render report was refused with HTTP %s" "$code"
      return 0 ;;
  esac
  said=$(_kr_trigger "$KR_ROLLUP_SCHEDULE")
  if [ -n "$said" ]; then
    printf 'the access aggregate could not be rolled up: %s' "$said"
    return 0
  fi
  deadline=$(( $(date +%s) + budget ))
  while :; do
    shown=$(_kr_shown "$tier" "$entry")
    [[ "$shown" =~ ^[0-9]+$ ]] && (( shown > before )) && break
    if [ "$(date +%s)" -ge "$deadline" ]; then
      printf 'the render report naming %s %s did not reach the access aggregate within %s s of its rollup' \
        "$entry" "$tier" "$budget"
      return 0
    fi
    sleep "$poll"
  done
  said=$(_kr_sweep)
  [ -z "$said" ] || printf 'the sweep that reads the weights did not finish: %s' "$said"
}

# `_kr_kinds_on_the_page <field> [pairs the store holds waiting]` — what is wrong with the settings
# page's split of what waits, or nothing (KR-27): both kinds said, adding up to what waits, and <field>
# — the kind known to stand at this moment — at least one. Handed the number of pairs the store held
# waiting around this very reading (`_kr_pair_moment`), `waiting_pairs` is that number. One answer of
# one statement, so a run taking a request meanwhile cannot part the sum.
_kr_kinds_on_the_page() {
  smoke_curl -s "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review-settings" 2>/dev/null | _kr_py '
q = (d or {}).get("queue") or {}
waiting, code, pairs = q.get("waiting"), q.get("waiting_code"), q.get("waiting_pairs")
stands = {"waiting_code": "U'"'"'s code task", "waiting_pairs": "a pair task"}[args[0]]
held = int(args[1]) if len(args) > 1 else None
if not all(isinstance(n, int) for n in (waiting, code, pairs)):
    print(f"the settings page does not say what waits by kind: waiting={waiting} waiting_code={code} waiting_pairs={pairs}")
elif code + pairs != waiting:
    print(f"the settings page says {waiting} wait, and {code} code tasks and {pairs} pairs")
elif q[args[0]] < 1:
    print(f"{stands} stands, and the settings page says {args[0]}=0 of {waiting} waiting")
elif held is not None and pairs != held:
    print(f"{held} pair task(s) wait in the store, and the settings page says waiting_pairs={pairs} of {waiting} waiting")' "$@"
}

# `_kr_pairs_waiting` — "<how many> <which>" of the project's pair tasks waiting in the store, or what
# `_kr_store_text` says when the store cannot be read.
_kr_pairs_waiting() {
  local said=""
  said=$(_kr_store_text "$_KR_PAIRS_WAITING")
  said="${said#\"}"
  printf '%s' "${said%\"}"
}

# `_kr_pair_moment` — KR-27's half «with a pair», judged at a moment this leg has proven (KR-66). The
# settings page is read BETWEEN two readings of the store, and only when both name the same pairs
# waiting is the page held to them: `waiting_pairs` is their number, and the sum holds. A run that took
# or answered a pair between the two readings parts them, and the page is read again — KR_PAIR_REREADS
# times a look, no more. Looked at while the pair's sweep runs (`_kr_sweep_watching`) and once after
# it, so the window a dispatch tick can fall into is one step of the poll, not the length of the sweep.
# Sets KR_PAIR_MOMENT once it judged and KR_KINDS_WITH_A_PAIR to what is wrong with the page, or
# nothing; KR_PAIR_UNREAD to what the store said when it could not be read. Always returns 0.
#
# What it does NOT see: a page wrong only while no pair waits — the half has no subject then — and a
# pair raised and answered between two looks, which `_kr_pair_half` declares not judged.
_kr_pair_moment() {
  local first="" second="" page="" tries=0
  [ -z "$KR_PAIR_MOMENT" ] || return 0
  while [ "$tries" -lt "$KR_PAIR_REREADS" ]; do
    tries=$(( tries + 1 ))
    first=$(_kr_pairs_waiting)
    case "$first" in
      0\ *) return 0 ;;
      [1-9]*\ *) ;;
      *)
        KR_PAIR_UNREAD="$first"
        return 0 ;;
    esac
    page=$(_kr_kinds_on_the_page waiting_pairs "${first%% *}")
    second=$(_kr_pairs_waiting)
    if [ "$first" = "$second" ]; then
      KR_PAIR_MOMENT="judged"
      KR_KINDS_WITH_A_PAIR="$page"
      return 0
    fi
  done
  return 0
}

# `_kr_pair_unjudged` — the pair was raised and `_kr_pair_moment` found no moment to judge the page
# at: either the store could not be read, which is red, or no reading found the pairs waiting and
# unchanged across a reading of the page — a dispatch answered them first. That is neither green nor
# red: a WARN with when each pair was raised and answered, as the store holds it.
_kr_pair_unjudged() {
  local pairs=""
  if [ -n "$KR_PAIR_UNREAD" ]; then
    KR_KINDS_WITH_A_PAIR="the pair tasks waiting could not be read from the store, so the settings page was held to nothing: ${KR_PAIR_UNREAD:0:300}"
    return 0
  fi
  pairs=$(_kr_store_text "$_KR_PAIRS_OF")
  if [ "$pairs" = "none" ]; then
    KR_KINDS_WITH_A_PAIR="the sweep says it raised a pair task, and the store holds no pair task of this project to hold the settings page to"
    return 0
  fi
  warn "knowledge-review[what-agents-read-goes-first] with a pair standing NOT judged: no reading of the store found a pair waiting and unchanged across a reading of the settings page" \
    "the pairs, as the store holds them: $pairs"
  return 0
}

# `knowledge-review[what-agents-read-goes-first]` (KR-9). Never returns non-zero, like every leg here.
#
# The road, as the product runs it, with nothing planted in a store: two readings of U on the hook's
# own road (`_kr_show`), then what they wrote — the weight on U's standing request, from the store
# (no route carries it, as for the code-window steps), and the settings page's count of what waits
# read. The control comes first and on the same request: a delivery the hook reported only by NAME
# weighs nothing — neither the name nor the delivery itself is a reading of the text. Then U shown
# WHOLE weighs at least one.
#
# Its subject is MADE, not hoped for — the decision step's own road. Live 2026-10-21 the first cut
# of this step looked for a planted entry with a request standing and found none: by here the worker
# has answered every request the leg's sweeps raised (the old base's included — it carries no code
# window), so the step judged nothing. Main moves under U once more; the sweep raises U a code task,
# and the code window (KR-6) keeps it standing, out of a worker's reach, while the step reads it.
_kr_read_goes_first() {
  local marker="knowledge-review[what-agents-read-goes-first]"
  local cid="" said="" standing="" weight="" queue="" halves=""
  cid=$(_kr_neo4j_cid)
  if [ -z "$cid" ]; then
    warn "$marker NOT checked: no neo4j container of this stack" \
      "the weight a standing request is ordered by is read from the store, and no route carries it"
    return 0
  fi
  if [ -z "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ]; then
    warn "$marker NOT checked: SMOKE_REVIEW_LINES_HOST_PATH is unset" \
      "the step makes its own standing request by moving the fixture's main, and the checkout is not reachable"
    return 0
  fi
  said=$(_kr_move_main "$SMOKE_REVIEW_LINES_HOST_PATH")
  [ -n "$said" ] || said=$(_kr_analyse "$KR_PROJECT")
  [ -n "$said" ] || said=$(_kr_sweep)
  if [ -n "$said" ]; then
    # A declared skip, not a red: `main-moved-raises-a-code-task` above already judged this road.
    warn "$marker NOT checked: main could not be moved under U again: $said" \
      "the weight is read off a standing request, and the move that raises one did not happen"
    return 0
  fi
  standing=$(_kr_seconds "$cid" "$_KR_STANDING_REQUESTS" "$KR_U")
  if ! [[ "$standing" =~ ^[1-9][0-9]*$ ]]; then
    warn "$marker NOT checked: main moved under U and no request of U's stands (${standing})" \
      "there was nothing to weigh; on a stand that is the red of main-moved-raises-a-code-task above"
    return 0
  fi
  said=$(_kr_show named "reporting/service.py" "$KR_U")
  if [ -n "$said" ]; then
    _kr_fail "$marker" "$said"
    return 0
  fi
  weight=$(_kr_seconds "$cid" "$_KR_STANDING_WEIGHT" "$KR_U")
  if [ "$weight" != "0" ]; then
    _kr_fail "$marker" \
      "U was delivered and reported only by name, and its standing request weighs ${weight} — a name carries no stale text"
    return 0
  fi
  said=$(_kr_show whole "reporting/service.py" "$KR_U")
  if [ -n "$said" ]; then
    _kr_fail "$marker" "$said"
    return 0
  fi
  weight=$(_kr_seconds "$cid" "$_KR_STANDING_WEIGHT" "$KR_U")
  if ! [[ "$weight" =~ ^[1-9][0-9]*$ ]]; then
    _kr_fail "$marker" \
      "the hook showed U whole and its standing request weighs ${weight} — the queue would take it among what nobody read"
    return 0
  fi
  queue=$(smoke_curl -s "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review-settings" 2>/dev/null | _kr_py '
q = (d or {}).get("queue") or {}
read, days = q.get("read_waiting"), q.get("read_window_days")
print(f"{read} {days}" if isinstance(read, int) and read > 0 and isinstance(days, int) and days > 0 else "")')
  if [ -z "$queue" ]; then
    _kr_fail "$marker" \
      "a request about an entry agents were shown weighs $weight, and the settings page counts none read among what waits, or names no days"
    return 0
  fi
  # KR-27. A pair is answered long before this step, so its half was read while one stood
  # (`_kr_pair_moment`); U's code task stands now, kept by the code window. Without a pair raised
  # `pair-raised` above is already the red.
  said="$KR_KINDS_WITH_A_PAIR"
  [ -n "$said" ] || said=$(_kr_kinds_on_the_page waiting_code)
  if [ -n "$said" ]; then
    _kr_fail "$marker" "$said"
    return 0
  fi
  if [ -n "$KR_PAIR_MOMENT" ]; then
    halves="with a pair standing and with U's code task standing"
  else
    halves="with U's code task standing — with a pair standing it was not judged on this run"
  fi
  _kr_pass "$marker" \
    "U reported by name weighed 0; shown whole on the hook's road it weighs ${weight}; the settings page counts ${queue% *} read of the last ${queue#* } days, and splits what waits by kind $halves"
}

# `_kr_decision_is_not_re_reviewed` — invariant 3 live (R-KR-58, KR-7): a decision is not checked
# against code. Runs LAST, after every step that needs U's code task: it closes that task on purpose.
# Never returns non-zero.
_kr_decision_is_not_re_reviewed() {
  local cid="" planted="" standing="" closed="" said="" marks=""
  cid=$(_kr_neo4j_cid)
  if [ -z "$cid" ]; then
    warn "knowledge-review[a-decision-is-not-re-reviewed] NOT checked: no neo4j container of this stack" \
      "a verdict's kind is a reviewer's word and no route sets one, so the subject cannot be planted"
    return 0
  fi
  # The subject of the closing half has to be MADE, not hoped for: by this point the worker has
  # answered everything of U's, so a run that merely plants a decision has no standing task to
  # close and would judge the closing on whether the worker happened to be slow. Main moves once
  # more — the sweep raises U a code task, and the code window (KR-6) keeps it standing, out of the
  # worker's reach, until the plant below makes it a decision's.
  said=$(_kr_move_main "$SMOKE_REVIEW_LINES_HOST_PATH")
  [ -n "$said" ] || said=$(_kr_analyse "$KR_PROJECT")
  [ -n "$said" ] || said=$(_kr_sweep)
  if [ -n "$said" ]; then
    # A declared skip, not a red: an analysis that cannot run is a different defect, and
    # `main-moved-raises-a-code-task` above has already said so — one violation, one red.
    warn "knowledge-review[a-decision-is-not-re-reviewed] NOT checked: main could not be moved under U again: $said" \
      "the rule needs a code task standing on U's position, and the move that raises one did not happen"
    return 0
  fi
  standing=$(_kr_seconds "$cid" "$_KR_STANDING_CODE_TASKS")
  if [ "$standing" = "0" ] || [[ "$standing" != [0-9]* ]]; then
    warn "knowledge-review[a-decision-is-not-re-reviewed] NOT checked: main moved under U and no code task stands (${standing})" \
      "there is nothing for the rule to close; on a stand that is the red of main-moved-raises-a-code-task above"
    return 0
  fi
  planted=$(_kr_seconds "$cid" "$_KR_MAKE_A_DECISION")
  if [ "$planted" = "0" ] || [[ "$planted" != [0-9]* ]]; then
    warn "knowledge-review[a-decision-is-not-re-reviewed] NOT checked: U holds no position on main (${planted})" \
      "there was no position to make a decision of; on a stand that is the red of main-moved-raises-a-code-task above"
    return 0
  fi
  said=$(_kr_sweep)
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[a-decision-is-not-re-reviewed]" "the sweep after the plant did not finish: $said"
    return 0
  fi
  standing=$(_kr_seconds "$cid" "$_KR_STANDING_CODE_TASKS")
  closed=$(_kr_seconds "$cid" "$_KR_CLOSED_BY_KIND")
  if [ "$standing" != "0" ]; then
    _kr_fail "knowledge-review[a-decision-is-not-re-reviewed]" \
      "U's position on main is a decision and ${standing} code task(s) still wait for a reviewer — a decision has no answer the code can give"
    return 0
  fi
  if [ "$closed" = "0" ] || [[ "$closed" != [0-9]* ]]; then
    _kr_fail "knowledge-review[a-decision-is-not-re-reviewed]" \
      "U's standing code task was not closed with its cause (${closed} carry it) — a request left to rot reads as a queue nobody serves"
    return 0
  fi
  if [ -z "$(smoke_mcp_url)" ]; then
    warn "knowledge-review[a-decision-is-not-re-reviewed] NOT checked: SMOKE_MCP_URL is not set" \
      "the Read hook has a file's context rendered by the stand's mcp-server (HK-1.2), and the gate cannot name it"
    return 0
  fi
  # What the Read hook prints beside U on main: the stand's own render of the same read.
  marks=$(_kr_hook_text "reporting/service.py" main)
  said="${marks:0:240}"
  case "$marks" in
    *"This is a decision; the code under it has moved since it was checked"*) ;;
    *)
      _kr_fail "knowledge-review[a-decision-is-not-re-reviewed]" \
        "a reader of reporting/service.py on main is told ${said:-nothing} about U — a decision whose code moved must say so, never that review found it holding"
      return 0 ;;
  esac
  _kr_pass "knowledge-review[a-decision-is-not-re-reviewed]" \
    "main moved under U again, and once its position was a decision the sweep raised nothing, closed the ${closed} standing task(s) with their cause, and the reader is told the code under it moved"
}

# `_kr_code_window_waits` — U's code task is not due until a code window after the commit that
# raised it (KR-6). Read off the deadline the sweep WROTE: six hours cannot be waited out inside a
# gate, and lowering the window on the stand would put the gate on a configuration the product does
# not ship. Red when the request carries no deadline (-1), or one shorter than the window.
_kr_code_window_waits() {
  local cid waited
  cid=$(_kr_neo4j_cid)
  if [ -z "$cid" ]; then
    warn "knowledge-review[a-code-task-waits-for-the-code-window] NOT checked: no neo4j container of this stack" \
      "the deadline a raised request waits on is read from the store, and no route carries it"
    return 0
  fi
  waited=$(_kr_seconds "$cid" "$_KR_WAIT_FROM_EVENT")
  case "$waited" in
    error:*)
      _kr_fail "knowledge-review[a-code-task-waits-for-the-code-window]" "reading U's deadline failed: $waited"
      return 0 ;;
    none)
      warn "knowledge-review[a-code-task-waits-for-the-code-window] NOT checked: the store holds no standing code task for U" \
        "there was no deadline to read; on a stand that is the red of main-moved-raises-a-code-task above"
      return 0 ;;
  esac
  if [ "$waited" -lt "$(( KR_CODE_QUIET_WINDOW_S - 60 ))" ]; then
    _kr_fail "knowledge-review[a-code-task-waits-for-the-code-window]" \
      "U's code task may be taken ${waited} s after the commit that raised it, and the code window is ${KR_CODE_QUIET_WINDOW_S} s — a day of commits would be a day of reviews of one entry"
    return 0
  fi
  _kr_pass "knowledge-review[a-code-task-waits-for-the-code-window]" \
    "U's code task waits ${waited} s after its commit, the window being ${KR_CODE_QUIET_WINDOW_S} s"
}

# `_kr_asking_lifts_the_wait` — and a person asking for U makes it due at once (R-KR-53, invariant 6).
# Runs right after `_kr_ask_first`, which did the asking: a wait a person cannot see reads as their
# request being ignored. Red when the deadline of the code task the person asked for is still in the
# future; the task may already be answered, and that is no reason to skip it.
_kr_asking_lifts_the_wait() {
  local cid due
  cid=$(_kr_neo4j_cid)
  if [ -z "$cid" ]; then
    warn "knowledge-review[asking-lifts-the-code-wait] NOT checked: no neo4j container of this stack" \
      "the deadline a request waits on is read from the store, and no route carries it"
    return 0
  fi
  due=$(_kr_seconds "$cid" "$_KR_WAIT_FROM_NOW")
  case "$due" in
    error:*)
      _kr_fail "knowledge-review[asking-lifts-the-code-wait]" "reading U's deadline failed: $due"
      return 0 ;;
    none)
      warn "knowledge-review[asking-lifts-the-code-wait] NOT checked: the store holds no code task for U a person asked for" \
        "a-person-asks-first is the red for an ask that marked nothing"
      return 0 ;;
  esac
  if [ "$due" -lt 0 ]; then
    _kr_fail "knowledge-review[asking-lifts-the-code-wait]" \
      "a person asked for U and its code task still waits ${due#-} s — a request outside the budget must be outside the wait too"
    return 0
  fi
  _kr_pass "knowledge-review[asking-lifts-the-code-wait]" \
    "a person asked for U and its code task is due now (${due} s past its deadline)"
}

# `_kr_checked_entry` — S-4 with a checked entry (KC-2.27): U checked on main's moved code, then a
# line cut from it that moved past that code is reviewed, and its reader is told that review.
# `_kr_ask_first` — a person asks for U, whose code task the sweep has just raised, to be reviewed now
# (R-KR-53): the open request is marked first and outside the budget, an entry with no open request is
# named back, and the project's settings page counts what was asked. U's request is inside its quiet
# window here, so no run can have answered it yet. Red when: the route is missing (404), graph-service
# does not know the RPC (501), the request is not marked (U in `not_waiting`), or the settings page
# does not carry the count (`requested` absent or 0).
_kr_ask_first() {
  local body answer code reply said never="$KR_PROJECT::knowledge/note/smoke-never-raised" queue=""
  body=$(python3 -c 'import json, sys; print(json.dumps({"entry_fqns": sys.argv[1:]}))' "$KR_U" "$never")
  answer=$(smoke_curl -s -w '\n%{http_code}' -X POST -H "Content-Type: application/json" -d "$body" \
    "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review/requests" 2>/dev/null || printf '\n000')
  code="${answer##*$'\n'}"
  reply="${answer%$'\n'*}"
  if [ "$code" != "200" ]; then
    _kr_fail "knowledge-review[a-person-asks-first]" "asking for U's review answered HTTP $code: ${reply:0:300}"
    return 0
  fi
  said=$(printf '%s' "$reply" | _kr_py '
d = d or {}
print("" if d.get("requested") == [args[0]] and d.get("not_waiting") == [args[1]] else raw[:300])' "$KR_U" "$never")
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[a-person-asks-first]" "U's open request was not marked, or the never-raised entry not named back: $said"
    return 0
  fi
  queue=$(smoke_curl -s "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review-settings" 2>/dev/null \
    | _kr_py 'q = (d or {}).get("queue") or {}; print(q.get("requested") if q.get("requested") else "")')
  if [ -z "$queue" ]; then
    _kr_fail "knowledge-review[a-person-asks-first]" "U was asked for, and the settings page counts no request a person made"
    return 0
  fi
  _kr_pass "knowledge-review[a-person-asks-first]" \
    "U's open request is marked first and outside the budget, the never-raised entry is named back, the settings page counts $queue"
}

# `_kr_ask_again <marker>` — a person asks for U's open reviews to be taken now (R-KR-53). Used
# where the leg must wait out a code window it cannot wait out: a review raised by a MOVE OF CODE is
# not due for `KR_CODE_QUIET_WINDOW_S` (six hours, KR-6), and a gate cannot sit there. Asking is the
# product's own road past the wait, and `asking-lifts-the-code-wait` above has already PROVED on this
# very run that it lifts it — so this is a step the leg is entitled to take, not a knob it turns down.
# A refused ask is a declared WARNING, not a red: whether the verdict then arrives is judged by
# `<marker>` on its own, and a red here would make one defect (no request route) print twice.
# Never returns non-zero.
_kr_ask_again() {
  local marker="$1" entry="${2:-$KR_U}" code
  code=$(smoke_curl -s -o /dev/null -w '%{http_code}' -X POST -H "Content-Type: application/json" \
    -d "$(python3 -c 'import json, sys; print(json.dumps({"entry_fqns": [sys.argv[1]]}))' "$entry")" \
    "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review/requests" 2>/dev/null || printf '000')
  [ "$code" = "200" ] || warn "$marker: the code window was NOT lifted — asking for ${entry##*/} answered HTTP $code" \
    "a review raised by a move of code waits ${KR_CODE_QUIET_WINDOW_S} s (KR-6); if the verdict does not come, that is why"
}

# `_kr_first_tier <branch> <entry> <code|pair>` — which of a review's two tiers answered the FIRST
# task of that kind about that entry on <branch> (KR-8). It prints ONE of four answers, and they are
# not interchangeable:
#
#   short | agent   the answer names its tier
#   (silent)        the answer exists and its tier is empty — the defect KR-8 is about
#   (no row)        neither road holds an answer to such a task about it — nothing is known, and
#                   saying "no tier" here would be a claim about a verdict that was never found
#
# The first version printed "" for the last two alike, and the step then reported the live gate's
# real situation ("no row") as the other one ("names no tier") — the shape
# `a-metric-that-cannot-be-computed-says-so-and-never-reports-zero` forbids.
#
# An ANSWER, told by what its verdict says: every answer to a code task says whether the entry still
# holds (`still_holds`), every answer to a pair task names a `relation`, and neither says the other's
# (`knowledge_review._code_problem`, `_pair_problem`). The journal's other rows answer nothing — an
# undo is a person's action (verdict `{}`), and a check completed from git (tier `measured`, KR-14)
# or a verdict carried to a new commit (tier `carry`, KR-12) rewrites the verdict an earlier row
# applied, under `measured` or `carried`. The FIRST, because it is the only answer asked about the
# position as planted: an applied code verdict writes into the position the code its quotes lie in
# (KR-13), so a later task about the same entry is shown that code and the short call may settle it
# rightly.
#
# Both read live on 2026-10-24: the agent answered E at 18:03:45Z with main already moved under it,
# the sweep completed that check at 18:05:00Z, and the step, reading the newest row, reported the
# `measured` tier as having settled E.
#
# One road since KR-32: the journal lists an applied mark and a held verdict alike — a held row at
# the time its verdict was answered, with the verdict it holds — so no answer waits anywhere else.
_kr_first_tier() {
  _kr_journal "$1" "$2" | _kr_py '
entry, task = args
says = {"code": "still_holds", "pair": "relation"}[task]
deltas = ((d or {}).get("deltas") or []) if isinstance(d, dict) else []
answers = sorted(
    (r.get("applied_at") or "", r.get("tier") or "") for r in deltas
    if r.get("entry_fqn") == entry and (r.get("verdict") or {}).get(says)
)
print((answers[0][1] or "(silent)") if answers else "(no row)")' "$2" "$3"
}

# `_kr_ask_measured` — a person asks for the project's running measurement of its reviewer to be
# answered now (R-KR-20, R-KR-53). The answer must agree with the health page: the set it names is the
# set the page runs, and the page then says it was asked for; with no set running nothing is asked and
# the answer names none. Red when: the route is missing (404), graph-service does not know the RPC
# (501), the answer names another set than the page runs (or one where none runs), or a set asked for
# is not said to be asked on the page.
_kr_ask_measured() {
  local answer code reply running said asked
  running=$(_kr_health "$KR_PROJECT" | _kr_py '
c = (d or {}).get("calibration") or {}
print((c.get("fqn") or "") if c.get("state") == "running" else "")')
  answer=$(smoke_curl -s -w '\n%{http_code}' -X POST \
    "$BASE/api/v1/projects/$KR_PROJECT/knowledge-review/calibration/requests" 2>/dev/null || printf '\n000')
  code="${answer##*$'\n'}"
  reply="${answer%$'\n'*}"
  if [ "$code" != "200" ]; then
    _kr_fail "knowledge-review[a-measurement-is-asked-for]" "asking for the measurement answered HTTP $code: ${reply:0:300}"
    return 0
  fi
  said=$(printf '%s' "$reply" | _kr_py 'print("" if (d or {}).get("calibration_fqn") == args[0] else raw[:300])' "$running")
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[a-measurement-is-asked-for]" \
      "the answer names another set than the health page runs (${running:-none}): $said"
    return 0
  fi
  if [ -z "$running" ]; then
    _kr_pass "knowledge-review[a-measurement-is-asked-for]" "no set runs here, and the ask answered so and asked nothing"
    return 0
  fi
  asked=$(_kr_health "$KR_PROJECT" | _kr_py 'print(((d or {}).get("calibration") or {}).get("requested_at") or "")')
  if [ -z "$asked" ]; then
    _kr_fail "knowledge-review[a-measurement-is-asked-for]" "$running was asked for, and the health page does not say so"
    return 0
  fi
  _kr_pass "knowledge-review[a-measurement-is-asked-for]" \
    "the running set is asked for, outside the budget, and the health page says so ($asked)"
}

# `_kr_await_standing_u` — triggers the dispatch and waits, inside the budget the pair's verdicts get,
# until no code task of U's stands on main; prints what still stands then ("none" once nothing does), or
# why the store could not be read.
_kr_await_standing_u() {
  local said="" stood="" deadline=0
  said=$(_kr_trigger "$KR_DISPATCH_SCHEDULE")
  if [ -n "$said" ]; then
    printf 'error: %s' "$said"
    return 0
  fi
  deadline=$(( $(date +%s) + ${SMOKE_KNOWLEDGE_REVIEW_BUDGET:-1500} ))
  while :; do
    stood=$(_kr_store_text "$_KR_CODE_TASKS_OF")
    [ "$stood" != "none" ] || break
    case "$stood" in error:*|"no neo4j container"*) break ;; esac
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "${SMOKE_KNOWLEDGE_REVIEW_POLL:-10}"
  done
  printf '%s' "$stood"
}

_kr_checked_entry() {
  local said="" row="" before=0 after=0 before_old=0 after_old=0 budget="" deadline=0 answer="" verdict="" built=""
  local context="" moved="" print_before="" print_after="" stood="" raised=""
  local -a rows=()
  if [ -z "${SMOKE_REVIEW_LINES_HOST_PATH:-}" ]; then
    warn "knowledge-review S-4 with a checked entry NOT checked: SMOKE_REVIEW_LINES_HOST_PATH is unset" \
      "no host side of the lines fixture to move main in"
    return 0
  fi
  # Read BEFORE main moves: nothing can raise U's code task for the move earlier, and the hourly sweep
  # may land between the analysis and this leg's own sweep — read after the analysis, its raise would
  # read as «nothing raised» (seen live 2026-10-09: the 08:00 tick raised U's task, the leg's sweep
  # found it already raised).
  stood=$(_kr_store_text "$_KR_CODE_TASKS_OF")
  case "$stood" in
    "no neo4j container"*)
      warn "knowledge-review[main-moved-raises-a-code-task] NOT checked: no neo4j container of this stack" \
        "the code task a move of main raises is read from the store, and the road after it needs that task"
      return 0 ;;
    error:*)
      _kr_fail "knowledge-review[main-moved-raises-a-code-task]" "reading U's standing code tasks failed: $stood"
      return 0 ;;
  esac
  # A code task of U's standing now — the old base's, once 16zd moved main — is answered before main
  # moves, the same wait the pair's verdicts get: taken only after the analysis of the move, its verdict
  # would be about the moved code, nothing would be left to raise, and the step would be red on the right
  # product (KR-65, `knowledge/note/89f4718a280b48d9916322dfe8a2b33d`).
  if [ "$stood" != "none" ] && [ "${HOST_JOB_STATUS:-}" = "200" ]; then
    stood=$(_kr_await_standing_u)
    case "$stood" in
      none) ;;
      error:*)
        _kr_fail "knowledge-review[main-moved-raises-a-code-task]" "reading U's standing code tasks failed: $stood"
        return 0 ;;
      *)
        _kr_fail "knowledge-review[main-moved-raises-a-code-task]" \
          "U's code task standing before the move was not answered in ${SMOKE_KNOWLEDGE_REVIEW_BUDGET:-1500} s, so main was not moved under it: $stood"
        return 0 ;;
    esac
  fi
  row=$(_kr_health "$KR_PROJECT")
  before_old=$(_kr_raised "$row" old_base)
  # Read before main moves and after its analysis, for the red below to carry (KR-64).
  print_before=$(_kr_on_hand_fingerprint)
  said=$(_kr_move_main "$SMOKE_REVIEW_LINES_HOST_PATH")
  [ -n "$said" ] || said=$(_kr_analyse "$KR_PROJECT")
  print_after=$(_kr_on_hand_fingerprint)
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[main-moved-raises-a-code-task]" \
      "main did not move under U: $said — $(_kr_main_moved_facts "$print_before" "$print_after")"
    return 0
  fi
  # The commit the move made: U's code task is about it, and `checked-on-main` waits for a verdict
  # checked THERE — not for any verdict of U (see below).
  moved=$(git -C "$SMOKE_REVIEW_LINES_HOST_PATH" rev-parse main 2>/dev/null || echo "")
  said=$(_kr_sweep)
  row=$(_kr_health "$KR_PROJECT")
  after_old=$(_kr_raised "$row" old_base)
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[main-moved-raises-a-code-task]" \
      "the sweep after main moved did not finish: $said — $(_kr_main_moved_facts "$print_before" "$print_after")"
    return 0
  fi
  raised=$(_kr_code_tasks_raised_since "$stood")
  case "$raised" in
    error:*)
      _kr_fail "knowledge-review[main-moved-raises-a-code-task]" "reading U's standing code tasks failed: $raised"
      return 0 ;;
    "")
      _kr_fail "knowledge-review[main-moved-raises-a-code-task]" \
        "main's total_on_hand moved under U and was analysed again, and no code task was raised — U's code tasks standing before the move: $stood — $(_kr_main_moved_facts "$print_before" "$print_after") — health row: ${row:-none}"
      return 0 ;;
  esac
  _kr_pass "knowledge-review[main-moved-raises-a-code-task]" \
    "main's total_on_hand moved under U, and a code task stands for U that did not before the move: $raised"
  _kr_code_window_waits
  # Main's commit is newer than the entries now: those no review checked are the old base (KC-3.1).
  # Judged as the growth since the WRITES, where `a-save-queues-no-old-base` measured none — not as
  # the growth across this leg's own sweep. The reason `old_base` reads the base line's TIP COMMIT
  # TIME against the entry (`_old_base`, `code_predates_claim`), so any commit on main makes every
  # unchecked entry a candidate, and `OLD_BASE_SCOPE_CYPHER` raises each text once, whatever became
  # of that request. Section 16zd commits on main before this leg runs (its outlives step), so on a
  # stand with a host worker the pair's sweep has already queued them and this leg's own sweep finds
  # nothing left — the product's right answer, read as a failure by the gate of 2026-10-14.
  if [ "$after_old" -gt "$before_old" ]; then
    _kr_pass "knowledge-review[old-base-queued]" \
      "main's code is newer than the entries now, and the sweep queued $(( after_old - before_old )) entries no review checked"
  elif [ "$after_old" -gt "$KR_OLD_BASE_AT_PLANT" ]; then
    _kr_pass "knowledge-review[old-base-queued]" \
      "main's code moved past the entries before this step, and an earlier sweep of this run queued $(( after_old - KR_OLD_BASE_AT_PLANT )) entries no review checked — $KR_OLD_BASE_AT_PLANT stood queued at the writes"
  else
    _kr_fail "knowledge-review[old-base-queued]" \
      "main's code is newer than the entries now, and none without a verdict was queued as the old base ($KR_OLD_BASE_AT_PLANT at the writes) — health row: ${row:-none}"
  fi
  _kr_ask_first
  _kr_asking_lifts_the_wait
  _kr_ask_measured
  if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
    warn "knowledge-review[checked-on-main], [other-code-is-raised], [other-code-is-reviewed] NOT checked: section 15d found no host worker (HTTP ${HOST_JOB_STATUS:-none})" \
      "no reviewer answered U's code task, so U was checked on no code and S-4 with a checked entry was not reached"
    return 0
  fi

  # The verdict of THIS code task: checked on the commit the move made. Any verdict of U would do
  # for `_kr_line_verdicts`, and U may hold one already — its old-base task waits only the entry's
  # quiet window, and on 2026-10-24 the dispatch every two minutes answered it at 20:46Z on the code
  # before the move. The step then judged that answer as the code task's, while the task stood.
  if [ -z "$moved" ]; then
    _kr_fail "knowledge-review[checked-on-main]" \
      "main moved, and the commit it moved to could not be read from the fixture's checkout ($SMOKE_REVIEW_LINES_HOST_PATH)"
    return 0
  fi
  _kr_await main "$KR_U" "$moved"
  if [ -n "$KR_AWAIT_SHORT" ]; then
    _kr_fail "knowledge-review[checked-on-main]" "$KR_AWAIT_SHORT"
    return 0
  fi
  # What main's journal holds, not what the leg did: a held verdict checked nothing, and nothing
  # applies it (KR-32).
  mapfile -t rows <<<"$KR_AWAITED"
  _kr_held "${rows[@]}"
  read -r _ _ verdict _ <<<"${rows[0]:-}"
  if [ "$verdict" != "applied" ]; then
    _kr_fail "knowledge-review[checked-on-main]" \
      "U's verdict on main at ${moved:0:12} did not land — main's journal reads it as ${verdict:-nothing}${KR_HELD:+:$KR_HELD}"
    return 0
  fi
  _kr_pass "knowledge-review[checked-on-main]" \
    "U's code task on main has a verdict that applied itself: U is checked on main's code at ${moved:0:12}"
  KR_U_CHECKED_ON_MAIN=1

  said=$(_kr_push "$SMOKE_REVIEW_LINES_HOST_PATH" "$KR_CHECKED_LINE")
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[other-code-is-raised]" "the line could not be cut from the new main: ${said:0:200}"
    return 0
  fi
  budget="${SMOKE_BRANCH_PASS_BUDGET:-300}"
  deadline=$(( $(date +%s) + budget ))
  answer=$(_bp_press "$KR_PROJECT" "$deadline")
  verdict=$(_bp_ended_well "$answer" "$budget")
  # Read on the line as its developer does, and one more pass builds it (KR-20, `_kr_read_on_new_line`).
  [ -n "$verdict" ] || verdict=$(_kr_read_on_new_line "$KR_PROJECT" "$KR_REPO" "$KR_CHECKED_LINE" "$deadline" "$budget")
  while [ -z "$verdict" ]; do
    built=$(_kr_line_built "$KR_PROJECT" "$KR_CHECKED_LINE")
    [ "$built" != "yes" ] || break
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "${SMOKE_KNOWLEDGE_REVIEW_POLL:-5}"
  done
  if [ -n "$verdict" ] || [ "$built" != "yes" ]; then
    _kr_fail "knowledge-review[other-code-is-raised]" \
      "$KR_CHECKED_LINE was not built: ${verdict:-${built:-the listing could not be read} after ${budget} s}"
    return 0
  fi
  before=$(_kr_raised "$(_kr_health "$KR_PROJECT")" borrowed_code_differs)
  said=$(_kr_sweep)
  row=$(_kr_health "$KR_PROJECT")
  after=$(_kr_raised "$row" borrowed_code_differs)
  if [ -n "$said" ] || [ "$after" -le "$before" ]; then
    _kr_fail "knowledge-review[other-code-is-raised]" \
      "${said:-$KR_CHECKED_LINE moved past the code U was checked on, and no review was raised there} — health row: ${row:-none}"
    return 0
  fi
  _kr_pass "knowledge-review[other-code-is-raised]" \
    "$KR_CHECKED_LINE moved past the code U was checked on, and the sweep raised its review"

  # The review just raised is a code task, so it waits out the code window from the commit this line
  # stands on (KR-6) — six hours a gate cannot wait. A person asks for it, which lifts the wait.
  _kr_ask_again "knowledge-review[other-code-is-reviewed]"
  _kr_await "$KR_CHECKED_LINE" "$KR_U"
  if [ -n "$KR_AWAIT_SHORT" ]; then
    _kr_fail "knowledge-review[other-code-is-reviewed]" "$KR_AWAIT_SHORT"
    return 0
  fi
  mapfile -t rows <<<"$KR_AWAITED"
  _kr_held "${rows[@]}"
  context=$(_kr_context "reporting/service.py" "$KR_CHECKED_LINE")
  verdict=$(_kr_claim "$context" "$KR_U" | _kr_py '
label = ((d or {}).get("label") or {}) if isinstance(d, dict) else {}
if d is None:
    print("U did not arrive at all")
elif not str((d or {}).get("line") or "").endswith("/" + args[0]):
    print("U arrived with its position on %s, labelled %r — the review on %s did not reach the reader"
          % ((d or {}).get("line") or "no line", label.get("kind"), args[0]))
elif label.get("kind") in ("not_checked_on_code", "verified_on_other_code"):
    print("U arrived labelled %r on its own position there" % label.get("kind"))' "$KR_CHECKED_LINE")
  if [ -n "$KR_HELD" ] || [ -n "$verdict" ]; then
    _kr_fail "knowledge-review[other-code-is-reviewed]" \
      "${KR_HELD:+the verdict was held, and nothing applies it:$KR_HELD; }${verdict} — the hook's answer on $KR_CHECKED_LINE: ${context:0:300}"
    return 0
  fi
  _kr_pass "knowledge-review[other-code-is-reviewed]" \
    "a reader of reporting/service.py on $KR_CHECKED_LINE gets U as the review there found it ($(_kr_claim "$context" "$KR_U" | _kr_py 'print(((d or {}).get("label") or {}).get("kind") or "")'))"
  return 0
}

# The pair and the readers of the first line (S-1, R-KR-30). Never returns non-zero.
_kr_pair_half() {
  # The window plus a margin: it counts from the edit, and the plant notes its time after the writes.
  local quiet="${SMOKE_KNOWLEDGE_REVIEW_QUIET:-$(( KR_QUIET_WINDOW_S + 15 ))}" budget="${SMOKE_KNOWLEDGE_REVIEW_BUDGET:-1500}"
  local poll="${SMOKE_KNOWLEDGE_REVIEW_POLL:-10}" due=0 now=0 said="" deadline=0 row=""
  local state="" answer="" context="" claim_a=""
  local claim_b="" verdict="" missing="" tier="" pair_progress="" closed=""
  local -a rows=()

  # Before the quiet window passes, while no review of U can be due: see `_kr_other_line_reader`.
  _kr_other_line_reader
  # An entry is compared with its neighbours only after it has been quiet for the window.
  due=$(( KR_PLANTED_AT + quiet ))
  now=$(date +%s)
  if [ "$now" -lt "$due" ]; then
    c yellow "        waiting $(( due - now )) s for the entries' quiet window to pass"
    sleep "$(( due - now ))"
  fi
  KR_PAIR_RAISED=""
  KR_KINDS_WITH_A_PAIR=""
  KR_PAIR_MOMENT=""
  KR_PAIR_UNREAD=""
  # KR-27's half is looked for from the START of this sweep (`_kr_pair_moment`): the sweep runs tens of
  # seconds over a whole install, and the dispatch that fires every two minutes took and answered the
  # pairs inside it (live 2026-11-23) — read after its end, the page rightly said none waits.
  _kr_sweep_watching _kr_pair_moment
  said="$KR_SWEEP_SAID"
  row=$(_kr_health "$KR_PROJECT")
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[pair-raised]" "the sweep after the quiet window did not finish: $said"
  elif [ "$(_kr_raised "$row" similar_entry)" -lt 1 ]; then
    _kr_fail "knowledge-review[pair-raised]" \
      "after the quiet window no pair task was raised for the new entries — B names A and says it replaces it — health row: ${row:-none}"
  else
    KR_PAIR_RAISED="yes"
    _kr_pass "knowledge-review[pair-raised]" \
      "the sweep compared the new entries with their neighbours and raised $(_kr_raised "$row" similar_entry) pair task(s)"
  fi
  if [ "$KR_PAIR_RAISED" != "yes" ]; then
    c yellow "        no pair was raised for the leg to wait on — verdicts are not evaluated on this run"
    return 0
  fi
  # KR-27, reported in `_kr_read_goes_first`. One more look: the pair may be the last thing the sweep
  # raised, after the last look taken while it ran.
  _kr_pair_moment
  [ -n "$KR_PAIR_MOMENT" ] || _kr_pair_unjudged

  said=$(_kr_trigger "$KR_DISPATCH_SCHEDULE")
  if [ -n "$said" ]; then
    _kr_fail "knowledge-review[verdict-reached]" "$said"
    return 0
  fi
  deadline=$(( $(date +%s) + budget ))

  # Verdicts are awaited whatever 15d said: its red may have another cause than a missing worker,
  # and a reviewer that answers here answers the question. Without one — 15d is red then — the
  # loop also ends on the page saying so, and what R-KR-36 promises is that page's word.
  state=""
  while :; do
    mapfile -t rows < <(_kr_verdicts)
    missing=$(_kr_missing "${rows[@]}")
    [ -n "$missing" ] || break
    if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
      row=$(_kr_health "$KR_PROJECT")
      state=$(printf '%s' "$row" | _kr_py 'print((d or {}).get("state") or "")')
      [ "$state" != "waiting_for_worker" ] || break
    fi
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "$poll"
  done
  if [ -n "$missing" ] && [ "${HOST_JOB_STATUS:-}" != "200" ]; then
    if [ "$state" = "waiting_for_worker" ] \
        && [ -n "$(printf '%s' "$row" | _kr_py 'print((d or {}).get("state_reason") or "")')" ]; then
      _kr_pass "knowledge-review[says-why-it-waits]" \
        "with no host worker the page says review is not working: $(printf '%s' "$row" | _kr_py 'print(d["state_reason"][:160])')"
    else
      _kr_fail "knowledge-review[says-why-it-waits]" \
        "section 15d found no host worker, no verdict came, and after ${budget} s the page does not say review waits for one — health row: ${row:-none}"
    fi
    warn "knowledge-review verdicts NOT checked: section 15d found no host worker (HTTP ${HOST_JOB_STATUS:-none})" \
      "no reviewer answered, so nothing was applied or delivered on this run"
    return 0
  fi
  if [ -n "$missing" ]; then
    row=$(_kr_health "$KR_PROJECT")
    _kr_fail "knowledge-review[verdict-reached]" "after ${budget} s $missing — health row: ${row:-none}"
    return 0
  fi
  _kr_pass "knowledge-review[verdict-reached]" "every verdict the leg waits for came ($(printf '%s; ' "${rows[@]}"))"

  # KR-65: a review asks each task of the tier its kind names — a pair of the SHORT CALL, one model with
  # no tools over the two texts, and nothing after it. So the pair's verdict must say "short". A pair
  # the queue closed at its lease has no verdict. A's code answer can arrive before that closure.
  while :; do
    tier=$(_kr_first_tier main "$KR_B" pair)
    [ "$tier" = "(no row)" ] || break
    pair_progress=$(_kr_pair_progress)
    case "$pair_progress" in
      pending|leased|answered) ;;
      *) closed="$pair_progress"; break ;;
    esac
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "$poll"
  done
  [ -z "$closed" ] || tier="(closed)"
  case "$tier" in
    short)
      _kr_pass "knowledge-review[short-call-answered]" \
        "the pair «B replaces A» was answered by the short call, and the page says so"
      ;;
    "(closed)")
      warn "knowledge-review[short-call-answered] NOT judged: $closed" \
        "A's own code task set A aside before the pair was leased (R-KR-49), so no model was asked about «B replaces A» and there is no tier to read"
      ;;
    "(no row)")
      _kr_fail "knowledge-review[short-call-answered]" \
        "no journal row names a relation for B, so the tier could not be read (pair request state: ${pair_progress:-unobserved})"
      ;;
    "(silent)")
      _kr_fail "knowledge-review[short-call-answered]" \
        "the verdict about B names no tier: a reader cannot tell the call that costs ~27 000 input tokens a task from the one that costs ~178 500 (KR-8)"
      ;;
    *)
      _kr_fail "knowledge-review[short-call-answered]" \
        "the pair «B replaces A» was answered by the '$tier' tier — a pair task is the short call's and has no second tier (KR-65)"
      ;;
  esac

  # KR-32: nobody applies a verdict, so each one the leg waited for applied itself — the leg's project
  # names no second opinion, so none is held; a held one would wait for nobody, for ever.
  _kr_held "${rows[@]}"
  if [ -n "$KR_HELD" ]; then
    _kr_fail "knowledge-review[applied-on-its-own]" \
      "a verdict the leg waited for was held, and nothing applies a held verdict (KR-32):$KR_HELD"
  else
    _kr_pass "knowledge-review[applied-on-its-own]" \
      "every verdict the leg waited for applied itself and stands in main's journal ($(printf '%s; ' "${rows[@]}"))"
  fi

  context=$(_kr_context "inventory/models.py" "main")
  claim_a=$(_kr_claim "$context" "$KR_A")
  claim_b=$(_kr_claim "$context" "$KR_B")
  verdict=$(printf '%s\n%s' "$claim_a" "$claim_b" | python3 -c '
import json, sys
a_text, _, b_text = sys.stdin.read().partition("\n")
a_fqn, b_fqn = sys.argv[1], sys.argv[2]
def load(text):
    return None if text.strip() == "absent" else json.loads(text or "{}")
a, b = load(a_text), load(b_text.strip())
if not b or b.get("standing") != "current":
    print("B arrived %s" % ("not at all" if b is None else "as a %s position" % (b.get("standing") or "body with no position")))
elif a is not None and a.get("standing") != "superseded":
    print("A still arrives as a %s position beside B" % (a.get("standing") or "body with no position"))
elif a is not None and b_fqn not in {r.get("fqn") for r in a.get("replaced_by") or []}:
    print("A arrives superseded but does not name B as what replaced it")
elif a_fqn not in {r.get("fqn") for r in b.get("replaces") or []}:
    print("B does not name A as the approach it replaced — the reviewer did not read B as replacing A")
else:
    # KR-42: a verdict «replaces» is refused without `what` (knowledge_review._pair_problem), and the
    # product writes it on the edge both sides read (KR-41) — so its words must reach the reader.
    rows = [r for r in (a or {}).get("replaced_by") or [] if r.get("fqn") == b_fqn]
    rows += [r for r in b.get("replaces") or [] if r.get("fqn") == a_fqn]
    if not all(str(r.get("wording") or "").strip() for r in rows):
        print("the supersession reached the reader without the reviewer\x27s words about what B supersedes")' \
    "$KR_A" "$KR_B" 2>/dev/null || echo "the hook's answer could not be read")
  if [ -n "$verdict" ] && [ -n "$closed" ]; then
    warn "knowledge-review[superseded-carries-the-reviewer-s-words] NOT judged: $closed" \
      "no supersession of A by B was asked about, so A standing beside B is not a lie the leg can name"
  elif [ -n "$verdict" ]; then
    _kr_fail "knowledge-review[superseded-carries-the-reviewer-s-words]" "$verdict — the hook's answer: ${context:0:300}"
  else
    _kr_pass "knowledge-review[superseded-carries-the-reviewer-s-words]" \
      "a reader of inventory/models.py is told B, and A only as what B superseded, in the reviewer's words"
  fi
  return 0
}

# `_kr_other_line_reader` — a reader on the other line is told U was checked on no code: the line's
# code differs from the code U was written on, and nothing a review found stands behind U there.
#
# The subject is an entry NO review checked, and it is built by the product's own window: the step
# is asked before the entries' quiet window passes, and U's code task — the old base's, raised once
# section 16zd moved main — waits only that window (`claim_reviews._not_before`, R-KR-01). Asked
# after it, the dispatch that runs every two minutes may have answered U first: on 2026-10-24 it took
# U at 20:46:01Z, eleven seconds before this step, which then read U's true label,
# `verified_on_other_code`, as a lie. So the premise is READ, after the reader is asked: with an
# answer to U's code task already on main, U holding on other code is the right answer, and the
# unchecked reader is declared not verified rather than judged. `verified_on_code` is red either
# way — this line's code differs from any U can have been checked on.
_kr_other_line_reader() {
  local context="" kind="" checked="" verdict=""
  if [ "$KR_OTHER_LINE_BUILT" != "yes" ]; then
    warn "knowledge-review[other-code-reader-is-not-told-verified] NOT checked: $KR_OTHER_LINE_BUILT" \
      "a reader on a line with other code was not asked about"
    return 0
  fi
  context=$(_kr_context "reporting/service.py" "$KR_OTHER_LINE")
  kind=$(_kr_claim "$context" "$KR_U" | _kr_py '
print("(absent)" if d is None else ((d.get("label") or {}).get("kind") or "no position") if isinstance(d, dict) else "(absent)")')
  # After the read: an answer only ever arrives, so none here means none when the reader asked.
  checked=$(_kr_first_tier main "$KR_U" code)
  case "$kind" in
    "(absent)") verdict="U did not arrive at all" ;;
    verified_on_code) verdict="U arrived labelled 'verified_on_code' on a line whose code differs from any U was checked on" ;;
    verified_on_other_code)
      if [ "$checked" = "(no row)" ]; then
        verdict="U arrived labelled 'verified_on_other_code' though no review checked it on any code"
      else
        c yellow "        SKIP  knowledge-review[other-code-reader-is-not-told-verified] — U was checked on main before the reader asked (answered by the '$checked' tier) and is told it holds on other code, which is right; that a reader of an entry no review checked is not told verified is NOT verified on this run"
        return 0
      fi
      ;;
  esac
  if [ -n "$verdict" ]; then
    _kr_fail "knowledge-review[other-code-reader-is-not-told-verified]" "$verdict — the hook's answer on $KR_OTHER_LINE: ${context:0:300}"
  else
    _kr_pass "knowledge-review[other-code-reader-is-not-told-verified]" \
      "a reader on $KR_OTHER_LINE gets U as checked on no code ($kind)"
  fi
  return 0
}
