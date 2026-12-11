#!/usr/bin/env bash
# Gate leg 16zm — AI Chat: a message sent while the answer runs is read in that turn, and stops nothing.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# Until 2026-11-10 the AI Chat composer was locked while an answer ran, and a message that did
# reach the bridge mid-turn STOPPED the running turn ("a newer message replaced this turn").
# The owner asked for the workspace's behaviour: a message sent mid-turn goes into the running
# turn — the model reads it at its next step (claude-bridge `chat_inbox`, `live_turn_input`) —
# or runs right after it, and nothing is lost. This leg drives that road with the real `claude`
# through the bridge's own socket handler (`chat-midturn-driver.py`): the first message asks for
# a tool call and the word ALPHA, the second — sent the moment the first tool starts — asks for
# BRAVO. Four promises, each its own marker:
#
#   chat-midturn[kept]      the running turn was not stopped: no error anywhere, ALPHA answered
#   chat-midturn[taken]     the bridge acknowledged the second message as taken into the turn
#   chat-midturn[read]      history holds the second message as read, after the first
#   chat-midturn[answered]  the answer after it says BRAVO, and the conversation ends on turn_complete
#
# ## What it cannot see
#
# A machine with no `claude`: declared, the leg returns. A model that answers the first message
# without calling a tool: the second message then meets no running turn, so the mid-turn road is
# not exercised — declared as a warning, the four markers are not judged. Whether the CLI read
# the second message inside the turn or right after its answer is the CLI's choice; both keep
# all four promises, and the leg does not tell them apart.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo
# pipefail`, so a non-zero status here would end the whole gate at this line.
#
# ## Seen red (2026-11-10, claude 2.1.322, local host)
#
# Against the bridge as it stood before the change — a `git archive HEAD` copy of `claude_bridge`
# first on PYTHONPATH, the tree untouched — the second message replaced the turn:
#
#     FAIL  chat-midturn[kept] the running turn did not survive the second message: error_during_execution
#     FAIL  chat-midturn[taken] … acknowledged as {'type': 'prompt_request_id', 'prompt_request_id': …}
#     PASS  chat-midturn[read] history holds it as read, after the first
#     PASS  chat-midturn[answered] it was answered and the conversation closed (7.08s)
#
# With the change, same host: all four PASS in 5.6 s — the CLI took the second message at the
# tool boundary and answered "ALPHA BRAVO" in one turn with one terminal row. Each marker is also
# reddened on its own, offline, by
# tests/unit/test_release_gate/test_the_chat_midturn_leg_names_each_broken_promise.py.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

#: Seconds both answers may take together before the leg calls the turn unfinished.
CHAT_MIDTURN_BUDGET_S="${SMOKE_CHAT_MIDTURN_BUDGET:-180}"

# The evidence, judged. Prints `skip <why>` when the second message did not meet a running turn,
# else four lines `<promise> ok|bad <detail…>` in a fixed order — kept, taken, read, answered.
# Never fails: an unreadable file is four `bad` lines.
#
# Usage: _chat_midturn_judge <evidence.json>
_chat_midturn_judge() {
  python3 - "$1" <<'PY' 2>/dev/null || printf 'kept bad unjudgeable\ntaken bad unjudgeable\nread bad unjudgeable\nanswered bad unjudgeable\n'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        ev = json.load(handle)
except Exception as exc:  # noqa: BLE001 — every failure is four `bad` lines
    for promise in ("kept", "taken", "read", "answered"):
        print(f"{promise} bad no-evidence ({type(exc).__name__})")
    raise SystemExit(0)

if not ev.get("second_sent_mid_turn"):
    print("skip the model answered the first message without a tool, so no turn was running")
    raise SystemExit(0)

frames = ev.get("frames") or []
rows = ev.get("rows") or []
acks = [f for f in frames if f.get("type") == "prompt_request_id"]
second = acks[1] if len(acks) >= 2 else {}
prid = second.get("prompt_request_id") or ""
errors = [str(r.get("content") or "")[:120] for r in rows if r.get("kind") == "error"]
errors += [str(f.get("message") or "")[:120] for f in frames if f.get("type") == "error"]
text = " ".join(str(r.get("content") or "") for r in rows if r.get("kind") == "assistant_text")

if errors:
    print(f"kept bad {errors[0]}")
elif "ALPHA" not in text.upper():
    print("kept bad the first message was never answered (no ALPHA)")
else:
    print("kept ok")

if second.get("queued") is True:
    print("taken ok")
else:
    print(f"taken bad the second message was acknowledged as {second or 'nothing'}")

users = [r for r in rows if r.get("kind") == "user_message"]
read = [i for i, r in enumerate(users) if r.get("prompt_request_id") == prid]
if prid and read and read[0] > 0:
    print("read ok")
else:
    print(f"read bad user rows {[r.get('prompt_request_id') for r in users]} for {prid or 'no second id'}")

at = next((i for i, r in enumerate(rows) if r.get("kind") == "user_message" and r.get("prompt_request_id") == prid), None)
after = " ".join(str(r.get("content") or "") for r in rows[at:] if r.get("kind") == "assistant_text") if at is not None else ""
last = rows[-1].get("kind") if rows else "nothing"
if ev.get("timed_out"):
    print(f"answered bad no answer within {ev.get('budget_s')}s")
elif "BRAVO" in after.upper() and last == "turn_complete":
    print(f"answered ok {ev.get('elapsed_s')}s")
else:
    print(f"answered bad BRAVO after it: {'BRAVO' in after.upper()}; last row: {last}")
PY
}

