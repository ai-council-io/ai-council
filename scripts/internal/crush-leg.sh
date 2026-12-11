# shellcheck shell=bash
# Smoke leg 16zz — Council in Crush, on a fake OpenAI-compatible model (HK-7.17).
#
# Real `crush` in a throwaway HOME (with Claude Code's folder too), its model set in crush.json to a
# stand-in, installed by the origin's own `install-hooks.sh` with a key the leg mints and revokes; the
# stand-in records every request, calls Council's list_projects by the name Crush lists it under, then a
# shell command (scripts/internal/crush_leg.py). It judges:
#
#   crush[installed]                    the installer named Crush with hooks, MCP, skill, rules
#   crush[hook-text-reaches-the-model]  the update notice reached the model, appended to a tool's answer
#   crush[call-reaches-council]         the model's list_projects call was answered by Council
#   crush[skill-reaches-the-model]      Council's skill was listed to the model from ~/.config/crush/skills
#   crush[rules-reach-the-model]        Council's block in ~/.config/crush/CRUSH.md reached the model
#   crush[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree Crush
#                                       runs in (Crush starts the bridge in its working folder, HK-7.43)
#   crush[call-is-attributed]         a tool call through Council's MCP bridge carried Crush's own session id,
#                                     from the marker session-marker wrote under Crush's process (HK-7.43)
#
# What it does not do: claim a completion checkpoint or rules with a prompt — Crush only observes the end
# of a turn and carries no text from TurnStart (measured on 0.104.0), and Council says so per agent; or
# sign in — the model is the stand-in's. Crush is SMOKE_CRUSH_BIN, else `crush` on PATH; a machine
# without one is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_CRUSH_BREAK=no-install (every marker), =registration (the hook text only),
# =no-agent (the hook text only: a registration naming no agent is refused, HK-7.7), =no-notice (the hook
# text only), =http-mcp (call-names-the-tree and call-is-attributed: Council's entry back in the remote form an earlier install
# wrote), =no-marker (call-is-attributed only: the
# session-marker registration taken out). Off: SMOKE_CRUSH_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _crush_leg_drive ORIGIN WORK — run Crush and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_crush_leg_sees_its_own_defect.py.
_crush_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/crush_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_crush_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "crush leg not run: $skipped" "crush[...] — Council in Crush is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/crush_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "crush[installed] the origin's installer put hooks, MCP, the skill and rules into Crush" installed "$verdicts"
  assert_leg_verdict "crush[hook-text-reaches-the-model] the hook program's update notice reached the model in a tool's answer" hook "$verdicts"
  assert_leg_verdict "crush[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "crush[skill-reaches-the-model] Council's skill was listed to the model from Crush's skills directory" skill "$verdicts"
  assert_leg_verdict "crush[rules-reach-the-model] Council's block in CRUSH.md reached the model" rules "$verdicts"
  assert_leg_verdict "crush[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Crush runs in" tree "$verdicts"
  assert_leg_verdict "crush[call-is-attributed] a tool call through Council's MCP bridge carried Crush's own session id from the hook's marker" attributed "$verdicts"
  return 0
}

crush_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zz. Council in Crush, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_CRUSH_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  crush leg (SMOKE_CRUSH_LEG=0) — Council in Crush is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-crush.XXXXXX")
  _crush_leg_drive "$origin" "$work"
  _crush_leg_judge "$work"
  rm -rf "$work"
  return 0
}
