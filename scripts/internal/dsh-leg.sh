# shellcheck shell=bash
# Smoke leg 16zza — Council in DeepSeek Harness, on a fake Anthropic Messages model (HK-6.8).
#
# Real `dsh` (headless profile) in a throwaway HOME (with Claude Code's folder and ~/.dsh), its model a
# stand-in at DEEPSEEK_BASE_URL, installed by the origin's own `install-hooks.sh` with a key the leg mints
# and revokes; the stand-in records every request, calls Council's list_projects by the name dsh lists it
# under, then a shell command (scripts/internal/dsh_leg.py). It judges:
#
#   dsh[installed]                    the installer named DeepSeek Harness with hooks, MCP, skill, rules
#   dsh[hook-text-reaches-the-model]  the update notice reached the model with a step of the turn
#   dsh[call-reaches-council]         the model's list_projects call was answered by Council
#   dsh[skill-reaches-the-model]      Council's skill was listed to the model
#   dsh[rules-reach-the-model]        Council's block in ~/.dsh/AGENTS.md reached the model
#   dsh[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree dsh runs in
#                                     (a recording proxy between the bridge and the stand, HK-7.43)
#   dsh[call-is-attributed]           that call carried dsh's own session id (its session folder) from the
#                                     marker the session-marker hook wrote under dsh's process (HK-7.43)
#   dsh[starts-without-council]       with Council's port accepting and never answering, dsh took its first
#                                     step within 20 s and its tools named why Council's are missing (HK-7.44)
#   dsh[council-s-tools-come-back]    once Council answered again, a later step of the same turn listed
#                                     Council's own tools (the bridge's tools/list_changed, HK-7.44)
#
# What it does not do: claim a completion checkpoint, rules with a prompt or the KB-first gate — Council
# does not register them for this agent and says why per agent; or sign in — the model is the stand-in's.
# dsh is SMOKE_DSH_BIN, else `dsh` on PATH; a machine without one is told so in a WARN that names what
# was not verified.
#
# Red on purpose, live: SMOKE_DSH_BREAK=no-install (every marker), =registration (the hook text and
# call-is-attributed: no hook runs), =no-agent (the same two: a registration naming no agent is refused,
# HK-7.7), =no-notice (the hook text only), =no-marker (call-is-attributed only: the session-marker hook out
# of the plugin's registration), =never-back (council-s-tools-come-back only: the gate never opens); a stand
# whose archive carries a bridge from before HK-7.44 reddens both Council-away markers.
# Off: SMOKE_DSH_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _dsh_leg_drive ORIGIN WORK — run DeepSeek Harness and leave the evidence in WORK; a stand-in replaces it
# in tests/unit/test_release_gate/test_the_dsh_leg_sees_its_own_defect.py.
_dsh_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/dsh_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_dsh_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "dsh leg not run: $skipped" "dsh[...] — Council in DeepSeek Harness is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/dsh_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "dsh[installed] the origin's installer put hooks, MCP, the skill and rules into DeepSeek Harness" installed "$verdicts"
  assert_leg_verdict "dsh[hook-text-reaches-the-model] the hook program's update notice reached the model with a step of the turn" hook "$verdicts"
  assert_leg_verdict "dsh[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "dsh[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "dsh[rules-reach-the-model] Council's block in ~/.dsh/AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "dsh[call-names-the-tree] a tool call through Council's MCP bridge named the working tree dsh runs in" tree "$verdicts"
  assert_leg_verdict "dsh[call-is-attributed] a tool call through Council's MCP bridge carried dsh's own session from the hook's marker" attributed "$verdicts"
  assert_leg_verdict "dsh[starts-without-council] with Council not answering, dsh took its first step within seconds and was told why" away-start "$verdicts"
  assert_leg_verdict "dsh[council-s-tools-come-back] once Council answered again, a later step of the same turn listed its tools" away-back "$verdicts"
  return 0
}

dsh_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zza. Council in DeepSeek Harness, on a fake Anthropic Messages model ---"
  if [ "${SMOKE_DSH_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  dsh leg (SMOKE_DSH_LEG=0) — Council in DeepSeek Harness is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-dsh.XXXXXX")
  _dsh_leg_drive "$origin" "$work"
  _dsh_leg_judge "$work"
  rm -rf "$work"
  return 0
}
