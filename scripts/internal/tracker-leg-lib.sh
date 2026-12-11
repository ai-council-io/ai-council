#!/usr/bin/env bash
# shellcheck shell=bash
#
# What every "a tracker's tickets reach the project" leg shares — 17g (GitHub issues), 17h (Jira).
#
# NOT an entry point and NOT a leg: sourced by a tracker leg, which owns its assertions. This file
# owns the road such a leg walks on a stand, so the two legs cannot drift apart on the part that
# touches the stand itself:
#
#   preflight   the containers on the road; an orchestrator whose sweep takes named bindings; a
#               ticketing-service that recreating would change in its allowlist and nothing else
#               (its compose configuration hash and its image are what they were built from);
#   open/close  ticketing-service's outbound guard opened to host.docker.internal for the leg's
#               minutes and put back, `closed-again` judged by what the container then holds —
#               the recreating itself is stand-recreate-lib.sh's, shared with leg 17i;
#   identity    a user of the leg's own, never the operator — a ticket credential is per-user state;
#   sweep       TicketSourcePollSweepWorkflow over ONE named binding, without distillation;
#   drop        everything the leg created, the stand's own change first.
#
# What it does NOT do: name a marker or judge a ticket. A leg passes its own `closed-again` marker,
# so every marker stays a literal of the leg that prints it — the population the smoke's marker gate
# reads (tests/unit/test_release_gate/test_every_smoke_marker_has_a_mutation_that_reddens_it.py).
#
# State lives in TL_* globals, all reset by `_tl_begin` at the start of a leg, so a leg that ran
# before cannot leak into the next. Every step returns 0 and says how it went in TL_GO ("1" = go on)
# — the smoke runs under `set -euo pipefail`, and a multi-step step is never called as a condition.
# The smoke owns `c`, `warn`, `smoke_curl`, PASS/FAIL/ERRORS, `$BASE` and `$SCRIPT_DIR`.

# shellcheck disable=SC2317  # helpers are called from the legs, not fall-through

# Recreating ticketing-service and putting it back is the stand's own business, shared with every
# leg that reconfigures a service for its minutes.
# shellcheck source=scripts/internal/stand-recreate-lib.sh
source "$SCRIPT_DIR/stand-recreate-lib.sh"

# Every project this leg creates is owned by the shell running it until its deletion is confirmed,
# and deleted on that shell's way out if it is still owned (smoke-projects.sh).
# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"

_TL_VAR="AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"
_TL_HOST="host.docker.internal"
# ticketing-service's own line once it serves (ai_council_shared.grpc_server).
_TL_SERVING="gRPC server started"
# Fields of one answer, split on a byte no field carries: tabs are whitespace to `read`, and two
# of them in a row would swallow an empty field and shift the rest.
_TL_SEP=$'\x1f'

# `_tl_begin <family> <password> <start timeout>` — a fresh leg: every TL_* value reset.
_tl_begin() {
  TL_FAMILY="$1" TL_PASSWORD="$2" TL_START_TIMEOUT="$3" TL_GO=""
  TL_RUN_TAG=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
  TL_CID="" TL_ORCH="" TL_TEMPORAL="" TL_TIP="" TL_TASK_QUEUE="" TL_PRIOR=""
  _sr_begin ticketing-service "$_TL_SERVING" "$TL_START_TIMEOUT" "$_TL_VAR"
  TL_LEG_EMAIL="" TL_LEG_USER_ID="" TL_LEG_TOKEN="" TL_LEG_AUTH="" TL_CREDENTIAL=""
  TL_FAKE_PID="" TL_FAKE_LOG=""
  TL_PROJECT_IDS=() TL_PROJECT_NAMES=() TL_NEW_PROJECT=""
  TL_WF_ID="" TL_WF_STATUS="" TL_WRITTEN="" TL_FAILURE=""
}

# `_tl_field <expr> [arg]` — a Python expression over the JSON document on stdin, bound as `d`
# (and `arg`); prints its value, or nothing when the document does not parse or the expression
# fails. The same shape as project-purge-leg.sh's `_pp_field`.
_tl_field() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
arg = sys.argv[2] if len(sys.argv) > 2 else ""
try:
    # Globals, not locals: a generator in the expression sees only the global scope.
    value = eval(sys.argv[1], {"d": d, "arg": arg})
except Exception:
    sys.exit(0)
print("" if value is None else value)
' "$@" 2>/dev/null || true
}

_tl_urlencode() {
  python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"
}

_tl_pass() {
  c green "  PASS  $1 — $2"
  PASS=$((PASS + 1))
}

