# shellcheck shell=bash
# Smoke leg 16zzn — Council in GitHub Copilot in VS Code: the MCP bridge names the workspace's tree (HK-7.43).
#
# Real VS Code under xvfb-run in a throwaway HOME, Council installed by the origin's own `install-hooks.sh`
# with a key the leg mints and revokes, a recording proxy between Council's bridge and the stand, and a
# git folder of the leg's own open in the window; an extension of the leg (vscode_leg_driver/) starts VS
# Code's MCP servers and calls Council's list_projects through the language-model tool API, as Copilot
# Chat does (scripts/internal/vscode_leg.py). It judges:
#
#   vscode[installed]                       the installer named GitHub Copilot in VS Code with mcp
#   vscode[call-reaches-council]            Council's list_projects answered VS Code
#   vscode[call-names-the-workspace-tree]   that call reached Council carrying the tree of the folder VS
#                                           Code had open — VS Code starts the server in HOME, so only the
#                                           client's MCP roots can tell the bridge (HK-7.43)
#
# What it does not do: sign in to Copilot or run its chat. VS Code is SMOKE_VSCODE_BIN, else `code` on
# PATH, and xvfb-run must be there; a machine without them is told so in a WARN that names what was not
# verified.
#
# Red on purpose, live: SMOKE_VSCODE_BREAK=no-install (every marker), =no-workspace (the tree only: the
# window opens no folder). Off: SMOKE_VSCODE_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _vscode_leg_drive ORIGIN WORK — run VS Code and leave the evidence in WORK; a stand-in replaces it in
# tests/unit/test_release_gate/test_the_vscode_leg_sees_its_own_defect.py.
_vscode_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/vscode_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_vscode_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  if [ -n "$skipped" ]; then
    warn "vscode leg not run: $skipped" "vscode[...] — Council in GitHub Copilot in VS Code is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/vscode_leg.py" judge "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "vscode[installed] the origin's installer put Council's MCP bridge into VS Code" installed "$verdicts"
  assert_leg_verdict "vscode[call-reaches-council] Council's list_projects answered VS Code" call "$verdicts"
  assert_leg_verdict "vscode[call-names-the-workspace-tree] Council's MCP bridge named the tree of the folder VS Code had open" tree "$verdicts"
  return 0
}

vscode_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzn. Council in GitHub Copilot in VS Code: the bridge names the workspace's tree ---"
  if [ "${SMOKE_VSCODE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  vscode leg (SMOKE_VSCODE_LEG=0) — Council in GitHub Copilot in VS Code is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-vscode.XXXXXX")
  _vscode_leg_drive "$origin" "$work"
  _vscode_leg_judge "$work"
  rm -rf "$work"
  return 0
}
