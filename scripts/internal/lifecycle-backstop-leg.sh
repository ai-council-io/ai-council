#!/usr/bin/env bash
# Gate leg 17b — a delete leaves workflows behind, and something is armed to end each kind.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL counters
# this file increments, and called from section 17, after this run has deleted what it created —
# the workspace leg's task among it.
#
# ## What this exists to catch
#
# Deleting a task, by DELETE /tasks/{id} or together with its project, does not end the task's
# `task-lifecycle-<id>` workflow: it stays Running in Temporal. The only thing that ends it is the
# orphan sweep (T14.3), a Temporal schedule the orchestrator creates at start-up. It shipped
# switched off, and nobody switched it on: 2026-09-23, 258 orphans on the local stand — every
# smoke run left one — and 1 on production (ADR-145). Nothing failed and nothing alarmed: a
# schedule that was never created has no lateness for `schedule_liveness.py` to report, and that
# module says so about itself.
#
# Deleting a PROJECT does the same to its immortal `analysis-queue-<project_id>` workflow (ADR-052):
# 166 of 194 running queues on the local stand belonged to deleted projects, 2026-09-24. Its sweep
# (ADR-164) ships on from the start, and this leg keeps it that way.
#
# ## What it asserts
#
#   backstop[armed]         the lifecycle sweep's schedule is LISTED, is not paused, starts the
#                           sweep workflow, and has a next action time. "Has a next action" is the
#                           same test the orchestrator's own schedule watchdog applies
#                           (`_earliest_action`).
#   backstop[queue-armed]   the same four facts for the analysis-queue sweep.
#
# One row per backstop in `_BACKSTOPS`; the offline test checks the ids against main.py's constants.
#
# Read with `temporal schedule list`, never `describe`: describe sends the scheduler workflow a
# refresh signal and wakes the very thing it is asked about.
#
# ## What it does NOT see
#
# The termination itself. The sweep ends only a workflow older than its age floor (an hour by
# default) whose task row is gone, and this run's workflow is minutes old — so the leg proves the
# backstop is ARMED, not that it fired. Firing is pinned by the activity's own tests
# (tests/unit/test_orchestrator/test_task_lifecycle_reconciliation*.py) and was measured live on
# the stand on 2026-09-23 (ADR-145).
#
# ## Skips, declared and never silent
#
# No docker on the host, no temporal container of this stack, or a listing the CLI could not
# produce: the schedule was not read, and the leg says that it was not. None of the three depends
# on the switch this leg is about, so a skip cannot hide the defect it exists to catch. An EMPTY
# listing counts as unread too — the orchestrator creates more than a dozen schedules, so "no
# schedules at all" is a broken instrument, not a missing sweep.
#
# How to see it red: `AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED=false` (or
# `AI_COUNCIL_ANALYSIS_QUEUE_RECONCILIATION_ENABLED=false`) on the orchestrator — the schedule is then
# removed at start-up — or pause either schedule in the Temporal UI. Offline:
# tests/unit/test_release_gate/test_the_lifecycle_backstop_leg_sees_an_unarmed_sweep.py.
#
# Returns 0 ALWAYS, like every other leg: this runs under the smoke's `set -euo pipefail`.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# schedule id | sweep workflow | switch that removes it | marker | what then runs forever
_BACKSTOPS=(
  "task-lifecycle-reconciliation|TaskLifecycleReconciliationSweepWorkflow|AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED|backstop[armed]|a deleted task's workflow now runs forever"
  "analysis-queue-reconciliation|AnalysisQueueReconciliationSweepWorkflow|AI_COUNCIL_ANALYSIS_QUEUE_RECONCILIATION_ENABLED|backstop[queue-armed]|a deleted project's analysis queue now runs forever"
)
_BACKSTOP_IDS="task-lifecycle-reconciliation, analysis-queue-reconciliation"