_tl_fail() {
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# --- the leg user's own calls ------------------------------------------------------------------
# Prints the body, then the HTTP code on the last line. Logs in once more on a 401: the token lives
# ten minutes, and a sweep on a loaded stand can take a while.
_tl_login() {
  TL_LEG_TOKEN=$(curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/auth/login" \
    -d "{\"email\":\"$TL_LEG_EMAIL\",\"password\":\"$TL_PASSWORD\"}" \
    | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null \
    || echo "")
  TL_LEG_AUTH="Authorization: Bearer $TL_LEG_TOKEN"
  [ -n "$TL_LEG_TOKEN" ]
}

_tl_api() {
  local method="$1" path="$2" payload="${3:-}" answer=""
  local -a args=(-s --max-time 120 -w "\n%{http_code}" -X "$method" -H "$TL_LEG_AUTH")
  if [ -n "$payload" ]; then args+=(-H "Content-Type: application/json" -d "$payload"); fi
  answer=$(curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000')
  if [ "${answer##*$'\n'}" = "401" ] && _tl_login; then
    args=(-s --max-time 120 -w "\n%{http_code}" -X "$method" -H "$TL_LEG_AUTH")
    if [ -n "$payload" ]; then args+=(-H "Content-Type: application/json" -d "$payload"); fi
    answer=$(curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000')
  fi
  printf '%s\n' "$answer"
}

# `_tl_close <closed-again marker>` — put ticketing-service back as it was found, and say whether
# it is: judged by what the container holds, not by what the command answered.
_tl_close() {
  _sr_close
  case "$SR_CLOSED" in
    pass) _tl_pass "$1" "$SR_WHY" ;;
    fail) _tl_fail "$1" "$SR_WHY" ;;
  esac
}

# `_tl_drop <closed-again marker>` — undo everything the leg made. The address first: it is the one
# change the leg made to the stand itself.
_tl_drop() {
  local i="" retire="" gone=""
  _tl_close "$1"
  for i in "${!TL_PROJECT_IDS[@]}"; do
    gone=$(_tl_api DELETE "/api/v1/projects/${TL_PROJECT_IDS[$i]}" \
      "{\"confirm_name\":\"${TL_PROJECT_NAMES[$i]}\"}")
    smoke_project_deleted "${TL_PROJECT_IDS[$i]}" "${gone##*$'\n'}"
  done
  # Only when this run wrote it: a cleanup that deletes what it did not write is the defect the
  # push leg was rebuilt out of.
  if [ -n "$TL_CREDENTIAL" ]; then
    _tl_api DELETE "/api/v1/auth/ticketing/$TL_CREDENTIAL/credentials" >/dev/null
  fi
  if [ -n "$TL_FAKE_PID" ]; then
    kill "$TL_FAKE_PID" 2>/dev/null || true
    wait "$TL_FAKE_PID" 2>/dev/null || true
  fi
  # Deactivation, not deletion (DELETE /admin/users is 405), and its status is READ: a failed one
  # leaves an active admin account whose password is a literal in the leg's file.
  if [ -n "$TL_LEG_USER_ID" ]; then
    retire=$(smoke_curl -s -o /dev/null -w '%{http_code}' -X PATCH \
      -H "Content-Type: application/json" -d '{"is_active":false}' \
      "$BASE/api/v1/admin/users/$TL_LEG_USER_ID" || echo "000")
    case "$retire" in
      2??) : ;;
      *) warn "the $TL_FAMILY leg's own user was NOT deactivated (HTTP $retire)" \
           "an ACTIVE admin account is left: $TL_LEG_EMAIL (id $TL_LEG_USER_ID); deactivate it by hand" ;;
    esac
  fi
  if [ -n "$TL_FAKE_LOG" ]; then rm -f "$TL_FAKE_LOG"; fi
  return 0
}

