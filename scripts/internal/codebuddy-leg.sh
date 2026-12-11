# shellcheck shell=bash
# Smoke leg 16zzd — Council in CodeBuddy Code, on a fake OpenAI-compatible model (HK-7.35).
#
# Real `codebuddy` in a throwaway HOME, no sign-in, its model a stand-in given as CodeBuddy's own custom
# model, installed by the origin's own `install-hooks.sh` with a key the leg mints and revokes, run in a git
# copy of the smoke's analysed project; the stand-in records every request, searches a folder of the project
# without asking the knowledge base, reads a file the leg wrote two entries on, searches for Council's
# list_projects and calls it through DeferExecuteTool by the name the search found, then makes the two shell
# calls of recall (scripts/internal/codebuddy_leg.py). It judges:
#
#   codebuddy[installed]                    the installer named CodeBuddy with hooks, MCP, skill, rules,
#                                           and told the person how codebuddy -p lets Council's tools run
#   codebuddy[hook-text-reaches-the-model]  the update notice reached the model with the prompt
#   codebuddy[call-reaches-council]         the model's list_projects call was answered by Council
#   codebuddy[self-update-runs]             the session's start checked the install against the stand
#   codebuddy[skill-reaches-the-model]      Council's skill was listed to the model
#   codebuddy[rules-reach-the-model]        Council's block in ~/.codebuddy/CODEBUDDY.md reached the model
#   codebuddy[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree CodeBuddy
#                                           runs in (it starts the bridge in its working folder, HK-7.43)
#   codebuddy[call-is-attributed]           that tool call carried CodeBuddy's own session id, from the marker the
#                                           session-marker hook wrote under CodeBuddy's process (HK-7.43)
#   codebuddy[gate-refusal-reaches-the-model]  the KB gate's refusal of the unasked search reached the model (HK-7.39)
#   codebuddy[context-reaches-the-model]    the leg's entries on the file reached the model whole, in the refusal
#                                           of its read — CodeBuddy hands its model nothing beside a call
#   codebuddy[rulebook-reaches-the-model]   the project's rulebook reached the model in exactly one refusal
#   codebuddy[recall-reaches-the-model]     the recall hint naming the leg's term reached the model as a refusal
#
# The last four need the smoke's analysed project (PROJECT_ID, SMOKE_REPO_HOST_PATH); without one each is a WARN.
# What it does not do: skip CodeBuddy's approval — the run allows only Council's tools, as the installer tells a
# person to, so a Bash call the hooks let through is refused by CodeBuddy itself after them; or sign in — the
# model is the stand-in's. CodeBuddy is SMOKE_CODEBUDDY_BIN, else `codebuddy` on PATH; a machine without one is
# told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_CODEBUDDY_BREAK=no-install (every marker), =registration (the hook text and
# the self-update, and every hook that reads the session), =no-agent (the same: a registration naming no agent
# is refused, HK-7.7), =no-notice (the hook text only), =http-mcp (call-names-the-tree and call-is-attributed:
# Council's entry back in the remote form an earlier install wrote), =no-marker (call-is-attributed only: the
# session-marker registration taken out), =no-gate (the gate, and the file's knowledge: without the gate's
# "queued whole" refusal the read runs and its knowledge is handed over by a later call, not by the read's
# refusal — measured live 2026-12-09), =no-context (the file's knowledge only), =no-deliver (the file's knowledge,
# the rulebook and recall: nothing hands the queue over), =no-recall (recall only).
# Off: SMOKE_CODEBUDDY_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _codebuddy_leg_drive ORIGIN WORK — run CodeBuddy and leave the evidence in WORK; a stand-in replaces it
# in tests/unit/test_release_gate/test_the_codebuddy_leg_sees_its_own_defect.py.
_codebuddy_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" CODEBUDDY_LEG_PROJECT_ID="${PROJECT_ID:-}" CODEBUDDY_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/codebuddy_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_codebuddy_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "codebuddy leg not run: $skipped" "codebuddy[...] — Council in CodeBuddy Code is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/codebuddy_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "codebuddy[installed] the origin's installer put hooks, MCP, the skill and rules into CodeBuddy Code" installed "$verdicts"
  assert_leg_verdict "codebuddy[hook-text-reaches-the-model] the hook program's update notice reached the model with the prompt" hook "$verdicts"
  assert_leg_verdict "codebuddy[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "codebuddy[self-update-runs] the session's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "codebuddy[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "codebuddy[rules-reach-the-model] Council's block in ~/.codebuddy/CODEBUDDY.md reached the model" rules "$verdicts"
  assert_leg_verdict "codebuddy[call-names-the-tree] a tool call through Council's MCP bridge named the working tree CodeBuddy runs in" tree "$verdicts"
  assert_leg_verdict "codebuddy[call-is-attributed] a tool call through Council's MCP bridge carried CodeBuddy's own session id from the hook's marker" attributed "$verdicts"
  assert_leg_verdict_on_project "codebuddy[gate-refusal-reaches-the-model] the KB gate's refusal of an unasked search reached the model" gate "$verdicts"
  assert_leg_verdict_on_project "codebuddy[context-reaches-the-model] the leg's entries on the file reached the model whole, in the refusal of its read" context "$verdicts"
  assert_leg_verdict_on_project "codebuddy[rulebook-reaches-the-model] the project's rulebook reached the model in exactly one refusal" rulebook "$verdicts"
  assert_leg_verdict_on_project "codebuddy[recall-reaches-the-model] the recall hint naming the leg's term reached the model as a refusal" recall "$verdicts"
  return 0
}

codebuddy_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzd. Council in CodeBuddy Code, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_CODEBUDDY_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  codebuddy leg (SMOKE_CODEBUDDY_LEG=0) — Council in CodeBuddy Code is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-codebuddy.XXXXXX")
  _codebuddy_leg_drive "$origin" "$work"
  _codebuddy_leg_judge "$work"
  rm -rf "$work"
  return 0
}
