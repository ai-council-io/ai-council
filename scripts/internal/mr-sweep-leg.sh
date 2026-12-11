#!/usr/bin/env bash
# 16n — the MR sweep's last look reaches the review page (ADR-147).
#
# Sourced by e2e-smoke.sh and never run alone: it reads BASE, smoke_curl, c, warn and the
# PASS/FAIL/WARN/ERRORS counters the gate owns. Called from section 16n while the smoke's
# project is WATCHED — 16n switches watching on before it and off after it.
#
# ## Why 16n's switch assertions do not already say this
#
# They pin the switch: the moment is stamped and reaches the project. Nothing in them says the
# sweep ever LOOKED at a watched project, or that a look reaches the page an administrator
# reads. Until ADR-147 the sweep's output lived only in Temporal's history, so a switch that is
# on and a sweep that does nothing looked the same from inside the product.
#
# ## What is asserted
#
#   mr-sweep[looked]             the sweep looked at the project SINCE watching began, inside
#                                the budget. It is started by its own schedule (`temporal
#                                schedule trigger`, the road the product runs every few minutes),
#                                never by a hand-started workflow.
#   mr-sweep[names-the-repository]
#                                every repository in the look is `no_forge`, and there is at
#                                least one. The smoke's project holds one local repository, and
#                                a look that reached it has exactly one right thing to say about
#                                it. Deliberately not "the list is non-empty": an unreadable or
#                                misclassified repository is the defect, and only its state
#                                shows it.
#   mr-sweep[finished]           the pass over the project finished — `failure` is empty.
#
# ## The skip, and why it is not the biased kind
#
# The leg triggers the schedule by `docker exec` into the stack's temporal container. No docker,
# no container, or a refused trigger → a declared WARN naming what was not checked. Each is a
# property of the gate's environment, never of the sweep, so none can switch the leg off where
# the sweep breaks. `SMOKE_MR_SWEEP_LEG=0` is a SKIP.
#
# ## TO SEE IT RED — both seen on the development stand, 2026-09-23
#
#   SMOKE_MR_SWEEP_BUDGET=0      mr-sweep[looked]: "no look since watching began inside 0 s" —
#                                the triggered tick needs a few seconds to write its record
#   an orchestrator that writes no record (the code before ADR-147)
#                                mr-sweep[looked] red the same way, with the page's own answer
#                                ("swept": false) printed
#
# ## A tick already running is not a red — measured 2026-09-24
#
# The full gate went red on mr-sweep[looked] with the sweep healthy. Watching was switched on at
# 18:25:09.8 and the trigger landed at 18:25:10.2, while the scheduled 18:25:00 tick was still
# waiting 17 s on a forge (`list_open_mrs_for_repo`). `temporal schedule trigger` defaults to
# `--overlap-policy Skip`: the scheduler's history shows `WatchWorkflow` and no `StartWorkflow`, so
# the trigger was dropped with exit 0, and the next tick came after the budget. The trigger now
# says `BufferOne`. Offline: TestATickAlreadyRunning in
# tests/unit/test_release_gate/test_the_mr_sweep_leg_sees_a_sweep_that_never_looked.py.

_MR_SWEEP_SCHEDULE_ID="mr-review-sweep"

# Reads the sweep's JSON answer on stdin; $1 is the moment watching began (ISO-8601). Prints
#   looked|<repositories>|<no_forge repositories>|<failure>    a look since watching began
#   not-yet                                                     no look, or one from before
#   unreadable                                                  not an answer of this route
_mr_sweep_look() {
  python3 -c '
import json, sys
from datetime import datetime

since = sys.argv[1]
try:
    d = json.loads(sys.stdin.read() or "null")
except ValueError:
    print("unreadable")
    raise SystemExit(0)
if not isinstance(d, dict) or "swept" not in d:
    print("unreadable")
    raise SystemExit(0)

def at(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))

if not d.get("swept") or not d.get("swept_at") or (since and at(d["swept_at"]) < at(since)):
    print("not-yet")
    raise SystemExit(0)
repos = d.get("repositories") or []
no_forge = sum(1 for r in repos if isinstance(r, dict) and r.get("state") == "no_forge")
failure = " ".join(str(d.get("failure") or "").split())
print(f"looked|{len(repos)}|{no_forge}|{failure}")
' "$1" 2>/dev/null || echo unreadable
}

