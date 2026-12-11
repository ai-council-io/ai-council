# shellcheck shell=bash
# Smoke leg 16zzh — Council in Junie CLI, on a fake LiteLLM proxy (HK-7.35).
#
# Real `junie` in a throwaway HOME with JUNIE_HOME inside it (Junie ignores HOME), no JetBrains sign-in,
# its model a stand-in LiteLLM proxy (`--provider litellm`), installed by the origin's own
# `install-hooks.sh` with a key the leg mints and revokes; the stand-in records every request, enables
# Council's MCP server and calls its list_projects by Junie's name for it, then submits
# (scripts/internal/junie_leg.py). It judges:
#
#   junie[installed]                    the installer named Junie with hooks, MCP, skill, rules
#   junie[hook-text-reaches-the-model]  the update notice reached the model with the task
#   junie[call-reaches-council]         the model's list_projects call was answered by Council
#   junie[self-update-runs]             the session's start checked the install against the stand
#   junie[skill-reaches-the-model]      Council's skill was listed to the model
#   junie[rules-reach-the-model]        Council's block in $JUNIE_HOME/AGENTS.md reached the model
#   junie[gate-refusal-reaches-the-model]
#                                       the KB-first gate refused a search of a folder no question had opened,
#                                       and its refusal reached the model (needs the analysed project's
#                                       ledger/src; without one, a WARN)
#   junie[recall-reaches-the-model]     the model's own words reached recall's threshold and the hint naming
#                                       its term reached the model beside a call (needs the analysed project;
#                                       without one, a WARN)
#   junie[context-reaches-the-model]    the file's context, the leg's two entries in it, reached the model
#                                       whole beside the shell's read (needs the smoke's analysed project:
#                                       PROJECT_ID, SMOKE_REPO_HOST_PATH; without one, a WARN)
#   junie[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree Junie
#                                       runs in (Junie starts the bridge in a trusted project's folder, HK-7.43)
#   junie[call-is-attributed]           that tool call carried Junie's own session id, from the marker the
#                                       session-marker hook wrote under Junie's process (HK-7.43)
#
# What it does not do: hand the rulebook over through a refusal — a refusal carries no more than the text
# beside a call, which is how `project-conventions` delivers it at the prompt; skip Junie's approval — junie --task calls Council's tools without asking;
# or sign in — the model is the stand-in's. Junie is SMOKE_JUNIE_BIN, else `junie` on PATH; a machine
# without one is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_JUNIE_BREAK=no-install (every marker), =registration (the hook text, the
# self-update and the context), =no-agent (the same: a registration naming no agent is refused, HK-7.7),
# =no-notice (the hook text only), =claude-channels (the context only: the hook registered as Claude
# Code's reads the session's directory from cwd, Junie's own home), =http-mcp (call-names-the-tree and call-is-attributed:
# Council's entry back in the remote form an earlier install wrote), =no-marker (call-is-attributed only:
# the session-marker registration taken out). Off: SMOKE_JUNIE_LEG=0.
# Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _junie_leg_drive ORIGIN WORK — run Junie and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_junie_leg_sees_its_own_defect.py.
_junie_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" JUNIE_LEG_PROJECT_ID="${PROJECT_ID:-}" JUNIE_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/junie_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_junie_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "junie leg not run: $skipped" "junie[...] — Council in Junie CLI is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/junie_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "junie[installed] the origin's installer put hooks, MCP, the skill and rules into Junie" installed "$verdicts"
  assert_leg_verdict "junie[hook-text-reaches-the-model] the hook program's update notice reached the model with the task" hook "$verdicts"
  assert_leg_verdict "junie[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "junie[self-update-runs] the session's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "junie[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "junie[rules-reach-the-model] Council's block in \$JUNIE_HOME/AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict_on_project "junie[context-reaches-the-model] the file's context, the leg's entries in it, reached the model whole" context "$verdicts"
  assert_leg_verdict_on_project "junie[gate-refusal-reaches-the-model] the KB-first gate's refusal of a search reached the model" gate "$verdicts"
  assert_leg_verdict_on_project "junie[recall-reaches-the-model] the hint naming the model's own term reached it beside a call" recall "$verdicts"
  assert_leg_verdict "junie[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Junie runs in" tree "$verdicts"
  assert_leg_verdict "junie[call-is-attributed] a tool call through Council's MCP bridge carried Junie's own session id from the hook's marker" attributed "$verdicts"
  return 0
}

junie_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzh. Council in Junie CLI, on a fake LiteLLM proxy ---"
  if [ "${SMOKE_JUNIE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  junie leg (SMOKE_JUNIE_LEG=0) — Council in Junie CLI is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-junie.XXXXXX")
  _junie_leg_drive "$origin" "$work"
  _junie_leg_judge "$work"
  rm -rf "$work"
  return 0
}
