#!/usr/bin/env bash
# shellcheck shell=bash
#
# Recreating ONE compose service of the stand with a few environment values for a leg's minutes,
# and putting it back — what every leg that reconfigures the stand shares: the ticket legs open
# ticketing-service's outbound guard to their scripted tracker (tracker-leg-lib.sh), and a leg a
# build adds may open forge-service's to a scripted forge of its own.
#
# NOT an entry point and NOT a leg: it is sourced by one, and it prints nothing. Every step returns
# 0 and answers in SR_GO ("1" = go on); a refusal is SR_WHY, a sentence the leg prints after
# "<family> NOT checked:", with SR_DETAIL for the line under it. The leg owns its wording, its
# markers and its PASS/FAIL — a marker printed here would be invisible to the smoke's marker gate
# (tests/unit/test_release_gate/test_every_smoke_marker_has_a_mutation_that_reddens_it.py).
#
# ## What it does NOT do
#
# * **Set a value compose does not pass.** The values travel as compose interpolation of the
#   environment the command runs in, so a variable set here must be passed by the compose file as
#   `${VAR:-…}`: one the file does not pass never reaches the container. `_sr_identity` refuses a
#   service running without one, and `_sr_open` reads every value back from the container.
# * **Recreate a service that would change in anything else.** Its compose configuration hash,
#   computed with the values it holds now, must equal the hash it was created with, and its image
#   the image under its tag — otherwise recreating it would deploy a compose edit or a rebuilt image
#   nobody deployed, and `_sr_identity` refuses.
# * **Survive being killed.** A gate killed between `_sr_open` and `_sr_close` leaves the service
#   with the leg's values until its next `docker compose up -d` (accepted by the owner for 17g,
#   2026-09-29). `_sr_close` judges the way back by what the container holds, not by what the
#   command answered.
#
# State lives in SR_* globals, all reset by `_sr_begin`, so a leg that ran before cannot leak into
# the next. The smoke owns `docker`'s presence; the leg finds the container (`_sr_container`).

# shellcheck disable=SC2317  # helpers are called from the legs, not fall-through

# `_sr_begin <service> <serving line> <start timeout> <variable>…` — a fresh service to recreate.
_sr_begin() {
  SR_SERVICE="$1" SR_SERVING="$2" SR_TIMEOUT="$3"
  shift 3
  SR_VARS=("$@")
  SR_CID="" SR_COMPOSE_PROJECT="" SR_WORKDIR="" SR_LABEL_HASH="" SR_TOUCHED="" SR_RECREATED=""
  SR_GO="" SR_WHY="" SR_DETAIL="" SR_CLOSED=""
  SR_FILES=() SR_PRIOR=() SR_NOW=()
}

