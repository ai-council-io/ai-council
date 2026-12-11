#!/usr/bin/env bash
# Every machine the e2e gate enrols — a row of the Developer VMs registry — is OWNED by the shell that
# enrolled it until it has left the registry, and whatever it still owns when that shell exits is
# removed then, however the run ended. The twin of smoke-projects.sh, on that file's exit trap.
#
# ## Why removing is two calls
#
# `DELETE /api/v1/vms/{id}` only REVOKES: the agent loses access, the row stays on the Developer VMs
# page. `DELETE /api/v1/vms/{id}?purge=true` removes the row, and the server takes it only for a row
# already revoked (409 otherwise). Every leg used to stop after the first call: on 2026-10-31 the
# stand's registry held 226 rows, 209 of them revoked machines of the gate's own legs, plus seven live
# ones from runs stopped before their cleanup (knowledge/note/422b125cfdb245cab0f4973e09471500).
#
# ## The contract
#
#   smoke_own_vm <id> <name>          right after the enrolment answered with the id; a plain
#                                     statement, never inside `$(…)` — a subshell would own it for
#                                     itself and forget it the moment it ended
#   smoke_retire_vm <id> [<auth>]     revoke, then purge; a plain statement for the same reason. Sets
#                                     SMOKE_VM_RETIRED to the purge's HTTP code, or to the revoke's
#                                     when that refused (no purge is asked of a row that is not
#                                     revoked). 2xx or 404 means the row is gone and the machine is
#                                     forgotten; anything else keeps it owned, and the exit asks again.
#                                     <auth>, an `Authorization: …` header, is for a leg acting as
#                                     its own user; without it smoke_curl's operator session asks.
#   smoke_owned_vms                   what is owned now, one `<id>\t<name>` per line, oldest first
#
# Every enrolment, and the absence of any removal by hand, is held by
# tests/unit/test_release_gate/test_every_machine_the_gate_enrols_leaves_the_registry.py.
#
# ## What it cannot do
#
# What smoke-projects.sh cannot: SIGKILL and a lost host run no trap, and a stand that is down at exit
# removes nothing — the exit names the machine to remove by hand. A leg's own token is gone by the
# exit, so the exit asks with the operator's session: a platform administrator may revoke and purge
# any machine (`vm_access.require_vm`).

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"

# Sourced by every leg that enrols a machine, so a second `source` must keep what the first recorded.
if ! declare -p SMOKE_OWNED_VMS >/dev/null 2>&1; then
  SMOKE_OWNED_VMS=()
fi
SMOKE_VM_RETIRED=""
case " ${SMOKE_EXIT_RECLAIMERS[*]} " in
  *" _smoke_reclaim_owned_vms "*) ;;
  *) SMOKE_EXIT_RECLAIMERS+=(_smoke_reclaim_owned_vms) ;;
esac

smoke_own_vm() {
  local id="$1" name="$2"
  [ -n "$id" ] || return 0
  SMOKE_OWNED_VMS+=("$id"$'\t'"$name")
  _smoke_arm_exit
  return 0
}

smoke_retire_vm() {
  local id="$1" auth="${2:-}" code
  SMOKE_VM_RETIRED=""
  [ -n "$id" ] || return 0
  code=$(_smoke_vm_delete "$id" "" "$auth")
  case "$code" in
    2??) code=$(_smoke_vm_delete "$id" "?purge=true" "$auth") ;;
  esac
  SMOKE_VM_RETIRED="$code"
  case "$code" in
    2??|404) _smoke_forget_vm "$id" ;;
  esac
  return 0
}

smoke_owned_vms() {
  local entry
  for entry in "${SMOKE_OWNED_VMS[@]}"; do
    printf '%s\n' "$entry"
  done
  return 0
}

# `_smoke_vm_delete <id> <query> <auth>` — prints the HTTP code of one DELETE of the machine.
_smoke_vm_delete() {
  local url="$BASE/api/v1/vms/$1$2" code
  # curl prints 000 itself when nothing answered, and fails: `|| echo 000` would make it 000000.
  if [ -n "$3" ]; then
    code=$(curl -s -o /dev/null -w "%{http_code}" -X DELETE -H "$3" "$url" 2>/dev/null) || true
  else
    code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE "$url" 2>/dev/null) || true
  fi
  printf '%s' "${code:-000}"
  return 0
}

_smoke_forget_vm() {
  local entry
  local -a kept=()
  for entry in "${SMOKE_OWNED_VMS[@]}"; do
    [ "${entry%%$'\t'*}" = "$1" ] || kept+=("$entry")
  done
  SMOKE_OWNED_VMS=("${kept[@]}")
  return 0
}

# Removes what is still owned. Its words go to stderr, as the projects' do.
_smoke_reclaim_owned_vms() {
  local entry id name
  local -a owned=("${SMOKE_OWNED_VMS[@]}")
  for entry in "${owned[@]}"; do
    id="${entry%%$'\t'*}"
    name="${entry#*$'\t'}"
    if ! declare -F smoke_curl >/dev/null; then
      printf '  NOT RECLAIMED  machine %s (%s): smoke_curl is not defined in this shell — revoke and purge it by hand\n' \
        "$name" "$id" >&2
      continue
    fi
    smoke_retire_vm "$id"
    case "$SMOKE_VM_RETIRED" in
      404) ;;
      2??)
        printf '  RECLAIMED  machine %s (%s): this run ended before removing it, so it is revoked and purged now\n' \
          "$name" "$id" >&2 ;;
      *)
        printf '  NOT RECLAIMED  machine %s (%s): removing it answered HTTP %s — revoke and purge it by hand\n' \
          "$name" "$id" "$SMOKE_VM_RETIRED" >&2 ;;
    esac
  done
  SMOKE_OWNED_VMS=()
  return 0
}