# armed <next> | absent | paused | starts:<workflow> | idle | unreadable — for one schedule id.
_backstop_verdict() {
  python3 -c '
import json, sys
schedule_id, workflow = sys.argv[1], sys.argv[2]
try:
    rows = json.loads(sys.stdin.read() or "null")
except ValueError:
    rows = None
if not isinstance(rows, list) or not rows:
    print("unreadable")
    raise SystemExit(0)
for row in rows:
    if not isinstance(row, dict) or row.get("scheduleId") != schedule_id:
        continue
    info = row.get("info") or {}
    if info.get("paused"):
        print("paused")
    elif ((info.get("workflowType") or {}).get("name") or "") != workflow:
        print("starts:" + (((info.get("workflowType") or {}).get("name")) or "nothing"))
    elif not info.get("futureActionTimes"):
        print("idle")
    else:
        print("armed " + str(info["futureActionTimes"][0]))
    raise SystemExit(0)
print("absent")
' "$1" "$2" 2>/dev/null || echo unreadable
}

lifecycle_backstop_leg() {
  local namespace="${SMOKE_TEMPORAL_NAMESPACE:-ai-council}"
  local cid="" ip="" listing="" verdict="" row="" id="" workflow="" switch="" marker="" consequence=""
  local -a cids=() ips=()

  # A declared SKIP, not a WARN, like the hooks-install leg: the switch is somebody's deliberate
  # choice, and the whole-smoke offline fixture that switches this leg off counts warnings exactly.
  if [ "${SMOKE_LIFECYCLE_BACKSTOP_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  lifecycle backstop leg (SMOKE_LIFECYCLE_BACKSTOP_LEG=0) — that what a delete leaves behind has something armed to end it is NOT verified on this run"
    return 0
  fi
  if ! command -v docker >/dev/null 2>&1; then
    warn "backstop[armed] NOT checked: no docker on this host" \
      "the orphan sweeps' schedules ($_BACKSTOP_IDS) were not read"
    return 0
  fi
  mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=temporal" 2>/dev/null || true)
  cid="${cids[0]:-}"
  if [ -z "$cid" ]; then
    warn "backstop[armed] NOT checked: no temporal container of this stack" \
      "the orphan sweeps' schedules ($_BACKSTOP_IDS) were not read"
    return 0
  fi
  # 127.0.0.1 is refused inside that container; the CLI must dial the container's own address.
  read -r -a ips <<<"$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$cid" 2>/dev/null || true)"
  ip="${ips[0]:-}"
  if [ -n "$ip" ]; then
    listing="$(docker exec "$cid" temporal --address "$ip:7233" --namespace "$namespace" \
      schedule list --output json 2>/dev/null || true)"
  fi
  # One listing answers for every backstop, so an unreadable one is ONE declared warning.
  if [ "$(_backstop_verdict "" "" <<<"$listing")" = "unreadable" ]; then
    warn "backstop[armed] NOT checked: the schedule listing could not be read" \
      "temporal schedule list in container ${cid:0:12} (namespace $namespace) gave no schedules"
    return 0
  fi

  for row in "${_BACKSTOPS[@]}"; do
    IFS='|' read -r id workflow switch marker consequence <<<"$row"
    verdict="$(_backstop_verdict "$id" "$workflow" <<<"$listing")"
    case "$verdict" in
      armed\ *)
        c green "  PASS  $marker — $id next fires ${verdict#armed }"
        PASS=$((PASS + 1))
        ;;
      *)
        local cause
        case "$verdict" in
          absent) cause="the schedule does not exist — the orchestrator did not create it ($switch?)" ;;
          paused) cause="the schedule is paused" ;;
          idle)   cause="the schedule has no next action time" ;;
          unreadable) cause="the listing could not be judged for $id" ;;
          *)      cause="the schedule ${verdict/starts:/starts } instead of $workflow" ;;
        esac
        c red "  FAIL  $marker — $cause; $consequence"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - $marker: $cause"
        ;;
    esac
  done
  return 0
}