_sr_open_hosted_forge_fixture() {
  local api="$1" allow=""
  local -a found=()
  SR_GO=""
  if [[ ! "$api" =~ ^https?://(localhost|127\.0\.0\.1|\[::1\])(:[0-9]+)?/?$ ]]; then
    SR_WHY="the smoke API does not use a local endpoint"
    return 0
  fi
  mapfile -t found < <(docker ps -q --filter "label=com.docker.compose.service=forge-service" 2>/dev/null || true)
  if [ "${#found[@]}" -ne 1 ]; then
    SR_WHY="expected one local forge-service container, found ${#found[@]}"
    return 0
  fi
  allow=$(docker exec "${found[0]}" printenv AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL 2>/dev/null || true)
  if [[ ",$allow," == *,host.docker.internal,* ]]; then
    SR_GO=1
    return 0
  fi
  _sr_identity "${found[0]}"
  if [ "$SR_GO" = 1 ]; then
    allow="${SR_PRIOR[0]}"
    _sr_open "${allow:+$allow,}host.docker.internal"
  fi
}

# `_sr_label <container> <label>` — one label of a container, or nothing.
_sr_label() {
  docker inspect -f "{{index .Config.Labels \"$2\"}}" "$1" 2>/dev/null || true
}

# `_sr_container [project]` — the running container of the service, of that compose project when
# one is named; its id changes with every recreate.
_sr_container() {
  local -a found=() filters=(--filter "label=com.docker.compose.service=$SR_SERVICE")
  if [ -n "${1:-}" ]; then filters+=(--filter "label=com.docker.compose.project=$1"); fi
  mapfile -t found < <(docker ps -q "${filters[@]}" 2>/dev/null || true)
  printf '%s\n' "${found[0]:-}"
}

# `_sr_assignments <value>…` — "VAR='value' …", the variables in order, for a sentence a person
# can paste.
_sr_assignments() {
  local -a values=("$@")
  local i="" out=""
  for i in "${!SR_VARS[@]}"; do out+="${out:+ }${SR_VARS[$i]}='${values[$i]:-}'"; done
  printf '%s' "$out"
}

# `_sr_compose <value>… -- <compose args…>` — compose exactly as it created the service (its project,
# directory and files, read off the container's labels), with each variable set to its value and
# nothing else overridden.
_sr_compose() {
  local -a assign=()
  local i=0
  while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do
    assign+=("${SR_VARS[$i]}=$1")
    i=$((i + 1))
    shift
  done
  shift
  env "${assign[@]}" docker compose -p "$SR_COMPOSE_PROJECT" --project-directory "$SR_WORKDIR" \
    "${SR_FILES[@]}" "$@"
}

# `_sr_read_values` — SR_NOW: what the container holds for each variable, "<unset>" for none.
_sr_read_values() {
  local var="" now=""
  SR_NOW=()
  for var in "${SR_VARS[@]}"; do
    if now=$(docker exec "$SR_CID" printenv "$var" 2>/dev/null); then
      SR_NOW+=("$now")
    else
      SR_NOW+=("<unset>")
    fi
  done
}

# `_sr_identity <container>` — what recreating it needs: its compose identity and the values it
# holds now, and the proof that recreating it with those values would change nothing. SR_GO=1 when
# it may be recreated; otherwise SR_WHY says why not.
_sr_identity() {
  local config_files="" computed="" image="" tagged="" i=""
  local -a files=()
  SR_GO="" SR_WHY="" SR_DETAIL="" SR_CID="$1" SR_FILES=()
  SR_COMPOSE_PROJECT=$(_sr_label "$SR_CID" com.docker.compose.project)
  config_files=$(_sr_label "$SR_CID" com.docker.compose.project.config_files)
  SR_WORKDIR=$(_sr_label "$SR_CID" com.docker.compose.project.working_dir)
  SR_LABEL_HASH=$(_sr_label "$SR_CID" com.docker.compose.config-hash)
  IFS=, read -r -a files <<<"$config_files"
  for i in "${files[@]}"; do SR_FILES+=(-f "$i"); done
  if [ -z "$SR_COMPOSE_PROJECT" ] || [ -z "$SR_WORKDIR" ] || [ "${#SR_FILES[@]}" -eq 0 ] || [ -z "$SR_LABEL_HASH" ]; then
    SR_WHY="$SR_SERVICE carries no compose identity"
    SR_DETAIL="without its project, directory and files it cannot be recreated as compose made it"
    return 0
  fi
  _sr_read_values
  SR_PRIOR=("${SR_NOW[@]}")
  for i in "${!SR_VARS[@]}"; do
    if [ "${SR_PRIOR[$i]}" = "<unset>" ]; then
      SR_WHY="$SR_SERVICE runs without ${SR_VARS[$i]}"
      SR_DETAIL="it was created from a compose file that does not pass it — recreating it would change more than ${SR_VARS[*]}"
      return 0
    fi
  done
  computed=$(_sr_compose "${SR_PRIOR[@]}" -- config --hash "$SR_SERVICE" 2>/dev/null || true)
  computed="${computed##* }"
  if [ "$computed" != "$SR_LABEL_HASH" ]; then
    SR_WHY="$SR_SERVICE differs from its compose configuration (running ${SR_LABEL_HASH:0:12}, configured ${computed:-unreadable})"
    SR_DETAIL="a compose edit is not applied to it yet, and recreating it would deploy that edit — the leg leaves the stand as it is"
    return 0
  fi
  image=$(docker inspect -f '{{.Image}}' "$SR_CID" 2>/dev/null || true)
  tagged=$(docker image inspect -f '{{.Id}}' "$(docker inspect -f '{{.Config.Image}}' "$SR_CID" 2>/dev/null || echo none)" 2>/dev/null || true)
  if [ -z "$image" ] || [ "$image" != "$tagged" ]; then
    SR_WHY="$SR_SERVICE runs ${image:0:19}, its tag names ${tagged:0:19}"
    SR_DETAIL="an image rebuilt under its tag is not deployed yet, and recreating the container would deploy it — the leg leaves the stand as it is"
    return 0
  fi
  SR_GO=1
}

# `_sr_recreate <value>…` — recreate the service with those values and wait until it serves.
# SR_RECREATED is "ok" or what went wrong; SR_CID the new container.
_sr_recreate() {
  local log="" rc=0 new="" deadline="" seen=0
  SR_RECREATED=""
  log=$(mktemp)
  _sr_compose "$@" -- up -d --no-deps "$SR_SERVICE" >"$log" 2>&1 || rc=$?
  if [ "$rc" != 0 ]; then
    SR_RECREATED="docker compose up answered $rc: $(tail -c 300 "$log" | tr '\n' ' ')"
    rm -f "$log"
    return 0
  fi
  rm -f "$log"
  deadline=$(( $(date +%s) + SR_TIMEOUT ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    new=$(_sr_container "$SR_COMPOSE_PROJECT")
    if [ -n "$new" ]; then
      # grep -c reads to the end, so the producer never meets a closed pipe.
      seen=$(docker logs "$new" 2>&1 | grep -c "$SR_SERVING" || true)
      if [ "${seen:-0}" -gt 0 ]; then
        SR_CID="$new"
        SR_RECREATED="ok"
        return 0
      fi
    fi
    sleep "${SMOKE_POLL_INTERVAL:-1}"
  done
  SR_RECREATED="$SR_SERVICE did not print '$SR_SERVING' within ${SR_TIMEOUT}s"
}

# `_sr_open <value>…` — recreate the service with the leg's values, and read every one of them back
# from the container. SR_GO=1 when it holds them; otherwise SR_WHY says what happened. Whatever it
# did, `_sr_close` puts the service back.
_sr_open() {
  local i=""
  local -a wanted=("$@")
  SR_GO="" SR_WHY="" SR_DETAIL=""
  # Before the call, not after it: a recreate that failed halfway may still have changed the
  # container, and the way back is attempted whatever it did.
  SR_TOUCHED=1
  _sr_recreate "${wanted[@]}"
  if [ "$SR_RECREATED" != "ok" ]; then
    SR_WHY="$SR_SERVICE could not be recreated with $(_sr_assignments "${wanted[@]}") ($SR_RECREATED)"
    return 0
  fi
  _sr_read_values
  for i in "${!SR_VARS[@]}"; do
    if [ "${SR_NOW[$i]}" != "${wanted[$i]}" ]; then
      SR_WHY="the recreated $SR_SERVICE holds ${SR_VARS[$i]}='${SR_NOW[$i]}', not '${wanted[$i]}'"
      SR_DETAIL="the recreate did not take"
      return 0
    fi
  done
  SR_GO=1
}

# `_sr_close` — put the service back as it was found, and say whether it is: judged by what the
# container holds, not by what the command answered. SR_CLOSED is "" (it was never touched),
# "pass" or "fail", with SR_WHY the sentence for the leg's marker.
_sr_close() {
  local now_hash="" i="" same=1
  SR_CLOSED="" SR_WHY=""
  if [ "$SR_TOUCHED" != "1" ]; then return 0; fi
  SR_TOUCHED=""
  _sr_recreate "${SR_PRIOR[@]}"
  if [ "$SR_RECREATED" != "ok" ]; then
    SR_CLOSED="fail"
    SR_WHY="$SR_SERVICE was NOT put back ($SR_RECREATED) — it may still hold what the leg set. Put it back by hand: $(_sr_assignments "${SR_PRIOR[@]}") docker compose -p $SR_COMPOSE_PROJECT --project-directory $SR_WORKDIR ${SR_FILES[*]} up -d --no-deps $SR_SERVICE"
    return 0
  fi
  _sr_read_values
  now_hash=$(_sr_label "$SR_CID" com.docker.compose.config-hash)
  for i in "${!SR_VARS[@]}"; do
    if [ "${SR_NOW[$i]}" != "${SR_PRIOR[$i]}" ]; then same=""; fi
  done
  if [ "$same" = "1" ] && [ "$now_hash" = "$SR_LABEL_HASH" ]; then
    SR_CLOSED="pass"
    SR_WHY="$SR_SERVICE holds what it held before the leg ($(_sr_assignments "${SR_PRIOR[@]}")) and the configuration it started with"
  else
    SR_CLOSED="fail"
    SR_WHY="$SR_SERVICE holds $(_sr_assignments "${SR_NOW[@]}") with configuration ${now_hash:0:12}; before the leg it held $(_sr_assignments "${SR_PRIOR[@]}") with ${SR_LABEL_HASH:0:12}"
  fi
}
