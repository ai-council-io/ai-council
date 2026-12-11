#!/usr/bin/env bash
# Gate leg — AI Chat: the turn runs the model the PROJECT chose, and a stale choice is refused.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# Since ADR-207 the chat's model is a PROJECT setting (Settings → AI chat), read from the
# project's settings blob before every turn, from a list that this host's `claude`
# configuration names. Before it, one installation-wide variable
# (`AI_COUNCIL_BRIDGE_CLAUDE_MODEL`, default `sonnet`) was baked into every spawn, so a
# project choice could not exist at all.
#
# Two promises, each its own marker:
#
#   chat-model[runs-the-projects-model]  a stored choice that is NOT the default is the model
#                                       the real `claude` was spawned with (`init.model` is
#                                       the CLI's echo of `--model`)
#   chat-model[stale-choice-is-refused] a stored value this installation does not offer stops
#                                       the turn BEFORE `claude` runs, with the code the UI
#                                       branches on and a sentence naming the setting
#
# ## Why it discriminates
#
# The driver picks the SECOND offered model, so a turn that ignored the project's choice and
# used the offer's default is visibly different. On the code before ADR-207 the same run
# prints `sonnet` for the first marker and runs the second turn instead of refusing.
#
# ## What it cannot see
#
# A machine with no `claude`, or one whose configuration names no model (the built-in Claude
# list may not be served by this installation's endpoint): declared, the leg returns and both
# promises are UNVERIFIED for that run. The settings HTTP door (`GET /api/v1/chat/settings/`)
# is covered by its own tests, not here — this driver calls the turn in-process, as the
# sign-in leg does, so no nginx is in the path.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo
# pipefail`, so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

#: Seconds one turn may take. A short answer takes seconds; this is for a loaded machine.
CHAT_MODEL_BUDGET_S="${SMOKE_CHAT_MODEL_BUDGET:-180}"

# The evidence, judged. Prints ONE line:
#   skip <reason>                 the run could not be made here (declared by the driver)
#   runs ok <model>               the turn ran the stored choice
#   runs bad <observed> <chosen>  it ran something else (or never started)
#   stale ok                      the stale choice was refused before the CLI ran
#   stale bad <detail>            it ran anyway, or refused with another code
#
# Usage: _chat_model_judge <evidence.json>
_chat_model_judge() {
  python3 - "$1" <<'PY' 2>/dev/null || echo "bad unjudgeable"
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        ev = json.load(handle)
except Exception as exc:  # noqa: BLE001 — no evidence is a `bad` line
    print(f"bad no-evidence ({type(exc).__name__})")
    raise SystemExit(0)

if ev.get("skip"):
    print(f"skip {str(ev['skip'])[:200]}")
    raise SystemExit(0)

frames = ev.get("frames") or []
started = [f for f in frames if f.get("type") == "session_started"]
errors = [f for f in frames if f.get("type") == "error"]
chosen = str(ev.get("chosen") or "")
mode = str(ev.get("mode") or "")

if mode == "stale":
    refused = [f for f in errors if str(f.get("code") or "") == "chat_model_unusable"]
    if refused and not started:
        print("stale ok")
    elif started:
        print(
            f"stale bad the turn ran (stored {chosen!r}, "
            f"session_started model={started[0].get('model')!r})"
        )
    else:
        codes = ",".join(str(f.get("code") or "") for f in errors) or "-"
        print(f"stale bad no chat_model_unusable error (errors: {codes})")
    raise SystemExit(0)

observed = str(started[0].get("model") or "") if started else ""
if observed and observed == chosen:
    print(f"runs ok {observed}")
else:
    print(f"runs bad {observed or '(no turn started)'} {chosen}")
PY
}

# One run of the driver, with the same stand-ins the sign-in leg uses: no ambient
# Claude Code session, a throwaway MCP config root, an in-memory outbox and a secret
# that exists only for this run (no persistence call leaves the process).
#
# Top-level on purpose: this is the one call that leaves the machine for a real CLI,
# and a gate replaces it with recorded evidence to prove the two markers can go red
# (tests/unit/test_release_gate/test_the_chat_model_leg_sees_its_own_defect.py).
#
# Usage: _chat_model_drive <evidence.json> <mode> <work-dir>
_chat_model_drive() {
  ( env -u CLAUDECODE -u CLAUDE_CODE_SESSION_ID -u CLAUDE_PID -u ANTHROPIC_API_KEY \
      AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT="$3/mcp" \
      AI_COUNCIL_BRIDGE_WAL_PATH=":memory:" \
      AI_COUNCIL_BRIDGE_JWT_SECRET="smoke-chat-model-$$-not-a-deployment-secret-xxxx" \
      timeout $((CHAT_MODEL_BUDGET_S + 60)) \
      uv run python scripts/internal/chat-model-driver.py \
        "$1" "$CHAT_MODEL_BUDGET_S" "Reply with the single word ok." "$2" \
      </dev/null >"$1.log" 2>&1 ) || true
  return 0
}

chat_model_leg() {
  local tmp verdict_auto verdict_stale
  if ! command -v claude >/dev/null 2>&1; then
    warn "AI Chat model leg skipped: no 'claude' binary on this machine" \
      "the chat's model choice is UNVERIFIED for this run"
    return 0
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/smoke-chat-model.XXXXXX")" || return 0

  _chat_model_drive "$tmp/auto.json" auto "$tmp"
  _chat_model_drive "$tmp/stale.json" stale "$tmp"

  verdict_auto="$(_chat_model_judge "$tmp/auto.json")"
  verdict_stale="$(_chat_model_judge "$tmp/stale.json")"

  case "$verdict_auto" in
    "runs ok"*)
      c green "  PASS  chat-model[runs-the-projects-model] — the turn ran ${verdict_auto#runs ok }"
      PASS=$((PASS + 1))
      ;;
    skip*)
      warn "chat-model[runs-the-projects-model] not driven on this stand" \
        "${verdict_auto#skip } — UNVERIFIED for this run"
      ;;
    *)
      c red "  FAIL  chat-model[runs-the-projects-model] — ${verdict_auto#runs bad } (observed, chosen)"
      c red "        driver said: $(tail -n 3 "$tmp/auto.json.log" 2>/dev/null | tr '\n' ' ' | cut -c1-300)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - AI Chat model: the turn did not run the project's choice (${verdict_auto#runs bad })"
      ;;
  esac

  case "$verdict_stale" in
    "stale ok")
      c green "  PASS  chat-model[stale-choice-is-refused] — a stored model this installation does not offer stops the turn"
      PASS=$((PASS + 1))
      ;;
    skip*)
      warn "chat-model[stale-choice-is-refused] not driven on this stand" \
        "${verdict_stale#skip } — UNVERIFIED for this run"
      ;;
    *)
      c red "  FAIL  chat-model[stale-choice-is-refused] — ${verdict_stale#stale bad }"
      c red "        driver said: $(tail -n 3 "$tmp/stale.json.log" 2>/dev/null | tr '\n' ' ' | cut -c1-300)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - AI Chat model: a stale choice did not refuse the turn (${verdict_stale#stale bad })"
      ;;
  esac

  rm -rf "$tmp" 2>/dev/null
  return 0
}
