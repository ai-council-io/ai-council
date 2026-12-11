# shellcheck shell=bash
# Smoke leg 16zzk — Council in Cline CLI, on a fake OpenAI-compatible model (HK-7.35).
#
# Real `cline` in a throwaway HOME, no sign-in, its model a stand-in given by `cline auth -p
# openai-compatible`, Council installed by the origin's own `install-hooks.sh` with a key the leg mints and
# revokes — Council's hooks a file per event in ~/Documents/Cline/Hooks; the stand-in records every request,
# calls Council's list_projects by its name and loads Council's skill (scripts/internal/cline_leg.py).
# It judges:
#
#   cline[installed]                    the installer named Cline with hooks, MCP, skill, rules
#   cline[hook-text-reaches-the-model]  the update notice reached the model in a PostToolUse hook context
#   cline[call-reaches-council]         the model's list_projects call was answered by Council
#   cline[self-update-runs]             the task's start checked the install against the stand
#   cline[skill-reaches-the-model]      Council's skill loaded through Cline's skills tool
#   cline[rules-reach-the-model]        Council's rules file in ~/Documents/Cline/Rules reached the model
#
# What it does not do: claim the KB-first gate or a file's knowledge — the reader of Cline's session record
# is not built, and Council says so per agent; hold the end of a turn — Cline runs TaskComplete detached;
# pass -y — a prompt runs with Cline's tools approved by default; or sign in — the model is the
# stand-in's. Cline is SMOKE_CLINE_BIN, else `cline` on PATH (with Node on PATH); a machine without one is
# told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_CLINE_BREAK=no-install (every marker), =registration (the hook text and the
# self-update), =no-agent (the same: a hook file naming no agent is refused), =no-notice (the hook text
# only). Off: SMOKE_CLINE_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _cline_leg_drive ORIGIN WORK — run Cline and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_cline_leg_sees_its_own_defect.py.
_cline_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/cline_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_cline_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "cline leg not run: $skipped" "cline[...] — Council in Cline is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/cline_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "cline[installed] the origin's installer put hooks, MCP, the skill and rules into Cline" installed "$verdicts"
  assert_leg_verdict "cline[hook-text-reaches-the-model] the hook program's update notice reached the model in a PostToolUse hook context" hook "$verdicts"
  assert_leg_verdict "cline[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "cline[self-update-runs] the task's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "cline[skill-reaches-the-model] Council's skill loaded through Cline's skills tool" skill "$verdicts"
  assert_leg_verdict "cline[rules-reach-the-model] Council's rules file in ~/Documents/Cline/Rules reached the model" rules "$verdicts"
  return 0
}

cline_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzk. Council in Cline CLI, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_CLINE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  cline leg (SMOKE_CLINE_LEG=0) — Council in Cline is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-cline.XXXXXX")
  _cline_leg_drive "$origin" "$work"
  _cline_leg_judge "$work"
  rm -rf "$work"
  return 0
}
