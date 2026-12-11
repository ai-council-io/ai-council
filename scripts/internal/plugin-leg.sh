# shellcheck shell=bash
# Smoke legs 16zu, 16zv, 16zw, 16zzi and 16zzj — Council in pi, oh-my-pi, opencode, Kilo Code and OpenClaw, on a
# fake model (HK-6.6, HK-6.7, HK-7.35): the agents that run Council's plugin in their own process.
#
# The real agent in a throwaway HOME (with Claude Code's folder too), installed by the origin's own
# `install-hooks.sh` with a key the leg mints and revokes; the model is a stand-in OpenAI Chat
# Completions API that records every request, calls Council's list_projects by the name the agent
# lists (oh-my-pi: the shell command it mounts it as), then a shell command (scripts/internal/plugin_leg.py).
# Each leg judges:
#
#   pi[installed] / omp[…] / opencode[…] / kilo[…]        the installer named the agent and put in its levels
#   pi[hook-text-reaches-the-model] / omp[…] / opencode[…] / kilo[…]  the update notice reached the model (the
#                                     message pi's extension returns on before_agent_start; opencode's system
#                                     text; the part Kilo's plugin adds to the person's message)
#   pi[call-reaches-council] / omp[…] / opencode[…]       the model's list_projects call was answered by Council
#   pi[skill-reaches-the-model] / omp[…] / opencode[…]    Council's skill was listed to the model (pi's from
#                                     its own ~/.pi/agent/skills, as pi prints the path)
#   pi[rules-reach-the-model] / omp[…] / opencode[…]      Council's block in the agent's AGENTS.md reached the model
#   pi[self-update-runs] / omp[…] / opencode[…] / kilo[…] the start checked the install against the origin (pi's
#                                     session_start; opencode's and Kilo's plugin.setup — the detached check's
#                                     status, waited for)
#   pi[call-names-the-tree] / omp[…] / opencode[…] / kilo[…] / openclaw[…]  a tool call through Council's MCP bridge named
#                                     the working tree the agent runs in (a recording proxy between the bridge
#                                     and the stand; the agent starts the bridge in its working folder, HK-7.43)
#   pi[call-is-attributed] / omp[…] / opencode[…] / kilo[…] / openclaw[…]  a tool call through the bridge carried the
#                                     agent's own session id (read off its record after the run) from the marker
#                                     the session-marker hook wrote under the agent's process (HK-7.43)
#
#   openclaw[installed] / […hook…] / […call…] / […skill…] / […rules…] / […self-update…] / […tree…] / […attributed…]  the same for OpenClaw,
#                                     whose plugin loads only once the person consents — the leg consents as a
#                                     person does, after the install (openclaw plugins install --link …
#                                     --accept-capabilities); the call goes through dispatch_action
#   openclaw[consent-named]           the installer told the person that command, and gave no consent itself
#
# What it does not do: sign in — the model is the stand-in. The agent is SMOKE_PI_BIN / SMOKE_OMP_BIN /
# SMOKE_OPENCODE_BIN / SMOKE_KILO_BIN / SMOKE_OPENCLAW_BIN, else `pi` / `omp` / `opencode` / `kilo` / `openclaw` on PATH; a machine without one is
# told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_PI_BREAK / SMOKE_OMP_BREAK / SMOKE_OPENCODE_BREAK / SMOKE_KILO_BREAK =no-install
# (every marker), =registration (the hook text, the self-update and call-is-attributed only: no hook runs),
# =no-agent (the same three: a registration naming no agent runs nothing), =no-notice (the hook text only),
# =no-marker (call-is-attributed only: the session-marker hook out of the plugin's registration), =http-mcp
# (call-names-the-tree and call-is-attributed only: Council's entry back in the remote form an earlier install
# wrote, so no bridge names either); SMOKE_OPENCLAW_BREAK takes the same and =no-consent (the hook text, the
# self-update and call-is-attributed: no consent, no plugin). Off: SMOKE_PI_LEG=0,
# SMOKE_OMP_LEG=0, SMOKE_OPENCODE_LEG=0, SMOKE_KILO_LEG=0, SMOKE_OPENCLAW_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _plugin_leg_drive AGENT ORIGIN WORK — run the agent and leave the evidence in WORK; a stand-in replaces it
# in tests/unit/test_release_gate/test_the_plugin_legs_see_their_own_defect.py.
_plugin_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/plugin_leg.py" drive "$1" "$2" "$3" >"$3/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$3/drive.log" | tr -d '"\\')" >"$3/evidence.json"
  return 0
}

