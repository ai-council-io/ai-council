# shellcheck shell=bash
# Smoke leg 16zt — Council in Hermes Agent, on a fake model (HK-6.4).
#
# Real `hermes` in a throwaway HOME (with Claude Code's folder too), installed by the origin's own
# `install-hooks.sh` with a key the leg mints and revokes; the model is a stand-in OpenAI Chat
# Completions API that records every request, calls Council's list_projects (directly, or through
# Hermes's tool_search / tool_call), then a shell command (scripts/internal/hermes_leg.py). It judges:
#
#   hermes[installed]                    the installer named Hermes and put hooks, MCP and the skill in
#   hermes[approval-is-said]             the installer said Hermes asks the person to approve its hooks
#   hermes[hook-text-reaches-the-model]  the update notice reached the model (pre_llm_call's context)
#   hermes[call-reaches-council]         the model's list_projects call was answered by Council
#   hermes[skill-reaches-the-model]      Council's skill was listed to the model (Hermes prints no path)
#   hermes[self-update-runs]             the session's start checked the install against the origin
#                                        (on_session_start; the detached check's status, waited for)
#
# What it does not do: approve the hook the way a person does — the run passes --accept-hooks, a
# sandbox only — nor sign in: the model is the stand-in. Hermes is SMOKE_HERMES_BIN, else `hermes` on
# PATH; a machine without one is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_HERMES_BREAK=no-install (every marker), =registration (the hook text
# and the self-update only), =no-agent (the same two: a registration that names no agent is refused,
# HK-7.7), =no-notice (the hook text only). Off: SMOKE_HERMES_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _hermes_leg_drive ORIGIN WORK — run Hermes and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_hermes_leg_sees_its_own_defect.py.
_hermes_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/hermes_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_hermes_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "hermes leg not run: $skipped" "hermes[...] — Council in Hermes Agent is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/hermes_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "hermes[installed] the origin's installer put hooks, MCP and the skill into Hermes Agent" installed "$verdicts"
  assert_leg_verdict "hermes[approval-is-said] the installer said Hermes asks the person to approve Council's hooks" approval "$verdicts"
  assert_leg_verdict "hermes[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "hermes[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "hermes[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "hermes[self-update-runs] the session's start checked the install against the origin" self_update "$verdicts"
  return 0
}

hermes_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zt. Council in Hermes Agent, on a fake model ---"
  if [ "${SMOKE_HERMES_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  hermes leg (SMOKE_HERMES_LEG=0) — Council in Hermes Agent is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-hermes.XXXXXX")
  _hermes_leg_drive "$origin" "$work"
  _hermes_leg_judge "$work"
  rm -rf "$work"
  return 0
}