# Print the four markers for one evidence file and move the gate's counters.
#
# Usage: _chat_midturn_report <evidence.json>
_chat_midturn_report() {
  local line promise state detail
  while IFS= read -r line; do
    promise="${line%% *}"
    line="${line#* }"
    if [ "$promise" = "skip" ]; then
      warn "AI Chat mid-turn leg not judged" "$line — a message sent mid-turn is UNVERIFIED in this run"
      return 0
    fi
    state="${line%% *}"
    detail="${line#"$state"}"
    detail="${detail# }"
    if [ "$state" = "ok" ]; then
      case "$promise" in
        kept)     c green "  PASS  chat-midturn[kept] the message sent mid-answer stopped nothing" ;;
        taken)    c green "  PASS  chat-midturn[taken] the bridge took it into the running turn" ;;
        read)     c green "  PASS  chat-midturn[read] history holds it as read, after the first" ;;
        answered) c green "  PASS  chat-midturn[answered] it was answered and the conversation closed (${detail})" ;;
      esac
      PASS=$((PASS + 1))
      continue
    fi
    case "$promise" in
      kept)     c red "  FAIL  chat-midturn[kept] the running turn did not survive the second message: ${detail}" ;;
      taken)    c red "  FAIL  chat-midturn[taken] the second message was not taken into the turn: ${detail}" ;;
      read)     c red "  FAIL  chat-midturn[read] history does not hold the second message as read: ${detail}" ;;
      answered) c red "  FAIL  chat-midturn[answered] the second message was not answered to the end: ${detail}" ;;
    esac
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - chat-midturn[${promise}]: ${detail}"
  done < <(_chat_midturn_judge "$1")
  return 0
}

chat_midturn_leg() {
  local repo_root tmp=""
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

  if ! command -v claude >/dev/null 2>&1; then
    warn "no \`claude\` binary — AI Chat mid-turn leg skipped" \
      "a message sent while the answer runs is UNVERIFIED in this run"
    return 0
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/ai-council-smoke-chat-midturn.XXXXXX")" || tmp=""
  if [ -z "$tmp" ]; then
    warn "could not stage a working directory — AI Chat mid-turn leg skipped" \
      "a message sent while the answer runs is UNVERIFIED in this run"
    return 0
  fi
  # Stdin closed: the driver must never read the gate's input.
  (cd "$repo_root" && \
    env -u CLAUDECODE -u CLAUDE_CODE_SESSION_ID -u CLAUDE_PID -u ANTHROPIC_API_KEY \
        AI_COUNCIL_BRIDGE_MCP_CONFIG_ROOT="$tmp/mcp" \
        AI_COUNCIL_BRIDGE_SCRATCH_ROOT="$tmp/scratch" \
        AI_COUNCIL_BRIDGE_COUNCIL_MCP=false \
        AI_COUNCIL_BRIDGE_WAL_PATH=":memory:" \
        AI_COUNCIL_BRIDGE_JWT_SECRET="smoke-chat-midturn-$$-not-a-deployment-secret-xxxx" \
      timeout $((CHAT_MIDTURN_BUDGET_S + 60)) \
      uv run python scripts/internal/chat-midturn-driver.py "$tmp/evidence.json" "$CHAT_MIDTURN_BUDGET_S" \
      </dev/null >"$tmp/driver.log" 2>&1) || true

  if [ ! -s "$tmp/evidence.json" ]; then
    c red "  FAIL  chat-midturn: the driver wrote no evidence: $(tail -n 3 "$tmp/driver.log" 2>/dev/null | tr '\n' ' ' | cut -c1-300)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - chat-midturn: no evidence"
  else
    _chat_midturn_report "$tmp/evidence.json"
  fi
  rm -rf "$tmp" 2>/dev/null
  return 0
}
