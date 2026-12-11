# shellcheck shell=bash
# Smoke leg 16zs — Council in Grok Build, on a fake model (HK-6.3).
#
# Real `grok` in a throwaway HOME (with Claude Code's folder too), installed by the origin's own
# `install-hooks.sh` with a key the leg mints and revokes; the model is a stand-in Anthropic Messages
# API (Grok's `api_backend = "messages"`) that records every request, calls Council's list_projects
# when Grok offers it, then a shell command (scripts/internal/grok_leg.py). The leg then judges:
#
#   grok[installed]                    the installer named Grok Build and put hooks and MCP into it
#   grok[hook-text-reaches-the-model]  the update notice reached the model after a tool — Council's
#                                      own Grok hook (PostToolUse): Grok's prompt carries no text
#   grok[imported-hooks-step-aside]    Claude Code's registration, which Grok imports, stepped aside
#   grok[call-reaches-council]         the model's list_projects call was answered by Council
#   grok[council-trusted]              a second run with no approval bypass got Council's answer too:
#                                      the install trusted Council's server (HK-D18)
#   grok[checkpoint-reaches-the-model] the completion checkpoint held the end of the turn, in a git
#                                      copy of the analysed project with a file the run created left
#                                      untracked, and reached
#                                      the model without Grok's cut (it keeps 10 000 characters)
#   grok[skill-reaches-the-model]      Council's skill was listed to the model from ~/.grok/skills
#   grok[rules-reach-the-model]        Council's rules file in ~/.grok/rules reached the model
#
# The main run passes --yolo (a sandbox only) for Grok's own file write; the second run passes no bypass
# (scripts/internal/leg_trust.py).
# What it does not do: sign in — the model is the stand-in, so a subscription is never used. Grok is
# SMOKE_GROK_BIN, else `grok` on PATH; a machine without one is told so in a WARN that names what
# was not verified: the skip depends on the gate host, not on the product under test.
#
# Red on purpose, live: SMOKE_GROK_BREAK=no-install (every marker), =registration (the hook text
# only), =no-agent (the hook text only: a registration that names no agent is refused, HK-7.7),
# =no-notice (the hook text only), =no-trust (council-trusted only: Council's [[permission.rules]] entry
# taken out of config.toml), =http-mcp (call-names-the-tree and call-is-attributed: Council's table put back in the remote
# form an earlier install wrote), =no-marker (call-is-attributed only: the session-marker registration taken out). The checkpoint is seen red with a hook program that asks Grok for
# the whole checklist (one older than Grok's measured channel, HK-6.10): Grok cuts it. A smoke with no
# analysed project (PROJECT_ID, SMOKE_REPO_HOST_PATH) gets a WARN for it. Off: SMOKE_GROK_LEG=0.
# Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _grok_leg_drive ORIGIN WORK — run Grok and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_grok_leg_sees_its_own_defect.py.
_grok_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" GROK_LEG_PROJECT_ID="${PROJECT_ID:-}" GROK_LEG_TREE="${SMOKE_REPO_HOST_PATH:-}" \
    python3 "$SCRIPT_DIR/grok_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_grok_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "grok leg not run: $skipped" "grok[...] — Council in Grok Build is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/grok_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "grok[installed] the origin's installer put hooks and MCP into Grok Build" installed "$verdicts"
  assert_leg_verdict "grok[hook-text-reaches-the-model] the hook program's update notice reached the model after a tool" hook "$verdicts"
  assert_leg_verdict "grok[imported-hooks-step-aside] Claude Code's registration, which Grok imports, stepped aside" aside "$verdicts"
  assert_leg_verdict "grok[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "grok[council-trusted] Council answered in a run with no approval bypass: the install trusted Council's server" trusted "$verdicts"
  assert_leg_verdict_on_project "grok[checkpoint-reaches-the-model] the completion checkpoint held the turn's end and reached the model whole" checkpoint "$verdicts"
  assert_leg_verdict "grok[skill-reaches-the-model] Council's skill was listed to the model from Grok's own skills directory" skill "$verdicts"
  assert_leg_verdict "grok[rules-reach-the-model] Council's rules file in Grok's rules directory reached the model" rules "$verdicts"
  assert_leg_verdict "grok[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Grok runs in" tree "$verdicts"
  assert_leg_verdict "grok[call-is-attributed] a tool call through Council's MCP bridge carried Grok's own session id from the hook's marker" attributed "$verdicts"
  return 0
}

grok_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zs. Council in Grok Build, on a fake model ---"
  if [ "${SMOKE_GROK_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  grok leg (SMOKE_GROK_LEG=0) — Council in Grok Build is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-grok.XXXXXX")
  _grok_leg_drive "$origin" "$work"
  _grok_leg_judge "$work"
  rm -rf "$work"
  return 0
}
