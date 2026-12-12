#!/usr/bin/env bash
# Gate leg 16w — AI Chat: a dead Claude sign-in fails the turn in seconds, once, and says why.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# 2026-09-18, production. The Claude sign-in of the service user that runs the chat bridge
# died (its refresh token expired). `claude` said so in half a second — a synthetic assistant
# message flagged `is_api_error_message`, then an `is_error` result — and then waited on stdin,
# as a stream-json session does. The bridge read that result as a content-less LEADING one
# (the `--resume` echo shape) and held it for the whole 300 s idle window; when the window
# closed it sent the real error AND a second, generic one — "Claude CLI exited with no output,
# check `claude --version`" — and saved only the generic one to history. Every person on the
# install waited five minutes per message to be pointed at the wrong thing. Every unit test was
# green: no test had ever fed the bridge what `claude` actually prints when it cannot sign in.
#
# So this leg runs ONE chat turn with the real `claude`, through the bridge's own turn handling
# (`chat-signin-driver.py`), against a throwaway CLAUDE_CONFIG_DIR holding the exact credentials
# shape that production's file had — the shape claude itself leaves after the server refuses a
# refresh: both tokens emptied, expiresAt 0. Four promises, each its own marker:
#
#   chat-signin[fast]   the turn ends well inside the budget (it took 300 s)
#   chat-signin[once]   exactly one error reaches the person — no generic no_output on top
#   chat-signin[named]  that error names the cause and who does what (Root cause / Next step)
#   chat-signin[saved]  history's terminal row is that same error, so a reload shows it
#
# ## The control
#
# The same driver, the same road, on the machine's own sign-in with a one-word question. It
# decides nothing about the four markers — their criteria are specific enough that no broken
# instrument can pass them — but when they fail it tells "the chat's failure path is broken"
# from "the chat does not run here at all".
#
# ## What it cannot see
#
# A machine with no `claude`: declared, the leg returns, the failure path is UNVERIFIED for
# that run. The OTHER dead shape — a refresh token present but refused — is not driven here: it
# would send a made-up token to Anthropic's OAuth endpoint on every gate run. That the CLI turns
# it into the shape above within the same turn was measured by hand (2026-09-18, claude 2.1.276).
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo
# pipefail`, so a non-zero status here would end the whole gate at this line.
#
# ## Seen red (2026-09-18, claude 2.1.276, local stand)
#
# Against the bridge as it stood before the fix — `git archive HEAD` copies of `claude_bridge`
# first on PYTHONPATH, the tree untouched — in one run:
#
#     PASS  control: the chat road answered on the machine's own sign-in (3.87s)
#     FAIL  chat-signin[fast]  the turn was still running at the 60.0s budget
#     FAIL  chat-signin[once]  0 error frame(s)
#     FAIL  chat-signin[named] (no single error to read)
#     FAIL  chat-signin[saved] history's error rows: ['Response interrupted before completion']
#
# With the fix, same stand: all four PASS, the turn in 0.95 s. Each marker is also reddened on
# its own, offline, by test_the_chat_signin_leg_names_each_broken_promise.py.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

#: Seconds the turn may take before chat-signin[fast] is red. A dead sign-in answers in about a
#: second; the budget is for a loaded machine, and far below the 300 s the defect cost.
CHAT_SIGNIN_BUDGET_S="${SMOKE_CHAT_SIGNIN_BUDGET:-60}"

