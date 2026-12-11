#!/usr/bin/env bash
# Gate leg 16l — a real Claude Code client names its own session on the wire (AF-347).
#
# It printed `16k` until 2026-09-09, the number `knowledge-read-leg.sh` also prints. Two
# sections under one number send a reader of a red gate to the wrong leg; the second
# instance of that in eight days, so it is now a test rather than a fixed typo:
# tests/unit/test_release_gate/test_every_smoke_section_has_a_number_of_its_own.py.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# For weeks every interactive tool call was recorded UNATTRIBUTED while the code read as
# correct: the registration carried `X-AI-Council-Session-ID: ${CLAUDE_CODE_SESSION_ID:-}`,
# and an interactive client expands that to nothing, because header templates are resolved
# before the client mints its session id. Nothing in the repository could observe it — the
# hooks know the session and so cannot see the fault, and every unit test that touched the
# resolver handed it a dict of headers the test itself had written.
#
# The fix moved identity onto a road only a REAL client exercises: `install-hooks.sh`
# registers a stdio bridge, the client SPAWNS it, a SessionStart hook publishes the live
# session id per client pid, and the bridge stamps it on every request. Every hop in that
# sentence is a process, so the only honest check drives the actual `claude` binary and reads
# what arrived at the other end.
#
# ## The three cases, and why each is here
#
#   A  a fresh run       the header carries the id, and it EQUALS the transcript's name —
#                        the conversation's own id, the one the hooks report
#   B  positive control  the same client on the old HTTP registration sends no id at all.
#                        Without this, a green A is indistinguishable from a proxy that
#                        cannot see headers, or a prompt the model ignored
#   C  --continue        the header still carries the CONVERSATION's id. Measured
#                        2026-09-08: under `--continue` the stdio child's own
#                        CLAUDE_CODE_SESSION_ID holds a per-RUN id that has no transcript
#                        and is reported by nothing — so this cell is what fails if anybody
#                        ever "simplifies" the bridge into reading its environment
#
# `/clear` — the other transition that breaks an environment-reading bridge — cannot be
# driven through `claude -p`. It is covered by tests/unit/test_hooks/test_mcp_bridge.py
# (a rewritten marker is picked up live) and by the measurement recorded in the ADR.
#
# ## What this DOES depend on — corrected 2026-09-09
#
# It depends on the model calling a tool, and the paragraph that stood here said the
# opposite: *"Every request the client makes through the bridge carries the header — the
# startup handshake included — so the assertions below hold even on a run where the model
# answers from context and calls nothing."*
#
# That is false, and it is why cell C went red on a healthy stand. A client CONNECTS before
# its SessionStart hook has written the marker the bridge reads, so its opening requests
# carry no id by construction. On a run where the model called nothing, the only evidence
# was those requests, and the cell read "no id anywhere" as the environment-reading defect —
# which is the one thing that evidence RULES OUT, because an environment-reading bridge
# sends the per-run id: non-EMPTY and wrong.
#
# The prompt still asks for a tool call. Whether the model made one is read off the CLIENT's
# own transcript (`_attr_client_record`), never off the recorder: the client writes its
# transcript whether or not the bridge names anything, so that evidence is independent of the
# mechanism under test. A cell then concludes one of four things (`_attr_cell_outcome`):
#
#   some request carried the conversation's id               PASS
#   the client called the tool and no request carried it     FAIL — the bridge had its chance
#   the client was never offered the tool                    FAIL — the road itself is broken
#   the tool was offered and the model never called it      cell A runs once more, then a
#                                                            DECLARED skip; cell C skips
#
# Corrected 2026-09-15. Cell A had no such branch, and the cell C downgrade was licensed by
# cell A's verdict instead of by C's own run. That release stopped on cell A: the transcript
# held the prompt (22:12:55), the offer of the tool, and no assistant turn at all before
# `timeout 180` ended the client — the SessionStart marker was right, mcp-server answered the
# handshake within the second, and cell C named its conversation three minutes later. Note:
# `knowledge/note/a7540e00a1004c7b89ca05f9fd53b0e5` (the cell C half).
#
# The distinction matters because a declared skip whose CONDITION correlates with the
# mechanism under test blinds the instrument exactly where the defect would live
# (`knowledge/note/86c979755e144bc3b660f7a0a36eea0b`). Here it does not: the skip needs the
# client's own record that the bridge DELIVERED the tool, and "the model did not call it" is
# decided by the model and the API behind it. A bridge that names nothing on a call it carried
# is the second row, not the fourth.
#
# ## What it cannot see
#
# A machine with no `claude`, no token, or no mcp-server answering: it declares each of those
# and returns 0, and attribution is then UNVERIFIED for that run rather than proven.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo
# pipefail`, so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# The one tool the prompts ask for: the grant that lets the client call it and the name its
# transcript records the call under. One place, because a call to a tool the client may not use
# proves nothing, and a transcript searched for another name finds nothing.
# shellcheck source=smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

