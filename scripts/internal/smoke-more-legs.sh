#!/usr/bin/env bash
# shellcheck shell=bash
#
# The legs a build adds to the smoke: SMOKE_MORE_LEGS names their files, separated by spaces.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL counters,
# `c`, `$ERRORS` and everything the legs it runs read.
#
# A leg named here is one like the smoke's own: sourced, then run by the function named after its
# file — `<name>-leg.sh` defines `<name>_leg`. The smoke itself names no such leg; whoever starts
# it decides which legs come along.
#
# A leg it was asked for and could not run is a FAIL that names the file, never silence: a file
# that is not there, a file whose name does not end in `-leg.sh`, a file that defines no function
# of its name. One leg that cannot run does not stop the next.
#
# What it does not do: read a path that holds a space, or decide the order — the legs run in the
# order they are named.

_smoke_more_legs_refuse() {
  c red "  FAIL  more-legs[$1] — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - more-legs[$1]: $2"
}

smoke_more_legs() {
  local -a legs=()
  local file name fn
  read -ra legs <<<"${SMOKE_MORE_LEGS:-}"
  if [ "${#legs[@]}" -eq 0 ]; then
    echo "  no legs added by this build (SMOKE_MORE_LEGS is empty)"
    return 0
  fi
  for file in "${legs[@]}"; do
    name=${file##*/}
    if [[ "$name" != *-leg.sh ]]; then
      _smoke_more_legs_refuse "$file" "its name does not end in -leg.sh"
      continue
    fi
    if [ ! -f "$file" ]; then
      _smoke_more_legs_refuse "$file" "no such file"
      continue
    fi
    fn=${name%.sh}
    fn=${fn//-/_}
    # A function an earlier leg of the same name left behind must not run in this one's place.
    unset -f "$fn"
    # shellcheck disable=SC1090  # the file is named by the caller
    source "$file"
    if ! declare -F "$fn" >/dev/null; then
      _smoke_more_legs_refuse "$file" "it defines no function $fn"
      continue
    fi
    "$fn"
  done
}