# The evidence, judged. Prints four lines `<promise> ok|bad <detail…>` in a fixed order —
# fast, once, named, saved — and never fails: an unreadable file is four `bad` lines.
#
# Usage: _chat_signin_judge <evidence.json>
_chat_signin_judge() {
  python3 - "$1" <<'PY' 2>/dev/null || printf 'fast bad unjudgeable\nonce bad unjudgeable\nnamed bad unjudgeable\nsaved bad unjudgeable\n'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        ev = json.load(handle)
except Exception as exc:  # noqa: BLE001 — every failure is four `bad` lines
    for promise in ("fast", "once", "named", "saved"):
        print(f"{promise} bad no-evidence ({type(exc).__name__})")
    raise SystemExit(0)

frames = ev.get("frames") or []
rows = ev.get("rows") or []
errors = [f for f in frames if f.get("type") == "error"]
codes = [str(f.get("code") or "") for f in errors]

if ev.get("timed_out"):
    print(f"fast bad the turn was still running at the {ev.get('budget_s')}s budget")
else:
    print(f"fast ok {ev.get('elapsed_s')}s")

if len(errors) == 1 and not {"no_output", "stdout_timeout"} & set(codes):
    print(f"once ok {codes[0]}")
else:
    print(f"once bad {len(errors)} error frame(s): {','.join(codes) or '-'}")

# The LAST error is the one the person is left looking at: the chat UI keeps only the latest
# (use-claude-ws.ts `setError`). In production it was the generic one, sent after the real one.
message = str(errors[-1].get("message") or "") if errors else ""
if "Root cause:" in message and "Next step:" in message and "claude auth login" in message:
    print("named ok")
else:
    shown = message.replace("\n", " ")[:160] or "(no error reached the person)"
    print(f"named bad {shown}")

terminal = [r for r in rows if r.get("kind") == "error"]
if message and [r.get("content") for r in terminal] == [message]:
    print("saved ok")
else:
    kept = [str(r.get("content") or "").replace("\n", " ")[:80] for r in terminal]
    print(f"saved bad history's error rows: {kept}")
PY
}

# Whether the control turn ran: a turn_complete and no error. Prints `ok` or `bad <detail>`.
#
# Usage: _chat_signin_control_verdict <evidence.json>
_chat_signin_control_verdict() {
  python3 - "$1" <<'PY' 2>/dev/null || echo "bad unjudgeable"
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        ev = json.load(handle)
except Exception:  # noqa: BLE001
    print("bad no-evidence")
    raise SystemExit(0)
frames = ev.get("frames") or []
errors = [str(f.get("message") or "")[:160].replace("\n", " ") for f in frames if f.get("type") == "error"]
done = any(f.get("type") == "turn_complete" for f in frames)
if done and not errors:
    print(f"ok {ev.get('elapsed_s')}s")
else:
    print(f"bad turn_complete={done} errors={errors} timed_out={ev.get('timed_out')}")
PY
}

# Print the four markers for one evidence file and move the gate's counters.
#
# Usage: _chat_signin_report <evidence.json> <control-verdict>
_chat_signin_report() {
  local evidence="$1" control="${2:-}" line promise state detail
  while IFS= read -r line; do
    promise="${line%% *}"
    line="${line#* }"
    state="${line%% *}"
    detail="${line#"$state"}"
    detail="${detail# }"
    if [ "$state" = "ok" ]; then
      case "$promise" in
        fast)  c green "  PASS  chat-signin[fast] a dead sign-in ended the chat turn in ${detail}" ;;
        once)  c green "  PASS  chat-signin[once] exactly one error reached the person (${detail})" ;;
        named) c green "  PASS  chat-signin[named] the error names the cause and who fixes it" ;;
        saved) c green "  PASS  chat-signin[saved] history closes the turn on that same error" ;;
      esac
      PASS=$((PASS + 1))
      continue
    fi
    case "$promise" in
      fast)  c red "  FAIL  chat-signin[fast] a dead sign-in did not end the chat turn in time: ${detail}" ;;
      once)  c red "  FAIL  chat-signin[once] the person got other than one error: ${detail}" ;;
      named) c red "  FAIL  chat-signin[named] the error does not say why or who fixes it: ${detail}" ;;
      saved) c red "  FAIL  chat-signin[saved] history does not close on the error shown: ${detail}" ;;
    esac
    [ -n "$control" ] && c red "        control (the machine's own sign-in, same road): $control"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - chat-signin[${promise}]: ${detail}"
  done < <(_chat_signin_judge "$evidence")
  return 0
}