_ATTR_TOOL='mcp__ai-council__list_projects'

_mcp_attr_recorder() {
  # A proxy that forwards to the real mcp-server and writes down what each request said
  # about its session — and, for tools/list, how many tools came back, which section 16q
  # (chat-mcp-leg.sh) judges by. A row is written once the upstream has answered OR failed,
  # so a request the upstream refuses is still logged.
  cat <<'PY'
import json, os, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM, LOG = sys.argv[1], sys.argv[2]


def _die_with_parent() -> None:
    """Exit when the shell that launched this proxy is gone.

    `_attr_cleanup` kills the recorder at every return path the leg takes, which covers
    every way the leg FINISHES and no way it is STOPPED. This file's own house style has
    no `trap` — the sibling legs and the smoke itself call their cleanup explicitly — so a
    SIGINT, a `timeout`, or the enclosing script dying leaves the proxy running, reparented
    to init, holding a port and forwarding to the real mcp-server with nobody watching.

    Measured 2026-09-09: six of them, from six development runs of this leg between 01:27
    and 01:59, all reparented to `systemd --user`, found by a session that was reading `ps`
    for something else. Nothing failed and nothing said so — which is why the guard belongs
    in the CHILD rather than in one more call site the next interrupted run will also miss.

    The same seam as `reaped()` in `packages/shared/.../subprocess_reap.py`, one language
    over: a `try/except TimeoutError` covers the deadline the code itself sets and not the
    `CancelledError` that arrives from outside, exactly as `_attr_cleanup` covers the exits
    the leg chooses and not the ones chosen for it. Cleanup written from the list of your
    own outcomes is blind to the outcome you do not decide — so it watches something it does
    not control (a parent's identity, a cancellation) rather than enumerating what it does.

    A watchdog thread rather than PR_SET_PDEATHSIG: no ctypes, no Linux-only syscall, and
    it survives the proxy being started from a subshell whose pid is not the one that dies.
    """
    parent = os.getppid()
    while True:
        time.sleep(2)
        if os.getppid() != parent:
            os._exit(0)


threading.Thread(target=_die_with_parent, daemon=True).start()

def _tool_count(body):
    """How many tools a tools/list answer carried, or None when it carried no list.

    The answer is JSON or an event stream whose `data:` lines hold the JSON-RPC message;
    both are read. Section 16q judges by this: a session that reached the server and got no
    tools back did not get what the chat needs.
    """
    text = body.decode("utf-8", "replace")
    candidates = [text] + [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")]
    for candidate in reversed(candidates):
        try:
            tools = (json.loads(candidate).get("result") or {}).get("tools")
        except Exception:
            continue
        if isinstance(tools, list):
            return len(tools)
    return None


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        try:
            method = (json.loads(raw) or {}).get("method", "?")
        except Exception:
            method = "?"
        row = {
            "method": method,
            "session": self.headers.get("X-AI-Council-Session-ID") or "",
            "source": self.headers.get("X-AI-Council-Session-Source") or "",
        }
        req = urllib.request.Request(UPSTREAM, data=raw, method="POST", headers={
            k: v for k, v in self.headers.items()
            if k.lower() not in ("host", "content-length", "connection")
        })
        try:
            with urllib.request.urlopen(req, timeout=120) as up:
                body, ctype = up.read(), up.headers.get("content-type", "application/json")
                status, extra = up.status, up.headers.get("mcp-session-id")
        except Exception as exc:
            body = json.dumps({"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32000, "message": str(exc)}}).encode()
            ctype, status, extra = "application/json", 200, None
        if method == "tools/list":
            row["tools"] = _tool_count(body)
        # Written after the answer so a tools/list row can say what came back; the except
        # branch above still reaches this line, so a refused request is recorded all the same.
        with open(LOG, "a") as f:
            f.write(json.dumps(row) + "\n")
        self.send_response(status)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        if extra:
            self.send_header("mcp-session-id", extra)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        return

port = int(os.environ["RECORDER_PORT"])
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
PY
}

# What a recorder log PROVES about attribution. Prints one line: `<verdict> <detail…>`.
#
# ## What it does not do
#
# It cannot say WHY nothing carried an id. `unnamed` covers two different worlds — a bridge
# that never finds a marker (a defect) and a run whose only requests happened before the
# marker existed (timing) — and nothing in one log separates them. A caller may downgrade
# `unnamed` to a declared skip ONLY with a control proving the bridge can find markers at
# all; cell A is that control. Without it, `unnamed` is a finding.
#
# It also says nothing about ORDER: the log is append-only and the verdict is "what did this
# run prove", so one good request outranks any number of empty ones. That is deliberate — a
# client connects before its SessionStart hook has run, so an empty first row is the normal
# shape of a HEALTHY run, not evidence.
#
# ## Why it exists as a function rather than three greps
#
# 2026-09-09: the leg reported `|none |none |none` under the text "this is what a bridge
# reading CLAUDE_CODE_SESSION_ID would produce". An env-reading bridge sends the per-run id —
# non-EMPTY and wrong — so those rows are the one shape that RULES OUT the blamed defect. The
# diagnosis was unreachable from the evidence, and the evidence itself was thinned on the way
# in: `_mcp_attr_recorder` writes `method` for every request and the reader dropped it.
#
# Usage: _attr_attribution_verdict "<seen.jsonl>" "<conversation-id>"
_attr_attribution_verdict() {
  python3 - "$1" "$2" <<'PY' 2>/dev/null || echo "no-requests (the verdict itself failed)"
import json
import sys

path, conversation = sys.argv[1], sys.argv[2]
try:
    with open(path) as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
except Exception:
    # A leg may never return non-zero: under `set -euo pipefail` that ends the GATE.
    # An unreadable log is "nothing was recorded", said out loud.
    rows = []

if not rows:
    print("no-requests")
    raise SystemExit(0)

methods = ",".join(str(r.get("method") or "?") for r in rows)
named = [r for r in rows if r.get("session") == conversation and r.get("source") == "hook"]
foreign = [r for r in rows if r.get("session") and r.get("session") != conversation]
unvouched = [r for r in rows if r.get("session") == conversation and r.get("source") != "hook"]

if named:
    # WHICH request carried it, then the whole sequence. The comments in this leg
    # assert that a client's opening requests cannot carry an id — the marker is not
    # written yet — and that claim was inferred, not measured. Printing the carrier
    # beside the sequence lets every GREEN run confirm or refute it, instead of the
    # reader taking it on trust.
    print(f"named {named[0].get('method') or '?'} {methods}")
elif foreign:
    # The env-reading signature, and the only verdict that justifies blaming it.
    print(f"misnamed {foreign[0]['session']} {methods}")
elif unvouched:
    print(f"unverified-source {unvouched[0].get('source') or 'empty'} {methods}")
else:
    print(f"unnamed {methods}")
PY
}

# `named <carrier> <all,requests>` -> the request that bore the id / the whole sequence.
_attr_carrier() { local rest="${1#named }"; echo "${rest%% *}"; }
_attr_requests() { echo "${1##* }"; }

# What the CLIENT's own transcript says about the run a prompt started. Prints
# `<called|silent> <offered|not-offered>`.
#
# ## What it does not do
#
# It reads the format claude-code wrote on 2026-09-15: MCP tools are deferred, and the client
# records their offer as a `deferred_tools_delta` attachment (`addedNames`, `readdedNames`,
# `removedNames`). A client that stops writing that attachment makes every run read
# `not-offered`, which the leg FAILS rather than skips — this errs toward alarm. Under
# `--continue` the offer is the one the conversation's earlier run recorded; a resumed client
# that loses the tool shows here only if it records a new delta, which has not been measured.
#
# ## Why it exists — 2026-09-15
#
# The recorder cannot tell a model that never answered from a bridge that never named the
# session: both leave only the requests a client makes when it connects, before its marker
# exists. The transcript can, and it is written whether or not the bridge names anything.
# Measured on the failing run c27d755d: the prompt at 22:12:55, an offer carrying the tool, and
# no assistant turn before `timeout 180` ended the client.
#
# The run is judged from the LAST user entry carrying this exact prompt: `--continue` appends to
# one transcript, and the earlier run's call must not vouch for the resumed one.
#
# Usage: _attr_client_record "<transcript.jsonl>" "<prompt>"
_attr_client_record() {
  python3 - "$1" "$2" "$_ATTR_TOOL" <<'PY' 2>/dev/null || echo "silent not-offered"
import json
import sys

path, prompt, tool = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    with open(path) as handle:
        lines = handle.read().splitlines()
except OSError:
    lines = []


def prompt_of(entry):
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", "")) for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
    return ""


def calls_the_tool(entry):
    content = (entry.get("message") or {}).get("content")
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") == tool
        for part in content
    )


offered = False
called = None  # None until the prompt is met, then whether the run it started called the tool
for line in lines:
    try:
        entry = json.loads(line)
    except ValueError:
        continue
    kind, attachment = entry.get("type"), entry.get("attachment")
    if kind == "attachment" and isinstance(attachment, dict) \
            and attachment.get("type") == "deferred_tools_delta":
        if tool in (attachment.get("addedNames") or []) + (attachment.get("readdedNames") or []):
            offered = True
        if tool in (attachment.get("removedNames") or []):
            offered = False
    elif kind == "user" and prompt_of(entry) == prompt:
        called = False
    elif kind == "assistant" and called is False and calls_the_tool(entry):
        called = True
print(f"{'called' if called else 'silent'} {'offered' if offered else 'not-offered'}")
PY
}

# What a cell may conclude from what the recorder proved (`_attr_attribution_verdict`) and what
# the client did (`_attr_client_record`). Prints one of:
#
#   pass                  some request carried the conversation's id from the marker
#   fail wrong-id         an id arrived that the marker does not vouch for, whatever the model did
#   fail called-unnamed   the client called the tool and no request carried the id
#   fail not-offered      the client was never offered the tool: the road itself is broken
#   retry                 the tool was offered and the model never called it — first attempt
#   skip                  the same on the last attempt: nothing in this run judged attribution
#
# `retry` and `skip` cannot stand in for a broken bridge: both need the client's own record that
# the bridge delivered the tool, and a bridge that names nothing on a call it carried is
# `called-unnamed`.
#
# Usage: _attr_cell_outcome "<verdict line>" "<record line>" <first|last>
_attr_cell_outcome() {
  local verdict="$1" record="$2" attempt="$3"
  case "$verdict" in
    named*) echo "pass"; return 0 ;;
    misnamed*|unverified-source*) echo "fail wrong-id"; return 0 ;;
  esac
  case "$record" in
    called*) echo "fail called-unnamed" ;;
    *" not-offered") echo "fail not-offered" ;;
    *) if [ "$attempt" = "first" ]; then echo "retry"; else echo "skip"; fi ;;
  esac
  return 0
}

