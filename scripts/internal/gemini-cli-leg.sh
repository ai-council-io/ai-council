# shellcheck shell=bash
# Smoke leg 16zy — Council in Gemini CLI, on a fake Gemini API (HK-6.9).
#
# Real `gemini` in a throwaway HOME (with Claude Code's folder too), its authentication set to a Gemini
# API key pointed at a stand-in by GOOGLE_GEMINI_BASE_URL, installed by the origin's own `install-hooks.sh`
# with a key the leg mints and revokes; the stand-in records every request, calls Council's list_projects
# by the name Gemini lists it under, then a shell command (scripts/internal/gemini_cli_leg.py). It judges:
#
#   gemini[installed]                    the installer named Gemini CLI with hooks, MCP, skill, rules
#   gemini[hook-text-reaches-the-model]  the update notice reached the model (BeforeAgent's additionalContext)
#   gemini[call-reaches-council]         the model's list_projects call was answered by Council
#   gemini[council-trusted]              a second run with no approval bypass got Council's answer too:
#                                        the install trusted Council's server (HK-D18)
#   gemini[checkpoint-reaches-the-model] the completion checkpoint held the end of the turn, in a git copy
#                                        of the analysed project with a file the run created left untracked, and the model got
#                                        no less of it than the hook got from Council
#   gemini[skill-reaches-the-model]      Council's skill was listed to the model from ~/.gemini/skills
#   gemini[rules-reach-the-model]        Council's block in ~/.gemini/GEMINI.md reached the model
#   gemini[call-names-the-tree]          a tool call through Council's MCP bridge named Gemini's working tree
#   gemini[call-is-attributed]           a tool call through Council's MCP bridge carried Gemini's own session
#                                        id, from the marker session-marker wrote under Gemini's process (HK-7.43)
#
# What it does not do: sign in — the API key and the model are the stand-in's — or trust a folder for the
# person (both runs pass --skip-trust, a sandbox only). The main run passes --yolo (a sandbox only) for
# Gemini's own shell command; the second run passes no bypass (scripts/internal/leg_trust.py). Gemini CLI is SMOKE_GEMINI_BIN, else `gemini` on
# PATH (Node 20 or later on PATH); a machine without one is told so in a WARN that names what was not
# verified.
#
# Red on purpose, live: SMOKE_GEMINI_BREAK=no-install (every marker), =registration (the hook text only),
# =no-agent (the hook text only: a registration naming no agent is refused, HK-7.7), =no-notice (the
# hook text only), =no-trust (council-trusted only: Council's trust: true taken out of settings.json),
# =http-mcp (call-names-the-tree and call-is-attributed: Council's entry put back in the remote form an earlier
# install wrote), =no-marker (call-is-attributed only: the session-marker registration taken out);
# =registration and =no-agent redden the checkpoint too (completion-check is one of the
# hooks they break). A smoke with no analysed project (PROJECT_ID, SMOKE_REPO_HOST_PATH) gets a WARN for
# the checkpoint. Off: SMOKE_GEMINI_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _gemini_cli_leg_drive ORIGIN WORK — run Gemini CLI and leave the evidence in WORK; a stand-in replaces it
# in tests/unit/test_release_gate/test_the_gemini_cli_leg_sees_its_own_defect.py.
_gemini_cli_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" GEMINI_LEG_PROJECT_ID="${PROJECT_ID:-}" GEMINI_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/gemini_cli_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_gemini_cli_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "gemini leg not run: $skipped" "gemini[...] — Council in Gemini CLI is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/gemini_cli_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "gemini[installed] the origin's installer put hooks, MCP, the skill and rules into Gemini CLI" installed "$verdicts"
  assert_leg_verdict "gemini[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "gemini[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "gemini[council-trusted] Council answered in a run with no approval bypass: the install trusted Council's server" trusted "$verdicts"
  assert_leg_verdict_on_project "gemini[checkpoint-reaches-the-model] the completion checkpoint held the turn's end and reached the model whole" checkpoint "$verdicts"
  assert_leg_verdict "gemini[skill-reaches-the-model] Council's skill was listed to the model from Gemini CLI's skills directory" skill "$verdicts"
  assert_leg_verdict "gemini[rules-reach-the-model] Council's block in GEMINI.md reached the model" rules "$verdicts"
  assert_leg_verdict "gemini[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Gemini runs in" tree "$verdicts"
  assert_leg_verdict "gemini[call-is-attributed] a tool call through Council's MCP bridge carried Gemini's own session id from the hook's marker" attributed "$verdicts"
  return 0
}

gemini_cli_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zy. Council in Gemini CLI, on a fake Gemini API ---"
  if [ "${SMOKE_GEMINI_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  gemini leg (SMOKE_GEMINI_LEG=0) — Council in Gemini CLI is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-gemini.XXXXXX")
  _gemini_cli_leg_drive "$origin" "$work"
  _gemini_cli_leg_judge "$work"
  rm -rf "$work"
  return 0
}
