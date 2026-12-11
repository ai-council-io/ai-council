# shellcheck shell=bash
# Smoke leg 16zzc — Council in Factory Droid, on a fake OpenAI-compatible model (HK-7.35).
#
# Real `droid` in a throwaway HOME, no sign-in, in a git copy of the smoke's analysed project, its model a
# stand-in given as Droid's own custom model, installed by the origin's own `install-hooks.sh` with a key
# the leg mints and revokes; the stand-in records every request, searches a folder of the project with
# Droid's Execute without asking the knowledge base, reads a file the leg wrote two entries on, then
# searches for Council's list_projects and calls it by the name Droid lists it under, then makes two shell
# calls with no path, naming a term of the leg's own in its own words five times before them, sending a
# call again whenever its refusal says to (scripts/internal/factory_leg.py). It judges:
#
#   factory[installed]                    the installer named Factory Droid with hooks, MCP, skill, rules
#   factory[gate-refusal-reaches-the-model]  the KB gate refused the search, and its refusal reached the
#                                         model as the call's answer (HK-7.38)
#   factory[context-reaches-the-model]    the bodies of the leg's entries on the file reached the model whole,
#                                         in the hand-over that refused its read: Droid's model reads nothing
#                                         beside a call (HK-7.38, part 2)
#   factory[rulebook-reaches-the-model]   the project's rulebook reached the model in exactly one refusal
#   factory[recall-reaches-the-model]     the recall hint naming the term and the leg's entry about it reached
#                                         the model as a refusal handing it over (HK-7.38, part 2b)
#   factory[hook-text-reaches-the-model]  the update notice reached the model with the prompt
#   factory[call-reaches-council]         the model's list_projects call was answered by Council
#   factory[self-update-runs]             the session's start checked the install against the stand
#   factory[skill-reaches-the-model]      Council's skill was listed to the model
#   factory[rules-reach-the-model]        Council's block in ~/.factory/AGENTS.md reached the model
#   factory[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree Droid
#                                         runs in (it starts the bridge in its working folder, HK-7.43)
#   factory[call-is-attributed]           that tool call carried Droid's own session id, from the marker the
#                                         session-marker hook wrote under Droid's process (HK-7.43)
#
# What it does not do: raise Droid's autonomy — `droid exec` runs as a person types it; or sign in — the
# model is the stand-in's. Droid is SMOKE_FACTORY_BIN, else `droid` on
# PATH; a machine without one is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_FACTORY_BREAK=no-install (every marker), =registration (the gate, the hook
# text, the self-update and the call's session: Droid runs a call whose hook failed, measured on 1.25.0),
# =no-agent (the same: a registration naming no agent is refused, HK-7.7), =no-notice
# (the hook text only), =http-mcp (call-names-the-tree and call-is-attributed: Council's entry back in the remote form an
# earlier install wrote), =no-marker (call-is-attributed only: the session-marker registration taken
# out), =no-gate (the gate only: kb-gate taken out of Droid's hooks), =no-context (the file's knowledge
# only), =no-deliver (the file's knowledge, the rulebook and recall: nothing hands the queue over),
# =no-recall (recall only). A smoke with no analysed project (PROJECT_ID, SMOKE_REPO_HOST_PATH) gets a
# WARN for the gate, the file's knowledge, the rulebook and recall. Off: SMOKE_FACTORY_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _factory_leg_drive ORIGIN WORK — run Droid and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_factory_leg_sees_its_own_defect.py.
_factory_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" FACTORY_LEG_PROJECT_ID="${PROJECT_ID:-}" FACTORY_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/factory_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_factory_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "factory leg not run: $skipped" "factory[...] — Council in Factory Droid is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/factory_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "factory[installed] the origin's installer put hooks, MCP, the skill and rules into Factory Droid" installed "$verdicts"
  assert_leg_verdict_on_project "factory[gate-refusal-reaches-the-model] the KB gate's refusal of an unasked search reached the model" gate "$verdicts"
  assert_leg_verdict_on_project "factory[context-reaches-the-model] the leg's entries on the file reached the model whole, in the refusal of its read" context "$verdicts"
  assert_leg_verdict_on_project "factory[rulebook-reaches-the-model] the project's rulebook reached the model in exactly one refusal" rulebook "$verdicts"
  assert_leg_verdict_on_project "factory[recall-reaches-the-model] the recall hint naming the leg's term reached the model as a refusal" recall "$verdicts"
  assert_leg_verdict "factory[hook-text-reaches-the-model] the hook program's update notice reached the model with the prompt" hook "$verdicts"
  assert_leg_verdict "factory[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "factory[self-update-runs] the session's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "factory[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "factory[rules-reach-the-model] Council's block in ~/.factory/AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "factory[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Droid runs in" tree "$verdicts"
  assert_leg_verdict "factory[call-is-attributed] a tool call through Council's MCP bridge carried Droid's own session id from the hook's marker" attributed "$verdicts"
  return 0
}

factory_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzc. Council in Factory Droid, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_FACTORY_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  factory leg (SMOKE_FACTORY_LEG=0) — Council in Factory Droid is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-factory.XXXXXX")
  _factory_leg_drive "$origin" "$work"
  _factory_leg_judge "$work"
  rm -rf "$work"
  return 0
}