# --- preflight: decided before anything is created -------------------------------------------
# TL_GO=1 when the stand may be touched; otherwise one declared WARN said why.
_tl_preflight() {
  local svc="" probe="" named=""
  local -a cids=() ips=()
  TL_GO=""
  if ! command -v docker >/dev/null 2>&1; then
    warn "$TL_FAMILY NOT checked: no docker on this host" \
      "ticketing-service must be recreated to reach the scripted tracker, and the sweep started through temporal"
    return 0
  fi
  for svc in ticketing-service orchestrator temporal; do
    mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=$svc" 2>/dev/null || true)
    if [ -z "${cids[0]:-}" ]; then
      warn "$TL_FAMILY NOT checked: no $svc container of this stack" \
        "ticketing-service reads the scripted tracker, the orchestrator sweeps, temporal starts the sweep"
      return 0
    fi
    case "$svc" in
      ticketing-service) TL_CID="${cids[0]}" ;;
      orchestrator) TL_ORCH="${cids[0]}" ;;
      temporal) TL_TEMPORAL="${cids[0]}" ;;
    esac
  done
  if ! docker exec "$TL_CID" getent hosts "$_TL_HOST" >/dev/null 2>&1; then
    warn "$TL_FAMILY NOT checked: ticketing-service cannot resolve $_TL_HOST" \
      "compose declares it (extra_hosts host-gateway); a container created without it leaves the scripted tracker unreachable — the road was not driven"
    return 0
  fi
  # 127.0.0.1 is refused inside that container; the CLI must dial the container's own address.
  read -r -a ips <<<"$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$TL_TEMPORAL" 2>/dev/null || true)"
  TL_TIP="${ips[0]:-}"
  if [ -z "$TL_TIP" ]; then
    warn "$TL_FAMILY NOT checked: the temporal container has no address" "the sweep cannot be started"
    return 0
  fi

  # Asked of the code the orchestrator runs, not remembered: an older sweep reads the leg's input as
  # a scheduled sweep of every binding, distillation included.
  probe=$(docker exec "$TL_ORCH" python -c '
import dataclasses
from orchestrator_service.config import settings
from orchestrator_service.workflows.ticket_source_poll import TicketSourcePollSweepInput as I
print(settings.task_queue, "source_ids" in {f.name for f in dataclasses.fields(I)})
' 2>/dev/null || echo "")
  read -r TL_TASK_QUEUE named <<<"$probe"
  if [ -z "$TL_TASK_QUEUE" ] || [ "$named" != "True" ]; then
    warn "$TL_FAMILY NOT checked: the orchestrator's sweep does not take named bindings (${probe:-it could not be asked})" \
      "started anyway, it would sweep every binding of the installation and distil them — the road was not driven"
    return 0
  fi

  # Recreating ticketing-service must change the allowlist and nothing else.
  _sr_identity "$TL_CID"
  if [ "$SR_GO" != "1" ]; then
    warn "$TL_FAMILY NOT checked: $SR_WHY" "$SR_DETAIL"
    return 0
  fi
  TL_PRIOR="${SR_PRIOR[0]}"
  TL_GO=1
}

# `_tl_wait_fake <name>` — wait for the scripted tracker the leg started (TL_FAKE_PID, TL_FAKE_LOG)
# to say it listens. TL_GO=1 when it does; otherwise a declared WARN carries the LAST line of its
# output — Python prints the exception under its traceback.
_tl_wait_fake() {
  local i=""
  TL_GO=""
  for i in $(seq 1 20); do
    case "$(cat "$TL_FAKE_LOG")" in *"listening on"*) break ;; esac
    sleep 0.5
  done
  case "$(cat "$TL_FAKE_LOG")" in
    *"listening on"*) TL_GO=1 ;;
    *) warn "$TL_FAMILY NOT checked: the scripted $1 never started" "$(tail -n 1 "$TL_FAKE_LOG")" ;;
  esac
}

# --- open ticketing-service to the scripted tracker, for the leg's minutes --------------------
_tl_open() {
  local opened=""
  TL_GO=""
  case ",${TL_PRIOR}," in
    *",$_TL_HOST,"*) opened="$TL_PRIOR" ;;
    ",,") opened="$_TL_HOST" ;;
    *) opened="$TL_PRIOR,$_TL_HOST" ;;
  esac
  _sr_open "$opened"
  if [ "$SR_GO" != "1" ]; then
    warn "$TL_FAMILY NOT checked: $SR_WHY" \
      "${SR_DETAIL:-the scripted tracker is unreachable to it} — the road was not driven"
    return 0
  fi
  TL_CID="$SR_CID"
  if ! docker exec "$TL_CID" getent hosts "$_TL_HOST" >/dev/null 2>&1; then
    warn "$TL_FAMILY NOT checked: the recreated ticketing-service cannot resolve $_TL_HOST" \
      "the recreate did not take — the road was not driven"
    return 0
  fi
  TL_GO=1
}

# --- an identity of the leg's own ---------------------------------------------------------------
# `_tl_identity <display name>`
_tl_identity() {
  local create="" code=""
  TL_GO=""
  TL_LEG_EMAIL="$TL_FAMILY-$TL_RUN_TAG@ai-council.local"
  create=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/admin/users" \
    -d "{\"email\":\"$TL_LEG_EMAIL\",\"name\":\"$1\",\"password\":\"$TL_PASSWORD\",\"role\":\"admin\"}" \
    || echo "")
  code="${create##*$'\n'}"
  case "$code" in
    2??) TL_LEG_USER_ID=$(_tl_field 'd.get("id")' <<<"${create%$'\n'*}") ;;
  esac
  if [ -z "$TL_LEG_USER_ID" ]; then
    warn "$TL_FAMILY NOT checked: could not create the leg's own user (HTTP ${code:-?})" \
      "it will not run under the operator's account instead"
    return 0
  fi
  if ! _tl_login; then
    warn "$TL_FAMILY NOT checked: the leg's own user could not log in ($TL_LEG_EMAIL)" \
      "it will not run under the operator's account instead"
    return 0
  fi
  TL_GO=1
}

