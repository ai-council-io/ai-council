#!/usr/bin/env bash
# Every project the e2e gate creates is OWNED by the shell that created it until a deletion of it is
# confirmed, and whatever it still owns when that shell exits is deleted then — however the run
# ended: section 17, a failed command under `set -e`, Ctrl-C, SIGTERM.
#
# ## Why the owner is the shell, not section 17
#
# Until 2026-10-25 a project that outlived the leg that made it — the smoke's two, the lines
# project 16h builds — was deleted by section 17 alone, by three hand-written calls. Anything that
# ran legs without reaching section 17 left them behind. The stand held 14 such projects that day:
# 11 `smoke-review-lines-*` made by hand drivers that ran 16h and 16zg "with the gate's own helpers"
# (the recipe knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0 describes) and never deleted them, and
# a `smoke-test` pair from a gate stopped early. Each one was analysed again every night, and the
# discovery in knowledge-search.spec.ts walked past them until its hook ran out of time. Owned here,
# a project is deleted by whoever runs the leg, with no step of theirs to remember.
#
# ## The contract
#
#   smoke_own_project <id> <name>      right after the create answered with the id; a plain
#                                      statement, never inside `$(…)` — a subshell would own it for
#                                      itself and forget it the moment it ended
#   smoke_project_deleted <id> <code>  after this run's own DELETE of it: 2xx or 404 means gone, so it
#                                      is forgotten; any other answer keeps it owned, and the exit
#                                      asks once more
#   smoke_owned_projects               what is owned now, one `<id>\t<name>` per line, oldest first
#
# Every creation is held to the first by
# tests/unit/test_release_gate/test_every_project_the_gate_makes_is_owned_until_it_is_gone.py.
#
# ## What it cannot do
#
# A shell killed with SIGKILL, or a host that loses power, runs no trap. A SIGTERM sent to the shell
# alone that lands while it starts a child is acted on when that child ends — measured on bash
# 5.2.21: a 30 s `sleep` held the exit for 30 s; a signal to the whole group, as a terminal's Ctrl-C
# sends, ends the child too and the exit runs at once. A stand that is down at exit
# cannot delete anything, and the exit says so with the id and the name to remove by hand. Users,
# forge connections and scripted servers a leg makes are each leg's own to remove; machines are
# owned the same way, on this same exit, by smoke-machines.sh.
#
# ## One exit for everything owned
#
# Another kind of thing a run owns adds its reclaimer to SMOKE_EXIT_RECLAIMERS and arms the trap
# with `_smoke_arm_exit`: one trap, run once, each reclaimer after the projects', the caller's own
# EXIT trap last.

# Sourced by the smoke and by every leg that creates a project, so a second `source` must keep what
# the first one recorded.
if ! declare -p SMOKE_OWNED_PROJECTS >/dev/null 2>&1; then
  SMOKE_OWNED_PROJECTS=()
fi
if ! declare -p SMOKE_EXIT_RECLAIMERS >/dev/null 2>&1; then
  SMOKE_EXIT_RECLAIMERS=()
fi

smoke_own_project() {
  local id="$1" name="$2"
  [ -n "$id" ] || return 0
  SMOKE_OWNED_PROJECTS+=("$id"$'\t'"$name")
  _smoke_arm_exit
  return 0
}

_smoke_arm_exit() {
  [ -z "${_SMOKE_RECLAIM_ARMED:-}" ] || return 0
  # A caller's own EXIT trap is run after ours, not replaced by it.
  _SMOKE_PRIOR_EXIT_TRAP=""
  local prior
  prior=$(trap -p EXIT)
  if [ -n "$prior" ]; then
    eval "set -- $prior"
    _SMOKE_PRIOR_EXIT_TRAP="$3"
  fi
  trap '_smoke_on_exit' EXIT
  _SMOKE_RECLAIM_ARMED=1
  return 0
}

smoke_project_deleted() {
  local id="$1" code="${2:-}" entry
  local -a kept=()
  case "$code" in
    2??|404) ;;
    *) return 0 ;;
  esac
  for entry in "${SMOKE_OWNED_PROJECTS[@]}"; do
    [ "${entry%%$'\t'*}" = "$id" ] || kept+=("$entry")
  done
  SMOKE_OWNED_PROJECTS=("${kept[@]}")
  return 0
}

smoke_owned_projects() {
  local entry
  for entry in "${SMOKE_OWNED_PROJECTS[@]}"; do
    printf '%s\n' "$entry"
  done
  return 0
}

# Deletes what is still owned. Its words go to stderr: they come after the run's own summary, and a
# reader parsing the run's stdout must not find a line it did not write.
_smoke_reclaim_owned_projects() {
  local entry id name body code
  for entry in "${SMOKE_OWNED_PROJECTS[@]}"; do
    id="${entry%%$'\t'*}"
    name="${entry#*$'\t'}"
    if ! declare -F smoke_curl >/dev/null; then
      printf '  NOT RECLAIMED  project %s (%s): smoke_curl is not defined in this shell — remove it by hand\n' \
        "$name" "$id" >&2
      continue
    fi
    body=$(python3 -c 'import json, sys; print(json.dumps({"confirm_name": sys.argv[1]}))' "$name")
    # curl prints 000 itself when nothing answered, and fails: `|| echo 000` would make it 000000.
    code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE -H "Content-Type: application/json" \
      -d "$body" "$BASE/api/v1/projects/$id" 2>/dev/null) || true
    code="${code:-000}"
    case "$code" in
      404) ;;
      2??)
        printf '  RECLAIMED  project %s (%s): this run ended before deleting it, so its deletion is asked for now\n' \
          "$name" "$id" >&2 ;;
      *)
        printf '  NOT RECLAIMED  project %s (%s): DELETE answered HTTP %s — remove it by hand\n' \
          "$name" "$id" "$code" >&2 ;;
    esac
  done
  SMOKE_OWNED_PROJECTS=()
  return 0
}

_smoke_on_exit() {
  local rc=$? reclaimer
  # Under `set -e` a failing command here would end the trap before the reclaim did its work.
  set +e
  _smoke_reclaim_owned_projects
  for reclaimer in "${SMOKE_EXIT_RECLAIMERS[@]}"; do
    "$reclaimer"
  done
  if [ -n "${_SMOKE_PRIOR_EXIT_TRAP:-}" ]; then
    eval "$_SMOKE_PRIOR_EXIT_TRAP"
  fi
  exit "$rc"
}
