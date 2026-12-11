# shellcheck shell=bash
# Smoke leg 16zr — Council in Qwen Code, on a fake model (HK-7.5).
#
# Real `qwen` in a throwaway HOME, installed by the origin's own `install-hooks.sh` with a key the
# leg mints and revokes, in the smoke's analysed project; the model is a stand-in OpenAI chat API
# that records every request. With its shell it searches a folder of that project the base knows
# nothing about, reads a file the leg wrote an entry about, then calls Council's `list_projects` the
# way Qwen offers it — a deferred tool,
# looked up with tool_search and run with tool_call (scripts/internal/qwen_leg.py). The leg then
# judges what reached the model and what the stand recorded:
#
#   qwen[installed]                    the installer named Qwen Code and put all four levels into it
#   qwen[rules-reach-the-model]        Council's block from ~/.qwen/QWEN.md is in the request
#   qwen[skill-reaches-the-model]      the ai-council skill is listed in the request
#   qwen[hook-text-reaches-the-model]  the update notice the hook program prints is in the request
#   qwen[gate-refusal-reaches-the-model] the KB gate refused a search of code nobody asked the base
#                                      about, and its refusal is what the model got back
#   qwen[recall-reaches-the-model]     the model named a term five times in its own words, and recall's
#                                       hint named the leg's entry beside the read (HK-7.42)
#   qwen[context-reaches-the-model]    the leg's entry on the file read reached the model whole, in
#                                      the read's answer, uncut by Qwen
#   qwen[call-reaches-council]         the model's call of list_projects was answered by Council
#   qwen[council-trusted]              a second run with no approval bypass got Council's answer too:
#                                      the install trusted Council's server (HK-D18)
#   qwen[call-names-qwen]              the stand recorded the session under Qwen's MCP client
#   qwen[call-is-attributed]           a tool call through Council's MCP bridge carried Qwen's own session
#                                      id, from the marker session-marker wrote under Qwen's process (HK-7.43)
#
# What it does not do: change what Qwen asks a person about its own tools. The main run passes
# --approval-mode yolo (a sandbox only) for Qwen's own shell; the second run passes no bypass
# (scripts/internal/leg_trust.py). A machine without
# `qwen` is told so in a WARN, which names what was not verified.
#
# Red on purpose, live: SMOKE_QWEN_BREAK=no-install (every marker but none it cannot see),
# =registration, =no-agent, =no-notice (the hook text only), =no-gate (the gate refusal only: kb-gate
# taken out of Qwen's hooks), =claude-channels (the context only: the hook registered as Claude
# Code's queues a render past 8 000 characters, and nothing drains the queue for Qwen), =no-trust
# (council-trusted only: Council's trust: true taken out of settings.json), =no-recall (the recollection
# only: recall-trigger taken out of Qwen's hooks), =http-mcp (call-names-the-tree and call-is-attributed
# both: Council's entry put back in the remote form an install before HK-7.43 wrote), =no-marker
# (call-is-attributed only: the session-marker registration taken out). A smoke with
# no analysed project (PROJECT_ID, SMOKE_REPO_HOST_PATH) gets a WARN for the gate and the context.
# Off: SMOKE_QWEN_LEG=0.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _qwen_leg_drive ORIGIN WORK — run Qwen and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_qwen_leg_sees_its_own_defect.py.
_qwen_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" QWEN_LEG_PROJECT_ID="${PROJECT_ID:-}" QWEN_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/qwen_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_qwen_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "qwen leg not run: $skipped" "qwen[...] — Council in Qwen Code is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/qwen_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "qwen[installed] the origin's installer put hooks, MCP, skill and rules into Qwen Code" installed "$verdicts"
  assert_leg_verdict "qwen[rules-reach-the-model] Council's QWEN.md block reached the model" rules "$verdicts"
  assert_leg_verdict "qwen[skill-reaches-the-model] the ai-council skill reached the model" skill "$verdicts"
  assert_leg_verdict "qwen[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict_on_project "qwen[gate-refusal-reaches-the-model] the KB gate refused a search of unasked-about code, and the model got the refusal" gate "$verdicts"
  assert_leg_verdict_on_project "qwen[context-reaches-the-model] the file's context reached the model whole, uncut by Qwen" context "$verdicts"
  assert_leg_verdict_on_project "qwen[recall-reaches-the-model] a recollection naming the leg's entry in the base reached the model" recall "$verdicts"
  assert_leg_verdict "qwen[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "qwen[council-trusted] Council answered in a run with no approval bypass: the install trusted Council's server" trusted "$verdicts"
  assert_leg_verdict "qwen[call-names-qwen] the stand recorded the session under Qwen's MCP client" named "$verdicts"
  assert_leg_verdict "qwen[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Qwen runs in" tree "$verdicts"
  assert_leg_verdict "qwen[call-is-attributed] a tool call through Council's MCP bridge carried Qwen's own session id from the hook's marker" attributed "$verdicts"
  return 0
}

qwen_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zr. Council in Qwen Code, on a fake model ---"
  if [ "${SMOKE_QWEN_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  qwen leg (SMOKE_QWEN_LEG=0) — Council in Qwen Code is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-qwen.XXXXXX")
  _qwen_leg_drive "$origin" "$work"
  _qwen_leg_judge "$work"
  rm -rf "$work"
  return 0
}
