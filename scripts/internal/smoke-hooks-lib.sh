# shellcheck shell=bash
# How a smoke leg runs one of Council's hooks the way Claude Code does: by the name the installer's
# table gives it (`council-hooks/hook-registrations.json`). A script of the package runs with bash; a
# hook that moved onto the hook program (`council-hooks <subcommand>`, HK-2/HK-3) runs that program.
#
# Sourced by `e2e-smoke.sh` before the legs, and by a leg's own offline gate test.
#
# What it does not do: set the hook's environment — each leg sets its own places and stand; find a
# program when there is none to be had — `smoke_hook_program` prints nothing then, and the leg says
# so in a FAIL of its own rather than running the hook on nothing.

# The context hook's name in the table since HK-3.2.
# shellcheck disable=SC2034  # read by the legs that source this file
SMOKE_CONTEXT_HOOK="council-hooks context"
# The delivery hook's name there since HK-3.2.
# shellcheck disable=SC2034  # read by the legs that source this file
SMOKE_DELIVERY_HOOK="council-hooks deliver-to-agent"
# The knowledge-base gate's name there since HK-3.2.
# shellcheck disable=SC2034  # read by the legs that source this file
SMOKE_KB_GATE_HOOK="council-hooks kb-gate"
# The knowledge-base gate's marker there since HK-3.3.
# shellcheck disable=SC2034  # read by the legs that source this file
SMOKE_KB_MARKER_HOOK="council-hooks kb-marker"
# The hook that records what a knowledge read handed over whole, there since HK-3.3.
# shellcheck disable=SC2034  # read by the legs that source this file
SMOKE_KNOWLEDGE_READ_HOOK="council-hooks knowledge-read"
# The prompt hook that turns the rotation of the project's rules, there since HK-3.3.
# shellcheck disable=SC2034  # read by the legs that source this file
SMOKE_PROJECT_CONVENTIONS_HOOK="council-hooks project-conventions"

# The hook program a leg runs a moved hook with: SMOKE_HOOK_PROGRAM (SMOKE_HOOK_STATE_PROGRAM, the
# name leg 16x was given first, is read as the same), else the one an install keeps beside HOOKS,
# else built from REPO_ROOT. Prints nothing when none can be had. Returns 0 always.
smoke_hook_program() {
  local hooks="$1" repo_root="$2"
  local named="${SMOKE_HOOK_PROGRAM:-${SMOKE_HOOK_STATE_PROGRAM:-}}"
  if [ -n "$named" ]; then
    printf '%s' "$named"
  elif [ -x "$hooks/../ai-council-bin/council-hooks" ]; then
    printf '%s' "$hooks/../ai-council-bin/council-hooks"
  elif command -v cargo >/dev/null 2>&1 \
      && cargo build --locked --quiet --manifest-path "$repo_root/council-hooks/Cargo.toml" >/dev/null 2>&1; then
    printf '%s' "$repo_root/council-hooks/target/debug/council-hooks"
  fi
  return 0
}

# Runs the hook NAME — `probe.sh`, or `council-hooks context` — of the package at HOOKS, with
# PROGRAM for a hook on the program, on this shell's stdin, inside 60 s. A hook on the program with
# no PROGRAM to run it exits 127, as a missing command does.
smoke_hook_exec() {
  local hooks="$1" name="$2" program="${3:-}"
  case "$name" in
    "council-hooks "*)
      [ -n "$program" ] || return 127
      timeout 60 "$program" --agent claude-code "${name#council-hooks }"
      ;;
    *) timeout 60 bash "$hooks/$name" ;;
  esac
}

# PROGRAM copied to ROOT/ai-council-bin/council-hooks, where the installer puts it: there it reads
# ROOT/ai-council-conventions/config.json, the leg's copy of the package. Prints the copy's path, or
# nothing when PROGRAM is empty or cannot be copied. A link would not do: the program finds its
# config beside the file it was started as, after links are resolved.
smoke_hook_install_program() {
  local root="$1" program="$2"
  [ -n "$program" ] || return 0
  mkdir -p "$root/ai-council-bin" 2>/dev/null \
    && cp "$program" "$root/ai-council-bin/council-hooks" 2>/dev/null \
    && chmod 755 "$root/ai-council-bin/council-hooks" 2>/dev/null \
    && printf '%s' "$root/ai-council-bin/council-hooks"
  return 0
}