# _plugin_leg_skipped WORK — the reason the drive gave for not running, or nothing.
_plugin_leg_skipped() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("skipped", ""))' "$1/evidence.json" 2>/dev/null || echo ""
}

_pi_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(_plugin_leg_skipped "$work")
  if [ -n "$skipped" ]; then
    warn "pi leg not run: $skipped" "pi[...] — Council in pi is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/plugin_leg.py" judge pi "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "pi[installed] the origin's installer put Council's extension, MCP, the skill and rules into pi" installed "$verdicts"
  assert_leg_verdict "pi[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "pi[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "pi[skill-reaches-the-model] Council's skill was listed to the model from pi's own skills directory" skill "$verdicts"
  assert_leg_verdict "pi[rules-reach-the-model] Council's block in ~/.pi/agent/AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "pi[self-update-runs] the start checked the install against the origin" self_update "$verdicts"
  assert_leg_verdict "pi[call-names-the-tree] a tool call through Council's MCP bridge named the working tree pi runs in" tree "$verdicts"
  assert_leg_verdict "pi[call-is-attributed] a tool call through Council's MCP bridge carried pi's own session from the hook's marker" attributed "$verdicts"
  return 0
}

_omp_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(_plugin_leg_skipped "$work")
  if [ -n "$skipped" ]; then
    warn "omp leg not run: $skipped" "omp[...] — Council in oh-my-pi is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/plugin_leg.py" judge oh-my-pi "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "omp[installed] the origin's installer put Council's extension, MCP, the skill and rules into oh-my-pi" installed "$verdicts"
  assert_leg_verdict "omp[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "omp[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "omp[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "omp[rules-reach-the-model] Council's block in ~/.omp/agent/AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "omp[self-update-runs] the start checked the install against the origin" self_update "$verdicts"
  assert_leg_verdict "omp[call-names-the-tree] a tool call through Council's MCP bridge named the working tree oh-my-pi runs in" tree "$verdicts"
  assert_leg_verdict "omp[call-is-attributed] a tool call through Council's MCP bridge carried oh-my-pi's own session from the hook's marker" attributed "$verdicts"
  return 0
}

_opencode_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(_plugin_leg_skipped "$work")
  if [ -n "$skipped" ]; then
    warn "opencode leg not run: $skipped" "opencode[...] — Council in opencode is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/plugin_leg.py" judge opencode "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "opencode[installed] the origin's installer put Council's plugin, MCP, the skill and rules into opencode" installed "$verdicts"
  assert_leg_verdict "opencode[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "opencode[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "opencode[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "opencode[rules-reach-the-model] Council's block in opencode's AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "opencode[self-update-runs] the start checked the install against the origin" self_update "$verdicts"
  assert_leg_verdict "opencode[call-names-the-tree] a tool call through Council's MCP bridge named the working tree opencode runs in" tree "$verdicts"
  assert_leg_verdict "opencode[call-is-attributed] a tool call through Council's MCP bridge carried opencode's own session from the hook's marker" attributed "$verdicts"
  return 0
}

_kilo_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(_plugin_leg_skipped "$work")
  if [ -n "$skipped" ]; then
    warn "kilo leg not run: $skipped" "kilo[...] — Council in Kilo Code is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/plugin_leg.py" judge kilo-code "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "kilo[installed] the origin's installer put Council's plugin, MCP, the skill and rules into Kilo Code" installed "$verdicts"
  assert_leg_verdict "kilo[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "kilo[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "kilo[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "kilo[rules-reach-the-model] Council's file in ~/.kilo/rules reached the model" rules "$verdicts"
  assert_leg_verdict "kilo[self-update-runs] the plugin's load checked the install against the origin" self_update "$verdicts"
  assert_leg_verdict "kilo[call-names-the-tree] a tool call through Council's MCP bridge named the working tree Kilo Code runs in" tree "$verdicts"
  assert_leg_verdict "kilo[call-is-attributed] a tool call through Council's MCP bridge carried Kilo Code's own session from the hook's marker" attributed "$verdicts"
  return 0
}

