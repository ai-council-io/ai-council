# shellcheck shell=bash
# Smoke leg 16zzg — Council in Kimi Code CLI, on a fake OpenAI-compatible model (HK-7.35, HK-7.40).
#
# Real `kimi` in a throwaway HOME, no sign-in, its model a stand-in given as Kimi's own provider in
# ~/.kimi-code/config.toml — the file Council's [[hooks]] join — installed by the origin's own
# `install-hooks.sh` with a key the leg mints and revokes, run in a git copy of the smoke's analysed
# project; the stand-in records every request, searches a folder of the project without asking the
# knowledge base, reads a file the leg wrote two entries on, calls Council's list_projects by its name, then
# makes the two shell calls of recall (scripts/internal/kimi_leg.py). It judges:
#
#   kimi[installed]                    the installer named Kimi Code CLI with hooks, MCP, skill, rules
#   kimi[hook-text-reaches-the-model]  the update notice reached the model with the prompt
#   kimi[call-reaches-council]         the model's list_projects call was answered by Council
#   kimi[self-update-runs]             the session's start checked the install against the stand
#   kimi[skill-reaches-the-model]      Council's skill was listed to the model
#   kimi[rules-reach-the-model]        Council's block in ~/.kimi-code/AGENTS.md reached the model
#   kimi[call-names-the-tree]          a tool call through Council's MCP bridge named the working tree Kimi Code
#                                      runs in (it starts the bridge in its working folder, HK-7.43)
#   kimi[call-is-attributed]           that tool call carried Kimi's own session id, from the marker the
#                                      session-marker hook wrote under Kimi's process (HK-7.43)
#   kimi[gate-refusal-reaches-the-model]  the KB gate's refusal of the unasked search reached the model (HK-7.40)
#   kimi[context-reaches-the-model]    the leg's entries on the file reached the model whole, in the refusal
#                                      of its read — Kimi hands its model nothing beside a call
#   kimi[rulebook-reaches-the-model]   the project's rulebook reached the model in exactly one refusal
#   kimi[recall-reaches-the-model]     the recall hint naming the leg's term reached the model as a refusal
#
# The last four need the smoke's analysed project (PROJECT_ID, SMOKE_REPO_HOST_PATH); without one each is a WARN.
# What it does not do: hold the end of a turn — kimi -p ends its session before a held turn's reason reaches
# the model; skip Kimi's approval — kimi -p runs Council's tools, Bash and Read without asking (measured on
# 2.8.1); or sign in — the model is the stand-in's. Kimi is SMOKE_KIMI_BIN, else `kimi` on PATH (with
# Node 22.19 or newer on PATH); a machine without one is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_KIMI_BREAK=no-install (every marker), =registration (the hook text and the
# self-update), =no-agent (the same: a registration naming no agent is refused, HK-7.7), =no-notice (the
# hook text only), =http-mcp (call-names-the-tree and call-is-attributed: Council's entry back in the remote form an
# earlier install wrote), =no-marker (call-is-attributed only: the session-marker table taken out),
# =no-gate (the gate, and the file's knowledge: without the gate's "queued whole" refusal the read runs and its
# knowledge is handed over by a later call, not by the read's refusal — measured live 2026-12-09), =no-context
# (the file's knowledge only), =no-deliver (the file's knowledge, the rulebook
# and recall: nothing hands the queue over), =no-recall (recall only).
# Off: SMOKE_KIMI_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _kimi_leg_drive ORIGIN WORK — run Kimi and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_kimi_leg_sees_its_own_defect.py.
_kimi_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" KIMI_LEG_PROJECT_ID="${PROJECT_ID:-}" KIMI_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/kimi_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_kimi_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "kimi leg not run: $skipped" "kimi[...] — Council in Kimi Code CLI is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/kimi_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "kimi[installed] the origin's installer put hooks, MCP, the skill and rules into Kimi Code CLI" installed "$verdicts"
  assert_leg_verdict "kimi[hook-text-reaches-the-model] the hook program's update notice reached the model with the prompt" hook "$verdicts"
  assert_leg_verdict "kimi[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "kimi[self-update-runs] the session's start checked the install against the stand" self_update "$verdicts"
  assert_leg_verdict "kimi[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "kimi[rules-reach-the-model] Council's block in ~/.kimi-code/AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "kimi[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Kimi Code runs in" tree "$verdicts"
  assert_leg_verdict "kimi[call-is-attributed] a tool call through Council's MCP bridge carried Kimi Code's own session id from the hook's marker" attributed "$verdicts"
  assert_leg_verdict_on_project "kimi[gate-refusal-reaches-the-model] the KB gate's refusal of a search made without asking the base reached the model" gate "$verdicts"
  assert_leg_verdict_on_project "kimi[context-reaches-the-model] the leg's entries on the file reached the model whole, as the refusal of its read" context "$verdicts"
  assert_leg_verdict_on_project "kimi[rulebook-reaches-the-model] the project's rulebook reached the model in exactly one refusal" rulebook "$verdicts"
  assert_leg_verdict_on_project "kimi[recall-reaches-the-model] the recall hint naming the leg's term reached the model as a refusal" recall "$verdicts"
  return 0
}

kimi_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzg. Council in Kimi Code CLI, on a fake OpenAI-compatible model ---"
  if [ "${SMOKE_KIMI_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  kimi leg (SMOKE_KIMI_LEG=0) — Council in Kimi Code CLI is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-kimi.XXXXXX")
  _kimi_leg_drive "$origin" "$work"
  _kimi_leg_judge "$work"
  rm -rf "$work"
  return 0
}