chat_signin_leg() {
  local repo_root tmp="" control_verdict
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

  if ! command -v claude >/dev/null 2>&1; then
    warn "no \`claude\` binary — AI Chat sign-in leg skipped" \
      "how the chat fails on a dead Claude sign-in is UNVERIFIED in this run"
    return 0
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/ai-council-smoke-chat-signin.XXXXXX")" || tmp=""
  if [ -z "$tmp" ]; then
    warn "could not stage a working directory — AI Chat sign-in leg skipped" \
      "how the chat fails on a dead Claude sign-in is UNVERIFIED in this run"
    return 0
  fi
  mkdir -p "$tmp/dead" "$tmp/mcp-dead" "$tmp/mcp-control"
  # The shape claude 2.1.276 leaves after the OAuth server refuses its refresh — and what the
  # production file held on 2026-09-18.
  printf '%s' '{"claudeAiOauth":{"accessToken":"","refreshToken":"","expiresAt":0,"scopes":["user:inference"],"subscriptionType":"team"}}' \
    >"$tmp/dead/.credentials.json"
  chmod 600 "$tmp/dead/.credentials.json" 2>/dev/null || true

  # $1 = cell dir for the bridge's own state, $2 = evidence file; the caller's env decides
  # which sign-in `claude` sees. Stdin closed: the driver must never read the gate's input.
  _chat_signin_drive() {
    (cd "$repo_root" && \
      env -u CLAUDECODE -u CLAUDE_CODE_SESSION_ID -u CLAUDE_PID -u ANTHROPIC_API_KEY \
          AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT="$1" \
          AI_COUNCIL_BRIDGE_WAL_PATH=":memory:" \
          AI_COUNCIL_BRIDGE_JWT_SECRET="smoke-chat-signin-$$-not-a-deployment-secret-xxxx" \
          "${@:3}" \
        timeout $((CHAT_SIGNIN_BUDGET_S + 60)) \
        uv run python scripts/internal/chat-signin-driver.py "$2" "$CHAT_SIGNIN_BUDGET_S" \
          "Reply with the single word ok." \
        </dev/null >"$2.log" 2>&1) || true
    return 0
  }

  _chat_signin_drive "$tmp/mcp-control" "$tmp/control.json" env -u CLAUDE_CONFIG_DIR
  # The dead cell must not reach a gateway. A machine whose shell exports ANTHROPIC_BASE_URL and
  # ANTHROPIC_AUTH_TOKEN (the owner's does) sends `claude` down that road and ignores the file
  # below — measured 2026-12-12: the turn answered `ok` in 1.72 s and three markers reddened over
  # a product that was fine. Cleared here only: the control's whole purpose is the machine's road.
  _chat_signin_drive "$tmp/mcp-dead" "$tmp/dead.json" env \
    -u ANTHROPIC_BASE_URL \
    -u ANTHROPIC_AUTH_TOKEN \
    CLAUDE_CONFIG_DIR="$tmp/dead" \
    AI_COUNCIL_BRIDGE_CLAUDE_CREDENTIALS_PATH="$tmp/dead/.credentials.json"

  control_verdict="$(_chat_signin_control_verdict "$tmp/control.json")"
  case "$control_verdict" in
    ok*)
      c green "  PASS  control: the chat road answered on the machine's own sign-in (${control_verdict#ok })"
      PASS=$((PASS + 1))
      ;;
    *)
      warn "control: the chat road did not complete a turn on the machine's own sign-in" \
        "${control_verdict#bad } — a red marker below then may be the stand, not the failure path; driver said: $(tail -n 2 "$tmp/control.json.log" 2>/dev/null | tr '\n' ' ' | cut -c1-300)"
      ;;
  esac

  _chat_signin_report "$tmp/dead.json" "$control_verdict"

  rm -rf "$tmp" 2>/dev/null
  return 0
}
