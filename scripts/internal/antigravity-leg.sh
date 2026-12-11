# shellcheck shell=bash
# Smoke leg 16zx — Council in Antigravity CLI, on a fake Gemini API (HK-6.9).
#
# Real `agy` in a throwaway HOME (with Claude Code's folder too), its model provider set to the Gemini
# API and pointed at a stand-in by GOOGLE_GEMINI_BASE_URL, installed by the origin's own
# `install-hooks.sh` with a key the leg mints and revokes; the stand-in records every request, calls
# Council's list_projects by the name agy lists it under, then a shell command
# (scripts/internal/antigravity_leg.py). It judges:
#
#   antigravity[installed]                    the installer named Antigravity with hooks, MCP, skill, rules
#   antigravity[hook-text-reaches-the-model]  the update notice reached the model (a systemMessage step
#                                             injected from PreInvocation)
#   antigravity[call-reaches-council]         the model's list_projects call was answered by Council
#   antigravity[council-trusted]              a second run with no approval bypass got Council's answer
#                                             too: the install trusted Council's server (HK-D18)
#   antigravity[skill-reaches-the-model]      Council's skill was listed to the model from ~/.gemini
#   antigravity[rules-reach-the-model]        Council's block in ~/.gemini/GEMINI.md reached the model
#   antigravity[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree Antigravity
#                                             runs in (it starts the bridge in its working folder, HK-7.43)
#   antigravity[call-is-attributed]           a tool call through Council's MCP bridge carried Antigravity's own conversation id,
#                                             from the marker session-marker wrote under Antigravity's process (HK-7.43)
#
# What it does not do: sign in — the API key and the model are the stand-in's. The main run passes
# --dangerously-skip-permissions (a sandbox only) for agy's own shell command; the second run passes no
# bypass (scripts/internal/leg_trust.py). agy is SMOKE_AGY_BIN,
# else `agy` on PATH; a machine without one is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_AGY_BREAK=no-install (every marker), =registration (the hook text only),
# =no-agent (the hook text only: a registration naming no agent is refused, HK-7.7), =no-notice (the
# hook text only), =no-trust (council-trusted only: Council's mcp(ai-council/*) taken out of
# permissions.allow), =http-mcp (call-names-the-tree and call-is-attributed: Council's entry back in the remote form an
# earlier install wrote), =no-marker (call-is-attributed only: the
# session-marker registration taken out). Off: SMOKE_AGY_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _antigravity_leg_drive ORIGIN WORK — run agy and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_antigravity_leg_sees_its_own_defect.py.
_antigravity_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/antigravity_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_antigravity_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "antigravity leg not run: $skipped" "antigravity[...] — Council in Antigravity CLI is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/antigravity_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "antigravity[installed] the origin's installer put hooks, MCP, the skill and rules into Antigravity" installed "$verdicts"
  assert_leg_verdict "antigravity[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "antigravity[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "antigravity[council-trusted] Council answered in a run with no approval bypass: the install trusted Council's server" trusted "$verdicts"
  assert_leg_verdict "antigravity[skill-reaches-the-model] Council's skill was listed to the model from a skills directory under ~/.gemini" skill "$verdicts"
  assert_leg_verdict "antigravity[rules-reach-the-model] Council's block in GEMINI.md reached the model" rules "$verdicts"
  assert_leg_verdict "antigravity[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Antigravity runs in" tree "$verdicts"
  assert_leg_verdict "antigravity[call-is-attributed] a tool call through Council's MCP bridge carried Antigravity's own conversation id from the hook's marker" attributed "$verdicts"
  return 0
}

antigravity_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zx. Council in Antigravity CLI, on a fake Gemini API ---"
  if [ "${SMOKE_AGY_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  antigravity leg (SMOKE_AGY_LEG=0) — Council in Antigravity CLI is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-agy.XXXXXX")
  _antigravity_leg_drive "$origin" "$work"
  _antigravity_leg_judge "$work"
  rm -rf "$work"
  return 0
}
