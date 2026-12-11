# shellcheck shell=bash
# Smoke leg 16zzf — Council in Goose, on a fake OpenAI-compatible model (HK-7.35).
#
# Real `goose` in a throwaway HOME, no sign-in, its model a stand-in named as Goose's openai provider,
# installed by the origin's own `install-hooks.sh` with a key the leg mints and revokes. Two runs: `goose
# run` — the stand-in records every request, calls Council's list_projects and answers — and `goose
# session` in a pseudo-terminal, closed before any prompt (scripts/internal/goose_leg.py). It judges:
#
#   goose[installed]                  the installer named Goose with hooks, MCP, skill and rules
#   goose[banner-reaches-the-person]  the update notice outlived goose run (which shows a session-start
#                                     hook's output to nobody) and reached the person as a banner when
#                                     goose session opened
#   goose[call-reaches-council]       the model's list_projects call was answered by Council
#   goose[self-update-runs]           the session's start checked the install against the stand
#   goose[skill-reaches-the-model]    Council's skill was listed to the model
#   goose[rules-reach-the-model]      Council's block in ~/.config/goose/.goosehints reached the model
#   goose[call-names-the-tree]        a tool call through Council's MCP bridge named the working tree Goose
#                                     runs in (Goose starts the bridge extension in its working folder, HK-7.43)
#   goose[call-is-attributed]       a tool call through Council's MCP bridge carried Goose's own session,
#                                   from the marker session-marker wrote under Goose's process (HK-7.43)
#
# What it does not do: claim a hook's text reaches Goose's model — Goose reads nothing a hook prints on a
# prompt or after a call, and the turn-end checklist needs a Council project with changes; claim the
# KB-first gate or a file's knowledge — Council says per agent why not; or sign in — the model is the
# stand-in's. Goose is SMOKE_GOOSE_BIN, else `goose` on PATH; a machine without one is told so in a WARN
# that names what was not verified.
#
# Red on purpose, live: SMOKE_GOOSE_BREAK=no-install (every marker), =registration (the banner and the
# self-update), =no-agent (the same: a registration naming no agent is refused, HK-7.7), =no-notice (the
# banner only), =http-mcp (call-names-the-tree and call-is-attributed: Council's extension back in the remote form an earlier
# install wrote), =no-marker (call-is-attributed only: the
# session-marker registration taken out). Off: SMOKE_GOOSE_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _goose_leg_drive ORIGIN WORK — run Goose and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_goose_leg_sees_its_own_defect.py.
_goose_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/goose_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_goose_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "goose leg not run: $skipped" "goose[...] — Council in Goose is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/goose_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "goose[installed] the origin's installer put hooks, MCP, the skill and rules into Goose" installed "$verdicts"
  assert_leg_verdict "goose[banner-reaches-the-person] the hook program's update notice outlived goose run and reached the person when goose session opened" banner "$verdicts"
  assert_leg_verdict "goose[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "goose[self-update-runs] the session's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "goose[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "goose[rules-reach-the-model] Council's block in ~/.config/goose/.goosehints reached the model" rules "$verdicts"
  assert_leg_verdict "goose[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Goose runs in" tree "$verdicts"
  assert_leg_verdict "goose[call-is-attributed] a tool call through Council's MCP bridge carried Goose's own session from the hook's marker" attributed "$verdicts"
  return 0
}

goose_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzf. Council in Goose, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_GOOSE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  goose leg (SMOKE_GOOSE_LEG=0) — Council in Goose is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-goose.XXXXXX")
  _goose_leg_drive "$origin" "$work"
  _goose_leg_judge "$work"
  rm -rf "$work"
  return 0
}
