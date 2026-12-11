# shellcheck shell=bash
# Smoke leg 16zzb — Council in GitHub Copilot CLI, on a fake OpenAI-compatible model (HK-7.35).
#
# Real `copilot` in a throwaway HOME, offline, in a git copy of the smoke's analysed project, its model a
# stand-in reached as Copilot's own provider, installed by the origin's own `install-hooks.sh` with a key
# the leg mints and revokes; the stand-in records every request, searches a folder of the project with
# Copilot's shell without asking the knowledge base, reads a file of the project the leg wrote an entry
# about with Copilot's view, then calls Council's list_projects by the name Copilot lists it under
# (scripts/internal/copilot_leg.py). It judges:
#
#   copilot[installed]                    the installer named Copilot CLI with hooks, MCP, skill, rules and
#                                         told the person what `copilot -p` needs to call Council
#   copilot[hook-text-reaches-the-model]  the update notice reached the model with the prompt
#   copilot[gate-refusal-reaches-the-model]  the KB gate refused the search, and its refusal reached the
#                                         model as the search's answer (HK-7.37)
#   copilot[context-reaches-the-model]    the body of the leg's entry on the file reached the model whole,
#                                         beside the view call (HK-7.37)
#   copilot[rulebook-reaches-the-model]   the window's first call was refused with the project's rulebook
#                                         whole, and once: Copilot's own record confirmed the hand-over
#                                         (HK-7.37 part 2b; the stand-in sends a handed-over call again)
#   copilot[recall-reaches-the-model]     a term the model named five times in its own words was answered,
#                                         beside its next shell call, by the hint naming the leg's entry on it
#                                         (HK-7.37 part 2c)
#   copilot[call-reaches-council]         the model's list_projects call was answered by Council
#   copilot[call-is-attributed]           that call reached Council carrying Copilot's own session id, which
#                                         the session-marker hook published for the bridge (HK-7.37 part 2d;
#                                         a recording proxy stands between the bridge and the stand)
#   copilot[self-update-runs]             the session's start checked the install against the stand
#   copilot[skill-reaches-the-model]      Council's skill was listed to the model
#   copilot[rules-reach-the-model]        Council's block in copilot-instructions.md reached the model
#
# What it does not do: skip Copilot's approval prompts — the run passes only --allow-tool=ai-council, what the
# installer tells the person (copilot -p runs the search, a reading shell command, without asking, so
# only the gate refuses it); or sign in — the model is the stand-in's. Copilot CLI is SMOKE_COPILOT_BIN, else `copilot` on PATH; a machine without one is told so
# in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_COPILOT_BREAK=no-install (every marker), =registration (the hook text, the
# gate, the file's context and the self-update), =no-agent (the same: a registration naming no agent is refused, HK-7.7),
# =no-notice (the hook text only), =no-gate (the gate only: kb-gate taken out of Copilot's hooks),
# =no-context (the file's context only: context taken out), =no-deliver (the rulebook only: deliver-to-agent
# taken out), =no-recall (recall only: recall-trigger taken out), =no-marker (the call's session only:
# session-marker taken out). A smoke with no analysed project
# (PROJECT_ID, SMOKE_REPO_HOST_PATH) gets a WARN for the gate, the file's context, the rulebook and recall.
# Off: SMOKE_COPILOT_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _copilot_leg_drive ORIGIN WORK — run Copilot CLI and leave the evidence in WORK; a stand-in replaces it
# in tests/unit/test_release_gate/test_the_copilot_leg_sees_its_own_defect.py.
_copilot_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" COPILOT_LEG_PROJECT_ID="${PROJECT_ID:-}" COPILOT_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/copilot_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_copilot_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "copilot leg not run: $skipped" "copilot[...] — Council in GitHub Copilot CLI is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/copilot_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "copilot[installed] the origin's installer put hooks, MCP, the skill and rules into Copilot CLI" installed "$verdicts"
  assert_leg_verdict "copilot[hook-text-reaches-the-model] the hook program's update notice reached the model with the prompt" hook "$verdicts"
  assert_leg_verdict_on_project "copilot[gate-refusal-reaches-the-model] the KB gate's refusal of an unasked search reached the model" gate "$verdicts"
  assert_leg_verdict_on_project "copilot[context-reaches-the-model] the context hook handed the file's knowledge to the model whole, beside the call" context "$verdicts"
  assert_leg_verdict_on_project "copilot[rulebook-reaches-the-model] the deliver-to-agent hook handed the project's rulebook to the model whole, once" rulebook "$verdicts"
  assert_leg_verdict_on_project "copilot[recall-reaches-the-model] the recall hook named the base's entry on a term the model kept saying" recall "$verdicts"
  assert_leg_verdict "copilot[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "copilot[call-is-attributed] Council's MCP bridge named Copilot's own session on the model's call" attributed "$verdicts"
  assert_leg_verdict "copilot[self-update-runs] the session's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "copilot[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "copilot[rules-reach-the-model] Council's block in copilot-instructions.md reached the model" rules "$verdicts"
  return 0
}

copilot_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzb. Council in GitHub Copilot CLI, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_COPILOT_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  copilot leg (SMOKE_COPILOT_LEG=0) — Council in GitHub Copilot CLI is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-copilot.XXXXXX")
  _copilot_leg_drive "$origin" "$work"
  _copilot_leg_judge "$work"
  rm -rf "$work"
  return 0
}
