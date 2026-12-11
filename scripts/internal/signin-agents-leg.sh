# shellcheck shell=bash
# Smoke leg 16zzo — Council's MCP bridge in Cursor, Amp and Devin, agents that take no turn without an
# account (HK-7.43, batch 3d).
#
# One throwaway HOME, Council installed by the origin's own `install-hooks.sh` with a key the leg mints and
# revokes; then each agent's own command that starts its MCP servers without signing in — `cursor-agent mcp
# list-tools ai-council`, `amp mcp doctor`, `devin acp` with a new session — in a git folder of its own, a
# recording proxy between Council's bridge and the stand (scripts/internal/signin_agents_leg.py). Per agent
# (cursor, amp, devin) it judges:
#
#   <agent>[installed]               the installer named the agent with its MCP level
#   <agent>[reaches-council]         the agent itself said Council's server answered it (Cursor and Amp name
#                                    Council's tools)
#   <agent>[bridge-names-the-tree]   the request the agent sends once connected (tools/list; Devin's
#                                    prompts/list) went through Council's bridge and named the working tree the
#                                    agent runs in (each of the three starts it in its own folder, HK-7.43)
#   devin[call-is-attributed]        Devin's prompts/list carried the session its new ACP session got, from the
#                                    marker its SessionStart hook session-marker wrote (Devin runs those hooks
#                                    with no account)
#   amp[session-under-amp]           Council's plugin, handed session.start in Amp's own plugin runtime
#                                    (`amp plugins exec`), put the thread's marker under the main amp process —
#                                    the one that starts the bridge — and not under the runtime, its child
#
# What it does not do: take a turn — none of the three does one without an account (HK-D14, HK-D22,
# HK-D24), so no Council tool is called, and of Council's hooks only Devin's session start and Amp's
# session.start run here (Cursor runs none before a sign-in); or sign in. An agent
# whose program is not on the machine (SMOKE_CURSOR_BIN, SMOKE_AMP_BIN, SMOKE_DEVIN_BIN, else cursor-agent,
# amp, devin on PATH) is told so in a WARN that names what was not verified.
#
# Red on purpose, live: SMOKE_SIGNIN_AGENTS_BREAK=no-install (every marker), =http-mcp (each
# bridge-names-the-tree and devin[call-is-attributed]: Council's entries back in the remote form an earlier
# install wrote), =no-marker (devin[call-is-attributed] and amp[session-under-amp]: session-marker out of
# their registrations). Off:
# SMOKE_SIGNIN_AGENTS_LEG=0. Origin: SMOKE_UI_URL.
# Needs assert_leg_verdict (scripts/internal/agent-leg-lib.sh).

# _signin_agents_leg_drive ORIGIN WORK — run the agents and leave the evidence in WORK; a stand-in replaces it
# in tests/unit/test_release_gate/test_the_signin_agents_leg_sees_its_own_defect.py.
_signin_agents_leg_drive() {
  AIC_SESSION_TOKEN="$TOKEN" python3 "$SCRIPT_DIR/signin_agents_leg.py" drive "$1" "$2" >"$2/drive.log" 2>&1 \
    || printf '{"error": "the drive failed: %s"}\n' "$(tail -n 1 "$2/drive.log" | tr -d '"\\')" >"$2/evidence.json"
  return 0
}

_signin_agents_leg_judge() {
  local work="$1" verdicts agent skipped
  skipped=$(python3 -c 'import json,sys; s=json.load(open(sys.argv[1])).get("skipped", ""); print(s if isinstance(s, str) else "; ".join(s))' \
    "$work/evidence.json" 2>/dev/null || echo "")
  verdicts=$(python3 "$SCRIPT_DIR/signin_agents_leg.py" judge "$work" 2>&1) || verdicts='{}'
  if [ -n "$skipped" ]; then
    warn "signin-agents leg: $skipped" "Council's MCP bridge in that agent is NOT verified on this run"
  fi
  for agent in cursor amp devin; do
    case "$verdicts" in
      *"\"${agent}_installed\""*) ;;
      *) continue ;;
    esac
    assert_leg_verdict "${agent}[installed] the origin's installer put Council's MCP bridge into ${agent}" "${agent}_installed" "$verdicts"
    assert_leg_verdict "${agent}[reaches-council] Council's server answered ${agent}" "${agent}_reaches" "$verdicts"
    assert_leg_verdict "${agent}[bridge-names-the-tree] the bridge ${agent} started named the working tree it runs in" "${agent}_tree" "$verdicts"
    case "$agent" in
      devin) assert_leg_verdict "devin[call-is-attributed] the bridge Devin started named the session of Devin's new session, from the session-marker hook" "devin_attributed" "$verdicts" ;;
      amp) assert_leg_verdict "amp[session-under-amp] Amp's session is published under the main amp process that starts the bridge, not under its plugin runtime" "amp_attributed" "$verdicts" ;;
    esac
  done
  return 0
}

signin_agents_leg() {
  local origin="${1:-http://localhost}" work
  echo ""
  echo "--- 16zzo. Council's MCP bridge in Cursor, Amp and Devin, with no account ---"
  if [ "${SMOKE_SIGNIN_AGENTS_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  signin-agents leg (SMOKE_SIGNIN_AGENTS_LEG=0) — Council's MCP bridge in Cursor, Amp, Devin is NOT verified on this run"
    return 0
  fi
  work=$(mktemp -d "${TMPDIR:-/tmp}/smoke-signin-agents.XXXXXX")
  _signin_agents_leg_drive "$origin" "$work"
  _signin_agents_leg_judge "$work"
  rm -rf "$work"
  return 0
}