# A real `claude` run records its conversation in the operator's Claude home, beside their own
# work: <home>/.claude/projects/<its cwd, every non-alphanumeric a dash>/<session>.jsonl and
# <home>/.claude/session-env/<session>/ — and, through the installed hooks, a directory named by
# the session under the hook state root. `rm -rf "$tmp"` reaches none of them: 314 transcript
# folders (47 MB) had piled up by 2026-09-22, three per gate run (16l and 16q).
#
# Removed for THIS leg's $tmp only, and only where two things agree: the folder carries $tmp's
# own name (the mktemp suffix is unique), and EVERY transcript in it recorded a `cwd` under $tmp.
# Folder names are the operator's namespace too, so a name alone never deletes anything; a
# transcript that records no `cwd` at all keeps its folder.
#
# Usage: _smoke_forget_claude_runs "<the leg's tmp>" "<repo root>"
_smoke_forget_claude_runs() {
  local tmp="${1%/}" repo_root="$2" projects mangled dir f sid owned seen
  [ -n "$tmp" ] && [ -n "${HOME:-}" ] || return 0
  projects="$HOME/.claude/projects"
  [ -d "$projects" ] || return 0
  mangled="${tmp//[^A-Za-z0-9]/-}"
  for dir in "$projects/$mangled" "$projects/$mangled"-*; do
    [ -d "$dir" ] || continue
    owned=1
    seen=0
    for f in "$dir"/*.jsonl; do
      [ -f "$f" ] || continue
      seen=1
      if ! _smoke_transcript_ran_under "$f" "$tmp"; then
        owned=0
        break
      fi
    done
    if [ "$seen" != "1" ] || [ "$owned" != "1" ]; then
      continue
    fi
    for f in "$dir"/*.jsonl; do
      sid="${f##*/}"
      sid="${sid%.jsonl}"
      case "$sid" in ''|.*|*/*) continue ;; esac
      rm -rf "$HOME/.claude/session-env/$sid" 2>/dev/null || true
      [ -n "${_attr_program:-}" ] || _attr_program="$(smoke_hook_program "$repo_root/scripts/hooks" "$repo_root")"
      [ -n "${_attr_program:-}" ] && printf '{"hook_event_name":"SessionEnd","session_id":"%s"}' "$sid" \
        | "$_attr_program" --agent claude-code cleanup-dedup >/dev/null 2>&1 || true
    done
    rm -rf "$dir" 2>/dev/null || true
  done
  return 0
}

# Exit 0 when every record of a transcript that names a `cwd` names one under $2, and one does.
_smoke_transcript_ran_under() {
  python3 -c '
import json
import sys

path, root = sys.argv[1], sys.argv[2].rstrip("/") + "/"
seen = False
with open(path, encoding="utf-8") as handle:
    for line in handle:
        try:
            cwd = json.loads(line).get("cwd")
        except (ValueError, AttributeError):
            continue
        if isinstance(cwd, str):
            seen = True
            if not (cwd.rstrip("/") + "/").startswith(root):
                sys.exit(1)
sys.exit(0 if seen else 1)
' "$1" "$2" 2>/dev/null
}

mcp_attribution_leg() {
  local repo_root tmp port upstream token recorder_pid=0
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

  if ! command -v claude >/dev/null 2>&1; then
    warn "no \`claude\` binary — MCP attribution leg skipped" \
      "session attribution is UNVERIFIED in this run"
    return 0
  fi

  # The bridge is the hook program's `mcp-bridge` (HK-3.4), the marker it reads is written by the
  # program's `session-marker` (HK-3.3), and the sessions the leg leaves behind are dropped by its
  # `cleanup-dedup`.
  _attr_program="$(smoke_hook_program "$repo_root/scripts/hooks" "$repo_root")"
  if [ -z "$_attr_program" ]; then
    warn "no hook program to write the session marker with — MCP attribution leg skipped" \
      "session attribution is UNVERIFIED in this run (SMOKE_HOOK_PROGRAM, or cargo to build council-hooks/)"
    return 0
  fi

  upstream="${SMOKE_MCP_URL:-http://localhost:8090/mcp}"
  token="${AI_COUNCIL_API_TOKEN:-}"
  if [ -z "$token" ] && [ -f "$HOME/.claude.json" ]; then
    token="$(python3 - "$HOME/.claude.json" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
s = (d.get("mcpServers") or {}).get("ai-council") or {}
value = (s.get("headers") or {}).get("Authorization") or (s.get("env") or {}).get(
    "AI_COUNCIL_MCP_TOKEN", "")
print(value.split(" ", 1)[-1] if value else "")
PY
)"
  fi
  if [ -z "$token" ]; then
    warn "no AI_COUNCIL_API_TOKEN and none in ~/.claude.json — MCP attribution leg skipped" \
      "session attribution is UNVERIFIED in this run"
    return 0
  fi
  if ! curl -sS -o /dev/null --max-time 10 -X POST "$upstream" \
       -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
       -H 'Accept: application/json, text/event-stream' \
       -H 'mcp-protocol-version: 2025-11-25' \
       -d '{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}' 2>/dev/null; then
    warn "mcp-server at $upstream did not answer — MCP attribution leg skipped" \
      "session attribution is UNVERIFIED in this run"
    return 0
  fi

  tmp="$(mktemp -d)"
  port=$(( 21000 + RANDOM % 2000 ))

  _attr_cleanup() {
    [ "$recorder_pid" != "0" ] && kill "$recorder_pid" 2>/dev/null
    _smoke_forget_claude_runs "$tmp" "$repo_root"
    rm -rf "$tmp" 2>/dev/null
    return 0
  }

  _mcp_attr_recorder > "$tmp/recorder.py"
  RECORDER_PORT="$port" python3 "$tmp/recorder.py" "$upstream" "$tmp/seen.jsonl" \
    >"$tmp/recorder.log" 2>&1 &
  recorder_pid=$!
  sleep 1
  if ! kill -0 "$recorder_pid" 2>/dev/null; then
    warn "the recording proxy did not start — MCP attribution leg skipped" \
      "$(head -c 200 "$tmp/recorder.log" 2>/dev/null)"
    _attr_cleanup
    return 0
  fi

  mkdir -p "$tmp/markers"
  cat > "$tmp/settings.json" <<SETTINGS
{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"$_attr_program","args":["--agent","claude-code","session-marker"],"timeout":10}]}]}}
SETTINGS
  # The registration install-hooks.sh writes: the hook program's bridge service (HK-3.4).
  cat > "$tmp/bridge.json" <<BRIDGE
{"mcpServers":{"ai-council":{"type":"stdio","command":"$_attr_program",
 "args":["mcp-bridge"],
 "env":{"AI_COUNCIL_MCP_URL":"http://127.0.0.1:$port/mcp",
        "AI_COUNCIL_MCP_TOKEN":"Bearer $token"}}}}
BRIDGE
  # The registration this replaces, kept as the control: same client, same prompt, and the
  # header it was supposed to fill.
  cat > "$tmp/direct.json" <<DIRECT
{"mcpServers":{"ai-council":{"type":"http","url":"http://127.0.0.1:$port/mcp",
 "headers":{"Authorization":"Bearer $token",
            "X-AI-Council-Session-ID":"\${CLAUDE_CODE_SESSION_ID:-}"}}}}
DIRECT

  # $1 = work dir, $2 = config, $3 = prompt, $4.. = extra claude args.
  #
  # Each cell gets its OWN work directory, and that is load-bearing rather than tidy: the
  # client keys its conversation history by cwd, so a shared directory would leave cell C
  # resuming cell B's conversation — the one started under the registration this leg exists
  # to show broken — and reading a transcript it never created.
  _attr_run() {
    local work="$1" config="$2" prompt="$3" rc=0
    shift 3
    mkdir -p "$work"
    # Output goes to a log per work dir, and the exit status is kept: a cell that cannot judge a
    # run says what the client printed and how it ended (124 is `timeout` expiring). Both used
    # to be lost — one shared log, deleted by the cleanup — so the 2026-09-15 stall had to be
    # reconstructed from the hook log and the transcript.
    #
    # Stdin is closed: the client must never read the gate's own input (an operator's terminal
    # or a pipe), and on an open pipe it waits 3 s and warns first — measured 2026-09-15, "no
    # stdin data received in 3s, proceeding without it", at the head of a run's last words.
    ( cd "$work" && \
      env AI_COUNCIL_SESSION_MARKER_DIR="$tmp/markers" \
          CLAUDE_CODE_SESSION_ID= CLAUDE_PID= CLAUDECODE= \
        timeout 180 claude -p "$prompt" \
          --strict-mcp-config --mcp-config "$config" --settings "$tmp/settings.json" \
          --allowedTools "$_ATTR_TOOL" "$@" \
        </dev/null >>"$work.log" 2>&1 ) || rc=$?
    _attr_last_rc=$rc
    return 0
  }

  _attr_last_words() {  # the client's last lines for work dir $1, on one line
    local words
    words="$(tail -n 3 "$1.log" 2>/dev/null | tr '\n' ' ' | cut -c1-300 || true)"
    echo "${words:-no output}"
  }

  _attr_transcript_path() {  # newest transcript for work dir $1, i.e. its conversation's file
    # The client slugs a cwd by replacing every character that is not a letter or a digit,
    # dots included — measured, because replacing only `/` produced `-tmp-tmp.AbC-work`
    # against a real `-tmp-tmp-AbC-work` and the leg reported "no transcript" for three runs
    # that had all written one.
    local slug dir
    slug="$(printf '%s' "$1" | sed 's|[^A-Za-z0-9]|-|g')"
    dir="$HOME/.claude/projects/$slug"
    [ -d "$dir" ] || return 0
    ls -t "$dir"/*.jsonl 2>/dev/null | head -1
  }

  _attr_transcript_id() {  # the conversation id for work dir $1: its transcript's name
    _attr_transcript_path "$1" | xargs -r basename | sed 's/\.jsonl$//'
  }

  _attr_seen_sessions() {  # the ids the server actually received, newest run last
    python3 - "$tmp/seen.jsonl" <<'PY' 2>/dev/null || true
import json, sys
try:
    rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
except Exception:
    rows = []
print("\n".join(f"{r.get('method') or '?'}|{r['session']}|{r['source']}" for r in rows))
PY
  }

  local ask='Call the list_projects tool once, then reply with the single word done.'
  # Cell C's second run needs a request the model CANNOT satisfy from the answer already in
  # its context — otherwise "no tool call" is not a rare miss but an outcome correlated with
  # the very mechanism under test, and the instrument goes blind exactly where it must look.
  local ask_again='Call the list_projects tool AGAIN, right now, then reply with the single word done.'

  # ---- A: a fresh run names itself ---------------------------------------------------
  #
  # The run may be made twice — only when the client's own transcript shows the tool was offered
  # and the model never called it (2026-09-15: no assistant turn at all before `timeout 180` ended
  # the client). That is decided by the model and the API behind it, not by attribution, so the
  # second run cannot hide the defect this cell exists for. Every other outcome is final.
  local _attr_last_rc=0 work_a="" conversation="" seen_a="" verdict_a="" record_a="" outcome_a=""
  _attr_cell_a() {  # $1 = work dir, $2 = first|last
    work_a="$1"
    : > "$tmp/seen.jsonl"
    _attr_run "$work_a" "$tmp/bridge.json" "$ask"
    conversation="$(_attr_transcript_id "$work_a")"
    seen_a="$(_attr_seen_sessions)"
    verdict_a="$(_attr_attribution_verdict "$tmp/seen.jsonl" "$conversation")"
    record_a="$(_attr_client_record "$(_attr_transcript_path "$work_a")" "$ask")"
    outcome_a="$(_attr_cell_outcome "$verdict_a" "$record_a" "$2")"
    return 0
  }
  _attr_cell_a "$tmp/work-a" first
  if [ "$outcome_a" = "retry" ] && [ -n "$conversation" ] && [ -n "$seen_a" ]; then
    c yellow "  ...   the tool was offered and the model made no call (client exit $_attr_last_rc: $(_attr_last_words "$work_a")) — running cell A once more"
    _attr_cell_a "$tmp/work-a-again" last
  fi

  if [ -z "$conversation" ]; then
    warn "the client left no transcript — MCP attribution leg inconclusive" \
      "nothing to compare the header against; attribution is UNVERIFIED"
    _attr_cleanup
    return 0
  fi
  if [ -z "$seen_a" ]; then
    warn "no MCP request reached the recorder — MCP attribution leg inconclusive" \
      "not even the startup handshake arrived, so the client never reached the bridge; attribution is UNVERIFIED"
    _attr_cleanup
    return 0
  fi
  case "$outcome_a" in
    pass)
      # The PASS carries its own evidence: WHICH request bore the id, and every
      # request the run made. A green line that only says "named" cannot confirm
      # the premise the skip branches rest on.
      c green "  PASS  a real client named its session on the wire ($conversation, source=hook)"
      c green "        carried on $(_attr_carrier "$verdict_a"); requests: $(_attr_requests "$verdict_a")"
      PASS=$((PASS + 1))
      ;;
    skip|retry)
      warn "a fresh run made no tool call twice — session attribution is UNVERIFIED in this run" \
        "the tool was offered both times and the model never called it; client exit $_attr_last_rc, its last words: $(_attr_last_words "$work_a"); transcript $conversation"
      ;;
    "fail called-unnamed")
      c red "  FAIL  the client called the tool and no request carried its own session id"
      c red "        transcript: $conversation"
      c red "        verdict:    $verdict_a"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - MCP attribution: the client called $_ATTR_TOOL and the header did not carry $conversation ($verdict_a)"
      ;;
    "fail not-offered")
      c red "  FAIL  the client was never offered the tool — the bridge or mcp-server did not deliver it"
      c red "        transcript: $conversation"
      c red "        verdict:    $verdict_a"
      c red "        client exit $_attr_last_rc: $(_attr_last_words "$work_a")"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - MCP attribution: $_ATTR_TOOL was never offered to the client ($verdict_a)"
      ;;
    *)
      # A wrong or unvouched id. The verdict carries the METHODS, so the reader can tell
      # which request brought it.
      c red "  FAIL  the client's requests did not carry its own session id"
      c red "        transcript: $conversation"
      c red "        verdict:    $verdict_a"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - MCP attribution: header did not carry $conversation ($verdict_a)"
      ;;
  esac

  # ---- B: the control — the old registration cannot do it ----------------------------
  : > "$tmp/seen.jsonl"
  _attr_run "$tmp/work-b" "$tmp/direct.json" "$ask"
  local verdict_b
  # The conversation id is irrelevant here — this run must carry NO id at all — so the
  # control is asked with an id it can never match. Any verdict but `unnamed` means the
  # instrument cannot tell attributed from unattributed.
  verdict_b="$(_attr_attribution_verdict "$tmp/seen.jsonl" "no-such-conversation")"

  case "$verdict_b" in
    no-requests*)
      warn "the control run reached the recorder with no requests" \
        "cannot tell a working instrument from a silent one; treat case A with suspicion"
      ;;
    unnamed*)
      c green "  PASS  control: the direct HTTP registration still sends no session id"
      PASS=$((PASS + 1))
      ;;
    *)
      c red "  FAIL  control: the direct HTTP registration named a session"
      c red "        This instrument cannot tell attributed from unattributed, so case A"
      c red "        proves nothing. verdict: $verdict_b"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - MCP attribution control: an unattributable client looked attributed"
      ;;
  esac

  # ---- C: --continue keeps the CONVERSATION's id -------------------------------------
  : > "$tmp/seen.jsonl"
  _attr_run "$tmp/work-c" "$tmp/bridge.json" "$ask"
  local conv_c
  conv_c="$(_attr_transcript_id "$tmp/work-c")"
  : > "$tmp/seen.jsonl"
  _attr_run "$tmp/work-c" "$tmp/bridge.json" "$ask_again" --continue
  local seen_c verdict_c record_c outcome_c
  seen_c="$(_attr_seen_sessions)"
  # The verdict demands `source=hook` for `named`, as cell A does: matching the id alone
  # would also pass on a marker the bridge could not verify, and this is the cell that has
  # to be strictest about WHERE the id came from.
  verdict_c="$(_attr_attribution_verdict "$tmp/seen.jsonl" "$conv_c")"
  # Judged from the resumed run's own prompt: the conversation's first run called the tool too,
  # and that call must not vouch for this one.
  record_c="$(_attr_client_record "$(_attr_transcript_path "$tmp/work-c")" "$ask_again")"
  outcome_c="$(_attr_cell_outcome "$verdict_c" "$record_c" last)"

  if [ -z "$conv_c" ] || [ -z "$seen_c" ]; then
    warn "the --continue case produced no evidence — that cell is UNVERIFIED" \
      "a bridge reading its own environment would not be caught by this run"
  else
    case "$outcome_c" in
      pass)
        c green "  PASS  --continue still names the conversation ($conv_c), not the run"
        c green "        carried on $(_attr_carrier "$verdict_c"); requests: $(_attr_requests "$verdict_c")"
        PASS=$((PASS + 1))
        ;;
      skip|retry)
        # Every recorded request predates the marker because the model never called the tool it
        # was offered — the client's own transcript says so. Nor is this an environment-reading
        # bridge: that one sends the per-run id, non-EMPTY and wrong.
        warn "the --continue case made no tool call — UNVERIFIED" \
          "verdict: $verdict_c; the tool was offered and the model never called it (client exit $_attr_last_rc: $(_attr_last_words "$tmp/work-c")). The --continue half was NOT checked."
        ;;
      "fail called-unnamed")
        c red "  FAIL  --continue: the client called the tool and no request carried the conversation's id"
        c red "        conversation: $conv_c"
        c red "        verdict:      $verdict_c"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - MCP attribution: --continue called $_ATTR_TOOL and the header did not carry $conv_c"
        ;;
      "fail not-offered")
        c red "  FAIL  --continue: the resumed client was never offered the tool"
        c red "        conversation: $conv_c"
        c red "        verdict:      $verdict_c"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - MCP attribution: --continue was never offered $_ATTR_TOOL"
        ;;
      *)
        c red "  FAIL  --continue sent something other than the conversation's id"
        c red "        conversation: $conv_c"
        c red "        verdict:      $verdict_c"
        c red "        This IS what a bridge reading CLAUDE_CODE_SESSION_ID produces: under"
        c red "        --continue that variable holds a per-run id with no transcript."
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - MCP attribution: --continue did not carry the conversation id"
        ;;
    esac
  fi

  _attr_cleanup
  return 0
}