# Prints "triggered", or the reason the schedule could not be started from here.
_mr_sweep_trigger() {
  local cid="" ip=""
  local -a cids=() ips=()
  if ! command -v docker >/dev/null 2>&1; then
    echo "no docker on this host"
    return 0
  fi
  mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=temporal" 2>/dev/null || true)
  cid="${cids[0]:-}"
  if [ -z "$cid" ]; then
    echo "no temporal container of this stack"
    return 0
  fi
  # 127.0.0.1 is refused inside that container; the CLI must dial the container's own address.
  read -r -a ips <<<"$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$cid" 2>/dev/null || true)"
  ip="${ips[0]:-}"
  if [ -z "$ip" ]; then
    echo "the temporal container has no address"
    return 0
  fi
  # BufferOne, never the CLI's default Skip: a trigger landing while the schedule's own tick is
  # still running is otherwise dropped with exit 0 — and that tick listed the watched projects
  # before this leg switched watching on, so no look would come until the next interval.
  # BufferOne starts the triggered pass right after the running one and leaves the running one
  # alone (CancelOther/TerminateOther would stop a pass the product started).
  if docker exec "$cid" temporal --address "$ip:7233" --namespace "${SMOKE_TEMPORAL_NAMESPACE:-ai-council}" \
      schedule trigger --schedule-id "$_MR_SWEEP_SCHEDULE_ID" --overlap-policy BufferOne \
      >/dev/null 2>&1; then
    echo triggered
  else
    echo "temporal did not trigger the $_MR_SWEEP_SCHEDULE_ID schedule"
  fi
}

mr_sweep_leg() {
  local project_id="$1" since="$2"
  local budget="${SMOKE_MR_SWEEP_BUDGET:-90}" poll="${SMOKE_MR_SWEEP_POLL:-2}"
  local trigger="" answer="" look="not-yet" repos="" no_forge="" failure="" started=0

  if [ "${SMOKE_MR_SWEEP_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  mr-sweep leg (SMOKE_MR_SWEEP_LEG=0) — that the sweep's look reaches the review page is NOT verified on this run"
    return 0
  fi
  trigger="$(_mr_sweep_trigger)"
  if [ "$trigger" != "triggered" ]; then
    warn "mr-sweep[looked] NOT checked: $trigger" \
      "the sweep's look was not asked for, and this leg does not wait out the schedule's own interval"
    return 0
  fi

  # The loop ends on a look or on the budget, never on anything else: a poll whose break
  # condition includes a failure state reads that failure as the end of waiting.
  started=$SECONDS
  while :; do
    answer="$(smoke_curl -s "$BASE/api/v1/projects/$project_id/mr-watch/sweep" || echo '{}')"
    look="$(_mr_sweep_look "$since" <<<"$answer")"
    case "$look" in looked\|*) break ;; esac
    [ $((SECONDS - started)) -ge "$budget" ] && break
    sleep "$poll"
  done

  case "$look" in
    looked\|*) ;;
    *)
      c red "  FAIL  mr-sweep[looked] — no look since watching began inside ${budget} s after the schedule was triggered; the review page says \"Not looked yet\". Last answer: ${answer:0:240}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - mr-sweep[looked]: no look since watching began inside ${budget} s"
      c yellow "        mr-sweep[names-the-repository] and mr-sweep[finished] not evaluated: there is no look to read"
      return 0
      ;;
  esac
  c green "  PASS  mr-sweep[looked] — the sweep looked at the project since watching began"
  PASS=$((PASS + 1))

  IFS='|' read -r _ repos no_forge failure <<<"$look"
  if [ "${repos:-0}" -ge 1 ] && [ "$repos" = "$no_forge" ]; then
    c green "  PASS  mr-sweep[names-the-repository] — the smoke's local repository is in the look as no_forge"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  mr-sweep[names-the-repository] — the look holds $repos repositories, $no_forge of them no_forge; the smoke's one local repository should read no_forge"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - mr-sweep[names-the-repository]: $repos repositories, $no_forge no_forge"
  fi

  if [ -z "$failure" ]; then
    c green "  PASS  mr-sweep[finished] — the pass over the project finished"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  mr-sweep[finished] — the last look stopped: $failure"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - mr-sweep[finished]: $failure"
  fi
  return 0
}