# `_tl_no_credential_yet <provider>` — FAIL-CLOSED: anything but a clear "nothing here" means the
# leg is not on the identity it thinks it is on, and writing would replace somebody's real one.
_tl_no_credential_yet() {
  local out="" existing=""
  TL_GO=""
  out=$(_tl_api GET "/api/v1/auth/ticketing/$1/credentials")
  existing=$(_tl_field '"1" if not isinstance(d, dict) or "configured" not in d or d["configured"] else "0"' \
    <<<"${out%$'\n'*}")
  if [ "${out##*$'\n'}" != "200" ] || [ "$existing" != "0" ]; then
    warn "$TL_FAMILY NOT checked: the leg's own user already holds a $1 credential, or it could not be read (HTTP ${out##*$'\n'})" \
      "nothing was written — a user created seconds ago cannot hold one"
    return 0
  fi
  TL_GO=1
}

# `_tl_project <name>` — a project with no code, owned by the leg's user and dropped with it.
# Called plainly, never in `$(…)`: it records the project for `_tl_drop`, and a subshell would
# record it nowhere. TL_NEW_PROJECT is its id, or "" — TL_FAILURE then says why.
_tl_project() {
  local out=""
  TL_NEW_PROJECT="" TL_FAILURE=""
  out=$(_tl_api POST /api/v1/projects "{\"name\":\"$1\"}")
  case "${out##*$'\n'}" in
    2??) TL_NEW_PROJECT=$(_tl_field 'd.get("id")' <<<"${out%$'\n'*}") ;;
  esac
  if [ -n "$TL_NEW_PROJECT" ]; then
    TL_PROJECT_IDS+=("$TL_NEW_PROJECT")
    TL_PROJECT_NAMES+=("$1")
    smoke_own_project "$TL_NEW_PROJECT" "$1"
  else
    TL_FAILURE="HTTP ${out##*$'\n'}: $(_tl_field 'd.get("detail")' <<<"${out%$'\n'*}")"
  fi
}

# `_tl_sweep <project id> <source id> <timeout seconds> <suffix>` — one sweep of that binding alone,
# without distillation, awaited. TL_GO=1 when it COMPLETED; TL_WRITTEN is its count of tickets
# written; otherwise TL_FAILURE says what happened, ready for the leg's own marker.
_tl_sweep() {
  local input="" out="" started=1 result="" failure=""
  TL_GO="" TL_FAILURE="" TL_WRITTEN="" TL_WF_STATUS=""
  TL_WF_ID="ticket-source-poll-smoke-$TL_RUN_TAG$4"
  input=$(python3 -c 'import json, sys; print(json.dumps({"project_id": sys.argv[1], "source_ids": [sys.argv[2]], "distill": False}))' \
    "$1" "$2")
  out=$(docker exec "$TL_TEMPORAL" temporal --address "$TL_TIP:7233" \
    --namespace "${SMOKE_TEMPORAL_NAMESPACE:-ai-council}" workflow start \
    --type TicketSourcePollSweepWorkflow --task-queue "$TL_TASK_QUEUE" --workflow-id "$TL_WF_ID" \
    --execution-timeout "$3s" --input "$input" 2>&1) || started=""
  if [ "$started" != "1" ]; then
    TL_FAILURE="the sweep could not be started: ${out:0:300}"
    return 0
  fi
  result=$(timeout "$(( $3 + 60 ))" docker exec "$TL_TEMPORAL" \
    temporal --address "$TL_TIP:7233" --namespace "${SMOKE_TEMPORAL_NAMESPACE:-ai-council}" \
    workflow result --workflow-id "$TL_WF_ID" -o json 2>/dev/null || true)
  TL_WF_STATUS=$(_tl_field 'd.get("status")' <<<"$result")
  TL_WRITTEN=$(_tl_field '(d.get("result") or {}).get("tickets_written")' <<<"$result")
  if [ "$TL_WF_STATUS" != "COMPLETED" ]; then
    failure=$(_tl_field '
next((v["failure"].get("message") for v in (d.get("closeEvent") or {}).values()
      if isinstance(v, dict) and isinstance(v.get("failure"), dict)), "")' <<<"$result")
    TL_FAILURE="the sweep of the binding ended ${TL_WF_STATUS:-without an answer}${failure:+: $failure} (workflow $TL_WF_ID)"
    return 0
  fi
  TL_GO=1
}
