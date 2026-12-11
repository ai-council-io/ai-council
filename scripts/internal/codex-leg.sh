# shellcheck shell=bash
# Smoke leg 16zq — Council in Codex, on a fake model (HK-7.3).
#
# Real `codex` in a throwaway HOME, installed by the origin's own `install-hooks.sh` with a key the
# leg mints and revokes; the model is a stand-in Responses API that records every request. With its
# shell it searches a folder of the smoke's analysed project the base knows nothing about, then
# reads a file it does know, then calls Council's `list_projects` (scripts/internal/codex_leg.py).
# Before the run the leg writes a knowledge entry on that file, larger than Codex carries beside a
# call, and deletes it after. The leg then judges what reached the model and what the stand
# recorded:
#
#   codex[installed]                    the installer named Codex and put all four levels into it
#   codex[rules-reach-the-model]        Council's block from ~/.codex/AGENTS.md is in the request
#   codex[skill-reaches-the-model]      the ai-council skill is listed in the request
#   codex[hook-text-reaches-the-model]  the update notice the hook program prints is in the request
#   codex[gate-refusal-reaches-the-model] the KB gate refused a search of code nobody asked the base
#                                       about, and its refusal is what the model got back
#   codex[context-reaches-the-model]    the file's context, the leg's entry in it, reached the model uncut
#   codex[recall-reaches-the-model]     the model named a term five times in its own words, and recall's
#                                       hint named the leg's entry beside the read (HK-7.42)
#   codex[checkpoint-reaches-the-model] the completion checkpoint held the end of the turn (Codex runs in
#                                       a git copy of the project with a file the run created left
#                                       untracked) and reached the
#                                       model whole, within the bytes Codex carries in a held reason
#   codex[call-reaches-council]         the model's call of list_projects was answered by Council
#   codex[paid-review-asks-the-person]  the model's call of review_supplied_diff, a review the project pays
#                                       for, was refused by Codex rather than run unasked (HK-7.28)
#   codex[call-names-codex]             the stand recorded the session as Codex (codex, the agent its hooks
#                                       name, or codex-mcp-client, its MCP clientInfo) — not as Claude Code
#   codex[call-is-attributed]           that call reached Council through Council's MCP bridge carrying
#                                       Codex's own session id, from the marker the session-marker hook
#                                       wrote under Codex's process, and the tree Codex runs in (HK-7.43)
#
# What it does not do: trust the hook the way a person does. Codex runs a new hook only after
# `/hooks`; the leg passes --dangerously-bypass-hook-trust (a sandbox only). It approves no tool:
# list_projects runs under approval_policy "never" only because it says it only reads (HK-7.24);
# review_supplied_diff does not say so and is refused there (HK-7.28). Its patch names no file, so a
# run that let it through stops in the tool before any reviewer is asked.
# A machine without `codex` is told so in a WARN, which names what was not verified: the skip
# depends on the gate host, not on the product under test.
#
# Red on purpose, live: SMOKE_CODEX_BREAK=no-install (every marker), =registration (the hook text
# only), =no-agent (the hook text only: a registration that names no agent is refused, HK-7.7),
# =no-notice (the hook text only), =claude-channels (the context only: the hook registered as
# Claude Code's renders for a channel counted in characters, and Codex cuts it), =no-gate (the gate
# refusal only: kb-gate taken out of Codex's hooks), =no-recall (the recollection only: recall-trigger
# taken out of Codex's hooks), =hold-unmeasured (the checkpoint only: the hook
# registered as Qwen Code's asks for the whole checklist, and Codex cuts it), =approve (the paid review
# only: Council's server set to approve every tool for this run), =no-marker (the call's session only:
# session-marker taken out of Codex's hooks). A smoke with no analysed project (PROJECT_ID,
# SMOKE_REPO_HOST_PATH) gets a WARN for the context and the gate, as leg 16za does. Off: SMOKE_CODEX_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _codex_leg_drive ORIGIN WORK — run Codex and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_codex_leg_sees_its_own_defect.py.
_codex_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" CODEX_LEG_PROJECT_ID="${PROJECT_ID:-}" CODEX_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/codex_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_codex_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "codex leg not run: $skipped" "codex[...] — Council in Codex is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/codex_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "codex[installed] the origin's installer put hooks, MCP, skill and rules into Codex" installed "$verdicts"
  assert_leg_verdict "codex[rules-reach-the-model] Council's AGENTS.md block reached the model" rules "$verdicts"
  assert_leg_verdict "codex[skill-reaches-the-model] the ai-council skill reached the model" skill "$verdicts"
  assert_leg_verdict "codex[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict_on_project "codex[gate-refusal-reaches-the-model] the KB gate refused a search of unasked-about code, and the model got the refusal" gate "$verdicts"
  assert_leg_verdict_on_project "codex[context-reaches-the-model] the file's context reached the model whole, uncut by Codex" context "$verdicts"
  assert_leg_verdict_on_project "codex[recall-reaches-the-model] a recollection naming the leg's entry in the base reached the model" recall "$verdicts"
  assert_leg_verdict_on_project "codex[checkpoint-reaches-the-model] the completion checkpoint held the turn's end and reached the model whole" checkpoint "$verdicts"
  assert_leg_verdict "codex[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "codex[paid-review-asks-the-person] Codex refused the paid review_supplied_diff rather than run it unasked" paid "$verdicts"
  assert_leg_verdict "codex[call-names-codex] the stand recorded the session as Codex" named "$verdicts"
  assert_leg_verdict "codex[call-is-attributed] Council's MCP bridge named Codex's own session and tree on the model's call" attributed "$verdicts"
  return 0
}

codex_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zq. Council in Codex, on a fake model ---"
  if [ "${SMOKE_CODEX_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  codex leg (SMOKE_CODEX_LEG=0) — Council in Codex is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-codex.XXXXXX")
  _codex_leg_drive "$origin" "$work"
  _codex_leg_judge "$work"
  rm -rf "$work"
  return 0
}
