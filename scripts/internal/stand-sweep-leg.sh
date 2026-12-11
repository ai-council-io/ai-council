#!/usr/bin/env bash
# Gate leg 16s — the orphan-stand sweep: a task's HOME is not a stand, and a refusal names its id.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL counters
# this file increments, and called from inside the workspace section where a REAL stand exists.
#
# ## What this exists to catch
#
# A task owns two directories, and they are siblings (ADR-084):
#
#   <work_dir>/task-<id>          the stand — the worktree a person reviews
#   <work_dir>/task-<id>.claude   the task's private agent home (plans, projects, todos)
#
# Three listings in the agent each cut the `task-` prefix themselves, so every one of them read
# the home as a stand whose id is `<id>.claude`. The sweep asked Council about that; state-service
# refused the malformed UUID (2344 times), the agent-gateway handler raised (586 times), and
# because an unanswered question reclaims nothing BY DESIGN, **no orphan stand on that VM had been
# reclaimed since 2026-09-11** and no finished task's container stack had been stopped. Eight
# failures an hour, indefinitely, and the gateway log named no id — it lived in another service's.
#
# ## The two halves, and both are real here
#
# * the DISK half — the production listing (`council_agent.work_dir_layout`) is run over the stand
#   the fake agent really built, beside a planted home and a planted non-id;
# * the WIRE half — the REAL `filter_live_tasks` op goes out over the live ControlChannel
#   (`--ask-live-dir`, see fake_agent.py) to agent-gateway and state-service.
#
# What is NOT exercised: `reclaim_stands_without_tasks` itself, which lives in a module carrying
# the whole VM runtime. Its decisions are pinned in
# tests/unit/test_council_agent/test_a_stand_without_a_task_is_reclaimed.py against the production
# listing, and the mutation that restores the old prefix-cutting turns them red.
#
# ## Markers
#
#   sweep[home-not-a-stand]   the listing reports one task for a stand + its home + a non-id
#   sweep[live-answered]      Council vouches for the live task
#   sweep[dead-omitted]       an id naming no task is left out — the sweep's licence to reclaim
#   sweep[malformed-named]    a refusal names the id that caused it, instead of a bare status
#
# Returns 0 ALWAYS, like every other leg: this runs under the smoke's `set -euo pipefail`.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# Ask Council through the agent's live channel. Prints the JSON answer, or "" on a timeout.
_sweep_ask_council() {
  local ask_dir="$1" budget="$2"; shift 2
  local deadline
  rm -f "$ask_dir/.ask-live.result"
  printf '%s\n' "$@" > "$ask_dir/.ask-live"
  deadline=$(( $(date +%s) + budget ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if [ -f "$ask_dir/.ask-live.result" ]; then
      cat "$ask_dir/.ask-live.result"
      return 0
    fi
    sleep 1
  done
  echo ""
}

# yes / no / unreadable — whether the answer's `live` list names this id.
_sweep_answer_has() {
  local task_id="$1" body="$2"
  python3 -c '
import json, sys
try:
    answer = json.loads(sys.stdin.read())
except ValueError:
    print("unreadable")
    raise SystemExit(0)
if "error" in answer:
    print("refused")
    raise SystemExit(0)
print("yes" if sys.argv[1] in (answer.get("live") or []) else "no")
' "$task_id" <<<"$body" 2>/dev/null || echo unreadable
}

stand_sweep_leg() {
  local stands="$1" task_id="$2"
  local budget="${SMOKE_SWEEP_BUDGET:-60}"

  echo ""
  echo "--- 16s. Orphan-stand sweep: a task's home is not a stand, and a refusal names its id ---"

  if [ -z "$stands" ] || [ ! -d "$stands/task-$task_id" ]; then
    warn "stand sweep leg skipped" \
      "no real stand at $stands/task-$task_id — the sweep's disk and wire halves were NOT verified"
    return 0
  fi

  # The production shape, on the real stand the agent built: its home beside it, plus a name that
  # is not an id at all (a suffixed leftover). Both are what the old listing turned into ids.
  mkdir -p "$stands/task-$task_id.claude/projects" "$stands/task-$task_id.bak" 2>/dev/null || true

  local listed
  listed=$(uv run python -c '
import sys
from pathlib import Path

from council_agent.work_dir_layout import tasks_on_disk

print(",".join(task.task_id for task in tasks_on_disk(Path(sys.argv[1]))))
' "$stands" 2>/dev/null || echo "__unreadable__")

  if [ "$listed" = "$task_id" ]; then
    c green "  PASS  sweep[home-not-a-stand]: the disk reports one task ($task_id) for a stand, its home and a non-id"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  sweep[home-not-a-stand]: the listing reported '$listed' — expected exactly '$task_id'"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - sweep[home-not-a-stand]: listing reported '$listed'"
  fi

  # The wire half. A dead id that is a real UUID: Council can answer about it and must leave it
  # out, which is the sweep's whole licence to reclaim.
  local dead answer verdict
  dead="00000000-0000-4000-8000-$(printf '%012d' "$(( RANDOM * 1000 + RANDOM ))")"
  answer=$(_sweep_ask_council "$stands" "$budget" "$task_id" "$dead")
  if [ -z "$answer" ]; then
    warn "stand sweep leg: Council was never asked" \
      "no answer within ${budget}s — the agent may not be running with --ask-live-dir; the wire half was NOT verified"
    return 0
  fi

  verdict=$(_sweep_answer_has "$task_id" "$answer")
  if [ "$verdict" = "yes" ]; then
    c green "  PASS  sweep[live-answered]: Council vouches for the live task"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  sweep[live-answered]: the live task was $verdict in Council's answer: $answer"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - sweep[live-answered]: $verdict ($answer)"
  fi

  verdict=$(_sweep_answer_has "$dead" "$answer")
  if [ "$verdict" = "no" ]; then
    c green "  PASS  sweep[dead-omitted]: an id naming no task is left out of the live subset"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  sweep[dead-omitted]: a task that does not exist came back as $verdict: $answer"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - sweep[dead-omitted]: $verdict ($answer)"
  fi

  # The id production actually sent. The answer MUST fail — an omission is an instruction to
  # delete — and the failure must name the id, which is what nobody could read on production.
  local malformed refusal
  malformed="$task_id.claude"
  refusal=$(_sweep_ask_council "$stands" "$budget" "$malformed")
  if python3 -c '
import json, sys
try:
    answer = json.loads(sys.stdin.read())
except ValueError:
    raise SystemExit(1)
raise SystemExit(0 if sys.argv[1] in (answer.get("error") or "") else 1)
' "$malformed" <<<"$refusal" 2>/dev/null; then
    c green "  PASS  sweep[malformed-named]: the refusal names the id that caused it"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  sweep[malformed-named]: the refusal does not name '$malformed': $refusal"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - sweep[malformed-named]: $refusal"
  fi

  rm -rf "$stands/task-$task_id.bak"
  return 0
}