_openclaw_leg_judge() {
  local work="$1" verdicts skipped
  skipped=$(_plugin_leg_skipped "$work")
  if [ -n "$skipped" ]; then
    warn "openclaw leg not run: $skipped" "openclaw[...] — Council in OpenClaw is NOT verified on this run"
    return 0
  fi
  verdicts=$(python3 "$SCRIPT_DIR/plugin_leg.py" judge openclaw "$work" 2>&1) || verdicts='{}'
  assert_leg_verdict "openclaw[installed] the origin's installer put Council's plugin, MCP, the skill and rules into OpenClaw" installed "$verdicts"
  assert_leg_verdict "openclaw[consent-named] the installer named OpenClaw's consent command and gave none itself" consent "$verdicts"
  assert_leg_verdict "openclaw[hook-text-reaches-the-model] the hook program's update notice reached the model" hook "$verdicts"
  assert_leg_verdict "openclaw[call-reaches-council] the model's list_projects call was answered by Council" call "$verdicts"
  assert_leg_verdict "openclaw[skill-reaches-the-model] Council's skill was listed to the model" skill "$verdicts"
  assert_leg_verdict "openclaw[rules-reach-the-model] Council's block in the workspace AGENTS.md reached the model" rules "$verdicts"
  assert_leg_verdict "openclaw[self-update-runs] the plugin's load checked the install against the origin" self_update "$verdicts"
  assert_leg_verdict "openclaw[call-names-the-tree] a tool call through Council's MCP bridge named the working tree OpenClaw runs in" tree "$verdicts"
  assert_leg_verdict "openclaw[call-is-attributed] a tool call through Council's MCP bridge carried OpenClaw's own session from the hook's marker" attributed "$verdicts"
  return 0
}

pi_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zu. Council in pi, on a fake model ---"
  if [ "${SMOKE_PI_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  pi leg (SMOKE_PI_LEG=0) — Council in pi is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-pi.XXXXXX")
  _plugin_leg_drive pi "$origin" "$work"
  _pi_leg_judge "$work"
  rm -rf "$work"
  return 0
}

omp_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zv. Council in oh-my-pi, on a fake model ---"
  if [ "${SMOKE_OMP_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  omp leg (SMOKE_OMP_LEG=0) — Council in oh-my-pi is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-omp.XXXXXX")
  _plugin_leg_drive oh-my-pi "$origin" "$work"
  _omp_leg_judge "$work"
  rm -rf "$work"
  return 0
}

opencode_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zw. Council in opencode, on a fake model ---"
  if [ "${SMOKE_OPENCODE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  opencode leg (SMOKE_OPENCODE_LEG=0) — Council in opencode is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-opencode.XXXXXX")
  _plugin_leg_drive opencode "$origin" "$work"
  _opencode_leg_judge "$work"
  rm -rf "$work"
  return 0
}

kilo_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzi. Council in Kilo Code, on a fake model ---"
  if [ "${SMOKE_KILO_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  kilo leg (SMOKE_KILO_LEG=0) — Council in Kilo Code is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-kilo.XXXXXX")
  _plugin_leg_drive kilo-code "$origin" "$work"
  _kilo_leg_judge "$work"
  rm -rf "$work"
  return 0
}

openclaw_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzj. Council in OpenClaw, on a fake model ---"
  if [ "${SMOKE_OPENCLAW_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  openclaw leg (SMOKE_OPENCLAW_LEG=0) — Council in OpenClaw is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-openclaw.XXXXXX")
  _plugin_leg_drive openclaw "$origin" "$work"
  _openclaw_leg_judge "$work"
  rm -rf "$work"
  return 0
}
