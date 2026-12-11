#!/usr/bin/env bash
# Gate leg 16v — two agents in ONE conversation do not answer for each other.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL counters
# this file increments.
#
# ## What this exists to catch
#
# A subagent's hook payload carries its parent's `session_id` — measured, not assumed, on 87 live
# subagent payloads out of 6184 parsed from the hook log
# (`knowledge/note/727c3d5539134da08e0dfa745250470c`). Everything the hook layer keyed by session
# alone was therefore shared by every agent in the conversation:
#
#     context delivered to one agent   -> closed the 2-minute dedup for the others
#     a knowledge call by one agent    -> opened the KB-first gate for the others
#
# The second is the sharp one: the gate is an ENFORCEMENT mechanism, and a rule that silently
# stops being enforced looks exactly like a rule that is being obeyed.
#
# ## Why a leg, when unit tests cover both
#
# `tests/unit/test_hooks/test_a_subagent_writes_only_under_its_own_directory.py` drives the real
# hooks, but OFFLINE: no gateway answers, so a hook that exits early writes nothing and its case
# passes without exercising anything (that file says so in its own docstring and carries a control
# for exactly that). Here the hooks talk to the stand's api-gateway and mcp-server, the context actually comes
# back, and the assertion is on what the AGENT WOULD SEE — the only place the defect was visible.
#
# ## Discipline
#
# Every cell states its own precondition and declares a SKIP when the stand cannot provide it —
# never a silent pass. Both cells open with a positive control, because both assert that something
# HAPPENS for the second agent, and "it happened" is also what a completely broken suppression
# would produce. Without the control this leg would go green against a hook that never dedups and
# a gate that never refuses.
#
# ## Seen red, with the controls staying green
#
# Run against the live stand 2026-09-18 with the defect put back — the hooks' per-agent directory
# reduced to "every agent shares the session", which is what the code did before this block:
#
#     PASS  context: a second ask by the same agent is suppressed (control)
#     FAIL  context: the main agent's delivery silenced the subagent
#     PASS  kb-gate: a caller that consulted nothing is refused (control)
#     PASS  kb-gate: the agent that consulted the base is let through
#     FAIL  kb-gate: the main agent's knowledge call opened the gate for a SUBAGENT
#
# Both controls green and both assertions red is what makes the red attributable: a mutation that
# reddens everything proves only that something broke, not that this leg saw it.
#
# Cell 3 was seen red separately, with the drain pointed back at the conversation's queue:
#
#     PASS  the four cells above
#     FAIL  queue: a render parked for a subagent was never handed to it
#
# It took three corrections to get there, and each is a trap worth naming rather than a slip:
#
#   1. it asserted `permissionDecision` — but this hook also delivers the rulebook, so a refusal
#      is emitted whether or not the queue was read. That is asserting the FORM of the answer;
#      the cell now asserts `deferred item(s)`, which only a drain that carried something writes;
#   2. it ran inside the session the cells above use, whose conversation-level queue already held
#      renders the MAIN agent parked — so the wrong queue still had something to carry. It has
#      its own session now;
#   3. its precondition is CHECKED (was anything parked at all?) rather than assumed, because on
#      a file the base knows little about the render prints inline and the cell would be
#      asserting that an empty queue delivers nothing.
#
# Cell 4 was seen red the same way, with the rulebook marker keyed by the conversation again:
#
#     PASS  rulebook: the first agent receives it (control)
#     PASS  rulebook: the same agent does not get it twice (control)
#     FAIL  rulebook: the first agent's copy silenced it for a second agent
#
# It asserts on `the project rulebook in full` — the hook's own words for having CARRIED it —
# rather than on a refusal having happened, for the reason cell 3 had to learn.
#
# Cell 5b, in its first shape (graph-service asking telemetry for the session's MCP reads), was
# seen red twice on 2026-09-28, each half on its own, against the live stand with no mutation at
# all — the running services still carried the code from before the fix. All twelve cells above
# stayed green each time (since KC-0.1/KC-0.4 the read is recorded by the knowledge-read hook and sent
# as `held`; the cell drives that road now):
#
#     mcp-server old, telemetry-service old
#       FAIL  redelivery: get_knowledge did not name the entry it found by its full fqn
#     mcp-server restarted with the fix, telemetry-service old
#       FAIL  redelivery: an entry the agent had just read over MCP was sent again in full
#     both restarted
#       PASS  redelivery: an entry the agent read over MCP is withheld from its next Read
#       PASS  redelivery: a listing that named an entry does not withhold its body (control)
#
# ## The subject is the tree the smoke ANALYSED, and the leg brings its own material (2026-09-23)
#
# Until this date the hooks were asked about a file of the hook package in THIS checkout. The gate
# does not analyse this checkout: `run-tests.sh e2e` copies the carried fixture into the install
# and builds the smoke project from that, so the file was not in the project at all. context-for-path answered 178 bytes, the formatter had nothing to print, and
# cells 1, 3 and 5 declared a skip on every gate run on record — the earliest 2026-09-22, then all
# five runs of 2026-09-23. A skip whose condition can never be false on the gate's own stand is
# not a skip about the stand: it is the biased-skip shape
# (`knowledge/note/86c979755e144bc3b660f7a0a36eea0b`), and it read as three cells that had been
# considered. The red runs quoted above were driven by hand against a real project, which is why
# nobody saw that the gate itself never reached those cells.
#
# Now the hooks speak about `inventory/models.py` in the tree the smoke analysed
# (`SMOKE_REPO_HOST_PATH`, the host side of the fixture `run-tests.sh` places), and the leg writes
# ONE knowledge entry anchored to it before the cells run: about 9 000 characters, so the wide
# render is too big for the 8 000-character inline channel (cell 3's precondition) and small
# enough for the 12 000-character knowledge section to carry whole. It is deleted at the end. When
# that tree is not visible from this host, or the entry binds to nothing, the three cells say so
# ONCE, naming the cause — and cells 2 and 4, which need no material, still run.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-mcp-lib.sh"
# shellcheck source=scripts/internal/smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

# One hook invocation against the live stand. `agent` empty means the main agent.
#
# Two roots, and they are not the same thing: the HOOKS are this checkout's (the code under
# test), while the project they speak about is `tree` — the files the smoke's project was built
# from. Asking about a file the project never analysed gets an empty answer, and an empty answer
# is what every suppression under test also looks like.
#
# The Read hook and the rulebook render on mcp-server (HK-1.2), so the hooks are handed the leg's
# `agent_state_mcp_url` (a local of `agent_state_leg`, read here through bash's dynamic scope).
# They log into the leg's `tmp` the same way: the machine's own hook log (in the hooks root,
# `council-hooks place log`) is the live sessions', and delivery is measured from it.
_agent_state_run() {
  local repo_root="$1" tree="$2" session="$3" token="$4" subject="$5"
  local hook="$6" event="$7" tool="$8" agent="$9" out="${10}"
  local payload
  payload=$(python3 -c '
import json, sys
event, tool, agent, cwd, path, session = sys.argv[1:7]
body = {
    "hook_event_name": event,
    "session_id": session,
    "cwd": cwd,
    "transcript_path": cwd + "/.smoke-agent-transcript.jsonl",
    "tool_name": tool,
    "tool_input": {"file_path": path},
}
if agent:
    body["agent_id"] = agent
    body["agent_type"] = "general-purpose"
print(json.dumps(body))
' "$event" "$tool" "$agent" "$tree" "$tree/$subject" "$session" 2>/dev/null) || return 1
  CLAUDE_PROJECT_DIR="$tree" \
  AI_COUNCIL_PROJECT_NAME="${SMOKE_PROJECT_NAME:-}" \
  AI_COUNCIL_TOKEN="$token" \
  AI_COUNCIL_API_TOKEN="$token" \
  AI_COUNCIL_URL="${BASE:-}" \
  AI_COUNCIL_MCP_URL="${agent_state_mcp_url:-}" \
  AI_COUNCIL_HOOK_LOG_FILE="${tmp:+$tmp/hooks.log}" \
  AI_COUNCIL_TELEMETRY_ENABLED=false \
    smoke_hook_exec "$repo_root/scripts/hooks/ai-council-conventions" "$hook" "${agent_state_program:-}" \
      <<<"$payload" > "$out" 2>"$out.err" || true
  return 0
}

# Everything the agent would SEE from one run: what was printed, plus anything parked for it.
#
# A wide render does not print — the context hook puts it in the agent's queue and says where it went
# — so asserting on stdout alone would read "parked" as "nothing arrived". Measured on this stand:
# cell 3 exists precisely because the subject file's context parks rather than prints.
#
# Returns 0 whatever it finds. An EMPTY queue is an ordinary state — cell 5 drains it on purpose —
# and `cat "$dir"/*` on one fails on the unexpanded glob; called as `x="$(_agent_state_seen …)"`
# under the smoke's `set -euo pipefail`, that failure ended the whole gate, not just this leg.
# Measured 2026-09-23 on the first run with the drain in place: the leg stopped after cell 4.
_agent_state_seen() {
  local out="$1" state_dir="$2" parked
  cat "$out" 2>/dev/null || true
  if [ -n "$state_dir" ] && [ -d "$state_dir/pending-delivery" ]; then
    for parked in "$state_dir/pending-delivery"/*; do
      [ -f "$parked" ] && cat "$parked" 2>/dev/null
    done
  fi
  return 0
}

# The PostToolUse an AI Council knowledge tool fires in Claude Code, carrying the REAL server's
# answer as `tool_response` (cell 5b). No client runs in the gate, so the leg hands the answer it
# got over MCP to the knowledge-read hook (`$SMOKE_KNOWLEDGE_READ_HOOK`, on the hook program since
# HK-3.3) exactly as the client would, in the main agent's session.
_agent_state_mcp_read() {
  local repo_root="$1" tree="$2" session="$3" token="$4" tool="$5" answer="$6" out="$7"
  local payload
  payload=$(python3 -c '
import json, sys
cwd, session, tool, answer = sys.argv[1:5]
print(json.dumps({
    "hook_event_name": "PostToolUse",
    "session_id": session,
    "cwd": cwd,
    "transcript_path": cwd + "/.smoke-agent-transcript.jsonl",
    "tool_name": "mcp__ai-council__" + tool,
    "tool_input": {},
    "tool_response": open(answer, encoding="utf-8").read(),
}))
' "$tree" "$session" "$tool" "$answer" 2>/dev/null) || return 0
  CLAUDE_PROJECT_DIR="$tree" \
  AI_COUNCIL_PROJECT_NAME="${SMOKE_PROJECT_NAME:-}" \
  AI_COUNCIL_TOKEN="$token" \
  AI_COUNCIL_API_TOKEN="$token" \
  AI_COUNCIL_URL="${BASE:-}" \
  AI_COUNCIL_HOOK_LOG_FILE="${tmp:+$tmp/hooks.log}" \
  AI_COUNCIL_TELEMETRY_ENABLED=false \
    smoke_hook_exec "$repo_root/scripts/hooks/ai-council-conventions" "$SMOKE_KNOWLEDGE_READ_HOOK" \
      "${agent_state_program:-}" <<<"$payload" > "$out" 2>"$out.err" || true
  return 0
}

# Where one reader keeps its state — asked of the hook program the hooks ran with
# (`agent_state_program`, read through bash's dynamic scope), so the leg cannot drift from them.
_agent_state_dir() {
  "${agent_state_program:-/nonexistent/council-hooks}" place agent "$2" "$3" 2>/dev/null || echo ""
}

# Where the per-file skip lives for one reader: its current compaction window (7a), derived from the
# transcript `_agent_state_run` names — the program is asked, so the leg cannot drift from the hooks.
_agent_state_window() {
  "${agent_state_program:-/nonexistent/council-hooks}" place window "$2" "$3" "$4" 2>/dev/null \
    || echo ""
}

# What cells 1, 3 and 5 deliver: ONE knowledge entry anchored to the subject in the smoke's project.
# Prints the entry's fqn; on any failure prints nothing and leaves the reason in "$4/seed.reason" —
# a skip that does not say what the stand could not do cannot be told from one that should never
# have happened. Returns 0 always, like every leg helper (see the note at the leg's end).
AGENT_STATE_MATERIAL_MARKER="Written by gate leg 16v"
_agent_state_seed() {
  local token="$1" project_id="$2" subject="$3" tmp="$4" body code answer fqn linked
  if [ -z "$project_id" ] || [ -z "${BASE:-}" ]; then
    echo "the smoke produced no project id or gateway address" > "$tmp/seed.reason"
    return 0
  fi
  body=$(python3 - "$subject" "$AGENT_STATE_MATERIAL_MARKER" <<'PY'
import json, sys
subject, marker = sys.argv[1], sys.argv[2]
# One line of about 225 characters, forty times: over the 8 000-character inline channel, so the
# wide render is parked (cell 3), and under the 12 000-character knowledge section, so it is
# carried whole rather than quoted.
line = (f"{marker} so the hooks have something to deliver about {subject}: the per-agent cells "
        "need a delivery, the queue cell needs one too big to print inline, and the redelivery "
        "cell needs knowledge the server can withhold.\n")
print(json.dumps({
    "type": "note",
    "title": f"smoke 16v material on {subject}",
    "content": line * 40,
    "format": "markdown",
    "tags": ["smoke-agent-state"],
    "affected_patterns": [subject],
}))
PY
) || { echo "could not build the entry body" > "$tmp/seed.reason"; return 0; }
  code=$(curl -s --max-time 30 -o "$tmp/seed.json" -w "%{http_code}" -X POST \
    -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
    -d "$body" "$BASE/api/v1/projects/$project_id/knowledge" 2>/dev/null || echo "000")
  answer=$(python3 -c 'import json, sys
d = json.load(open(sys.argv[1]))
print(d.get("fqn", ""), d.get("linked_count", ""))' "$tmp/seed.json" 2>/dev/null || echo "")
  fqn="${answer%% *}"
  linked="${answer#* }"
  if [ "$code" != "201" ] || [ -z "$fqn" ]; then
    echo "writing the entry answered HTTP $code: $(head -c 160 "$tmp/seed.json" 2>/dev/null)" \
      > "$tmp/seed.reason"
    return 0
  fi
  if [ "$linked" = "0" ]; then
    # Written but bound to nothing: no file of that name in the analysed project, so nothing
    # would ever be delivered for it. Taken back at once rather than left behind.
    # stdout is this function's return value, so nothing but the fqn may reach it.
    curl -s --max-time 20 -o /dev/null -X DELETE -H "Authorization: Bearer $token" \
      "$BASE/api/v1/projects/$project_id/knowledge/$fqn" >/dev/null 2>&1 || true
    echo "the entry bound to nothing — $subject is not in the analysed project" > "$tmp/seed.reason"
    return 0
  fi
  echo "$fqn"
  return 0
}

_agent_state_denied() {
  grep -q '"permissionDecision"[[:space:]]*:[[:space:]]*"deny"' "$1" 2>/dev/null
}

# Returns 0 ALWAYS. A leg that reports through its exit status takes the rest of the gate down
# with it under `set -euo pipefail` — measured, when leg 16e's first live run ate 16c and cleanup.
# The hooks resolved the smoke's project by NAME, from the tree they ran in, under the machine's own
# root and cached the answer there for ten minutes; section 17 deletes the project, so the cache would hand every session on the
# machine a dead id for that name. Removed only while it still names THIS run's project: a real
# project sharing the name keeps its cache. The path is asked of the hook program, never spelt here.
_agent_state_forget_project_name() {
  local tree="$2" cache named
  [ -n "${SMOKE_PROJECT_NAME:-}" ] && [ -n "${PROJECT_ID:-}" ] && [ -n "$tree" ] || return 0
  cache="$("${agent_state_program:-/nonexistent/council-hooks}" place project-resolution \
    "$tree" "$SMOKE_PROJECT_NAME" 2>/dev/null || echo "")"
  if [ -n "$cache" ] && [ -f "$cache" ]; then
    named="$(cat "$cache" 2>/dev/null || echo "")"
    if [ "$named" = "$PROJECT_ID" ]; then
      rm -f "$cache" || true
    fi
  fi
  return 0
}

agent_state_leg() {
  local tmp="" repo_root token session subject
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  # The smoke's token lives ten minutes and a run takes longer, so read the live one from the file
  # `smoke_curl` refreshes — or this leg would hand the hooks a dead token and report its own 401
  # as the product's answer.
  token="${TOKEN:-}"
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "${SMOKE_TOKEN_FILE}" ]; then
    token="$(cat "$SMOKE_TOKEN_FILE")"
  fi

  # `SMOKE_PROJECT_NAME`, not `PROJECT_NAME` — and the difference cost this leg every run it
  # ever made. The smoke names its project in `SMOKE_PROJECT_NAME`; nothing in it assigns
  # `PROJECT_NAME`, so the precondition below was never met and the leg declared a skip on every
  # gate run while reading, in its own output, exactly like a leg that had been considered.
  #
  # A declared skip is honest only when its CONDITION is about the stand. This one was about a
  # variable name, and it correlated perfectly with "the leg never runs" — the biased-skip shape
  # this project has already recorded once. Held now by
  # `tests/unit/test_release_gate/test_a_leg_reads_variables_the_smoke_sets.py`, which derives
  # the variables from the leg files rather than from anyone's memory of them.
  if [ -z "$token" ] || [ -z "${SMOKE_PROJECT_NAME:-}" ]; then
    warn "no token or project name for the agent-state leg" \
      "sections 3 and 11 must have run first; per-agent hook state is UNVERIFIED"
    return 0
  fi

  tmp="$(mktemp -d)"
  session="smoke-agents-$(date +%s)-$$"

  # The Read hook runs on the hook program (HK-3.2). None to be had is said here, once: every cell
  # that reads a render would otherwise read the missing hook's silence as a suppression.
  local agent_state_program
  agent_state_program="$(smoke_hook_program "$repo_root/scripts/hooks/ai-council-conventions" "$repo_root")"
  if [ -z "$agent_state_program" ] || [ ! -x "$agent_state_program" ]; then
    c red "  FAIL  agent-state[read-hook] no hook program to run the Read hook with (SMOKE_HOOK_PROGRAM, an install beside the package, or cargo to build council-hooks/)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - agent-state[read-hook]: no hook program"
  fi

  # Without the stand's mcp-server the hooks would fall back to the machine's own address: an
  # outage, or another stand's answer, either of which reads exactly like a suppression. So every
  # cell that reads a render (1, 3, 4, 5, 5b) is UNVERIFIED then, and says why.
  local agent_state_mcp_url="" no_mcp=""
  agent_state_mcp_url="$(smoke_mcp_url)"
  if [ -z "$agent_state_mcp_url" ]; then
    no_mcp="the gate targets ${BASE:-?} and SMOKE_MCP_URL is not set, and the Read hook and the rulebook render on mcp-server"
  fi

  # The tree the smoke ANALYSED, as this host sees it, and a file in it — see the header for what
  # asking about this checkout instead cost. Without that tree the leg falls back to this checkout
  # for the two cells that need no material, and says why the other three did not run.
  local tree="" material_fqn="" material_reason=""
  subject="inventory/models.py"
  if [ -n "${SMOKE_REPO_HOST_PATH:-}" ] && [ -f "${SMOKE_REPO_HOST_PATH}/$subject" ]; then
    tree="$SMOKE_REPO_HOST_PATH"
    if [ -n "$no_mcp" ]; then
      material_reason="$no_mcp"
    else
      material_fqn="$(_agent_state_seed "$token" "${PROJECT_ID:-}" "$subject" "$tmp")"
      [ -n "$material_fqn" ] || material_reason="$(cat "$tmp/seed.reason" 2>/dev/null || echo "")"
    fi
  else
    tree="$repo_root"
    subject="scripts/install-hooks.sh"
    material_reason="the analysed tree is not visible from this host (SMOKE_REPO_HOST_PATH=${SMOKE_REPO_HOST_PATH:-unset})"
  fi
  if [ -z "$material_fqn" ]; then
    warn "the agent-state leg has no knowledge to deliver" \
      "${material_reason:-no reason given} — per-agent context (cell 1), the queue handover (cell 3), the redelivery window (cell 5) and an MCP read held (cell 5b) are UNVERIFIED"
  fi

  # ---- Cell 1: the context one agent received does not silence another -------------------
  #
  # Control first: the SAME agent asking twice must be suppressed the second time. Without it,
  # a hook that lost its dedup entirely would deliver to everyone and this cell would call that
  # a pass.
  if [ -n "$material_fqn" ]; then
    _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
      "$SMOKE_CONTEXT_HOOK" PreToolUse Read "" "$tmp/a1"
    _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
      "$SMOKE_CONTEXT_HOOK" PreToolUse Read "" "$tmp/a2"

    if [ ! -s "$tmp/a1" ]; then
      warn "the context hook delivered nothing to the first caller" \
        "cannot tell suppression from an empty answer; per-agent delivery is UNVERIFIED — $(head -c 160 "$tmp/a1.err" 2>/dev/null)"
    elif [ -s "$tmp/a2" ]; then
      warn "the context hook delivered twice to the SAME agent" \
        "the dedup this cell measures is not running, so 'the subagent was not silenced' would pass on anything"
    else
      c green "  PASS  context: a second ask by the same agent is suppressed (control)"
      PASS=$((PASS + 1))

      _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
        "$SMOKE_CONTEXT_HOOK" PreToolUse Read "bbbbbbbbbbbbbbbbb" "$tmp/b1"
      if [ -s "$tmp/b1" ]; then
        c green "  PASS  context: a subagent still gets it after the main agent did"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  context: the main agent's delivery silenced the subagent"
        c red "        both share session_id, so a dedup keyed by session alone hides context"
        c red "        from every agent but the first — err: $(head -c 160 "$tmp/b1.err" 2>/dev/null)"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - agent-state: a subagent got no context after the main agent's read"
      fi
    fi
  fi

  # ---- Cell 2: the KB gate one agent opened stays shut for another ------------------------
  #
  # Control first: a caller that has consulted nothing must be REFUSED. If it is allowed, the
  # gate is off on this stand and the cell cannot discriminate — a declared skip, not a pass.
  _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
    "$SMOKE_KB_GATE_HOOK" PreToolUse Read "ccccccccccccccccc" "$tmp/g0"
  if ! _agent_state_denied "$tmp/g0"; then
    warn "the KB gate does not refuse a fresh caller on this stand" \
      "gate disabled or fail-open here, so 'the subagent is still refused' cannot be told from 'nothing refuses'; per-agent enforcement is UNVERIFIED"
  else
    c green "  PASS  kb-gate: a caller that consulted nothing is refused (control)"
    PASS=$((PASS + 1))

    # The real sequence is refused -> asked -> open, and it has to be run in that order: the
    # gate re-arms per TERRITORY and leaves the one it refused in a `kb-pending` file, which the
    # marker hook then opens. Skipping the refusal leaves the marker with no territory to open,
    # so it writes only the session-wide key and the gate — asking for the territory key —
    # refuses again. Measured on the stand while writing this leg: without this line the cell
    # declared a skip instead of passing, which is the discipline working rather than a defect.
    _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
      "$SMOKE_KB_GATE_HOOK" PreToolUse Read "" "$tmp/g_pre"
    # The main agent consults the knowledge base: the real marker hook, the real payload.
    _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
      "$SMOKE_KB_MARKER_HOOK" PostToolUse mcp__ai-council__list_knowledge "" "$tmp/m1"
    _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
      "$SMOKE_KB_GATE_HOOK" PreToolUse Read "" "$tmp/g1"
    if _agent_state_denied "$tmp/g1"; then
      warn "the gate stayed shut for the agent that consulted the base" \
        "the marker hook did not open it, so this cell cannot show the split; $(head -c 160 "$tmp/m1.err" 2>/dev/null)"
    else
      c green "  PASS  kb-gate: the agent that consulted the base is let through"
      PASS=$((PASS + 1))

      _agent_state_run "$repo_root" "$tree" "$session" "$token" "$subject" \
        "$SMOKE_KB_GATE_HOOK" PreToolUse Read "aaaaaaaaaaaaaaaaa" "$tmp/g2"
      if _agent_state_denied "$tmp/g2"; then
        c green "  PASS  kb-gate: a subagent is still refused after the main agent opened it"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  kb-gate: the main agent's knowledge call opened the gate for a SUBAGENT"
        c red "        they share session_id, so a gate keyed by session alone stops being"
        c red "        enforced for every agent after the first — and looks obeyed while it does"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - agent-state: the KB gate opened by one agent opened for another"
      fi
    fi
  fi

  # ---- Cell 3: a render too big to print reaches the reader it was parked for -------------
  #
  # The context hook parks a wide render in the calling agent's queue and the delivery hook
  # carries it through a PreToolUse deny. Nothing but agreement on a directory joins those two
  # hooks, and the offline tests cannot produce this case at all: with no gateway answering,
  # nothing is ever large enough to park. Here a real project answers about a real file.
  #
  # Precondition, checked rather than assumed: the render must actually have been parked. On a
  # file the base knows little about it prints inline, and this cell would then be asserting
  # that an empty queue delivers nothing.
  # Its OWN session, and that is load-bearing. Run inside the session the cells above used, the
  # conversation's queue already holds renders the MAIN agent parked there — so a drain pointed
  # at the wrong queue still finds something to carry and the cell passes while measuring
  # nothing. Measured: with the drain reverted to the conversation's queue this cell stayed
  # green until the session was separated.
  if [ -n "$material_fqn" ]; then
    local parked_agent="dddddddddddddddd1" queue_dir="" cell3_session="${session}-c3"
    queue_dir="$(_agent_state_dir "$repo_root" "$cell3_session" "$parked_agent")"
    _agent_state_run "$repo_root" "$tree" "$cell3_session" "$token" "$subject" \
      "$SMOKE_CONTEXT_HOOK" PreToolUse Read "$parked_agent" "$tmp/p1"
    if [ -z "$queue_dir" ] || ! ls "$queue_dir/pending-delivery"/* >/dev/null 2>&1; then
      warn "no render was parked for the agent-state leg's third cell" \
        "the context for $subject was not parked on this stand — the hook printed $(wc -c < "$tmp/p1" 2>/dev/null || echo 0) bytes directly — so the queue handover is UNVERIFIED"
    else
      _agent_state_run "$repo_root" "$tree" "$cell3_session" "$token" "$subject" \
        "$SMOKE_DELIVERY_HOOK" PreToolUse Read "$parked_agent" "$tmp/d1"
      # The QUEUE's own signature, not "a deny happened": this hook also delivers the rulebook,
      # so a refusal is emitted whether or not the queue was read. Measured — with the drain
      # pointed back at the conversation's queue this cell stayed GREEN on `permissionDecision`
      # alone, which is the forbidden shape (asserting the form of the answer, not its meaning).
      # `deferred item(s)` is produced only by a drain that actually carried something.
      if grep -q 'deferred item' "$tmp/d1" 2>/dev/null; then
        c green "  PASS  queue: the render parked for a subagent is delivered to that subagent"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  queue: a render parked for a subagent was never handed to it"
        c red "        the context hook parks under the calling agent and the delivery hook drains"
        c red "        somewhere else — the two meet on a directory name and nothing else"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - agent-state: a parked render never reached the agent it was parked for"
      fi
    fi
  fi

  # ---- Cell 4: the rulebook reaches every agent, and each of them once --------------------
  #
  # The marker used to be keyed by the conversation, so the first reader to receive the project
  # rulebook silenced it for every other agent — and those agents then worked with none of the
  # project's MUST rules while the log said "delivered". This drives the real hook against the
  # real gateway, so the rules actually come back.
  #
  # `the project rulebook in full` is the hook's own words for having carried it, which is what
  # makes this an assertion about MEANING rather than about a refusal having happened.
  local rb_session="${session}-rb"
  if [ -n "$no_mcp" ]; then
    warn "no MCP endpoint for the rulebook cell" "$no_mcp — per-agent rulebook delivery is UNVERIFIED"
  else
    _agent_state_run "$repo_root" "$tree" "$rb_session" "$token" "$subject" \
      "$SMOKE_DELIVERY_HOOK" PreToolUse Read "eeeeeeeeeeeeeeee1" "$tmp/r1"
    if ! grep -q "the project rulebook in full" "$tmp/r1" 2>/dev/null; then
      warn "the rulebook did not reach the first agent on this stand" \
        "no project-scope rules, or the fetch failed — per-agent rulebook delivery is UNVERIFIED"
    else
      c green "  PASS  rulebook: the first agent receives it (control)"
      PASS=$((PASS + 1))

      _agent_state_run "$repo_root" "$tree" "$rb_session" "$token" "$subject" \
        "$SMOKE_DELIVERY_HOOK" PreToolUse Read "eeeeeeeeeeeeeeee1" "$tmp/r2"
      if grep -q "the project rulebook in full" "$tmp/r2" 2>/dev/null; then
        warn "the rulebook went out twice to the SAME agent" \
          "the once-per-reader marker is not holding, so 'a second agent got it' would pass on anything"
      else
        c green "  PASS  rulebook: the same agent does not get it twice (control)"
        PASS=$((PASS + 1))

        _agent_state_run "$repo_root" "$tree" "$rb_session" "$token" "$subject" \
          "$SMOKE_DELIVERY_HOOK" PreToolUse Read "eeeeeeeeeeeeeeee2" "$tmp/r3"
        if grep -q "the project rulebook in full" "$tmp/r3" 2>/dev/null; then
          c green "  PASS  rulebook: a second agent in the same conversation gets its own copy"
          PASS=$((PASS + 1))
        else
          c red "  FAIL  rulebook: the first agent's copy silenced it for a second agent"
          c red "        they share session_id, so a marker keyed by the conversation hides every"
          c red "        project MUST from every agent but the first — and calls that a delivery"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - agent-state: the rulebook reached only the first agent of a conversation"
        fi
      fi
    fi
  fi

  # ---- Cell 5: the redelivery window is per agent, and a held entry is not re-addressed -----
  #
  # The hook's own skip is one of two suppressions and the smaller one. graph-service keeps a
  # twenty-minute ledger of what a reader already holds and withholds those entries, naming them
  # instead of sending them again. Its key was the client session id — and a subagent shares its
  # parent's — so the parent's deliveries withheld knowledge from every subagent it spawned, each
  # of which holds none of what the parent read. Nothing offline can see this: it needs the
  # gateway to record a delivery, telemetry to store it, and graph-service to read it back.
  #
  # The control is the MAIN agent's own repeat: if withholding never fires on this stand, "the
  # subagent was not withheld from" passes on a filter that withholds nothing.
  #
  # And the hook's half (ADR-157): an entry the reader was SHOWN is not addressed again when the
  # server withholds it. The first delivery is handed over below exactly as the agent's next tool
  # call hands it (the delivery hook) — a parked text nobody drained was never shown, and does
  # not count. Offline tests cannot answer this one either: the hook records the fqn of the row it
  # rendered and later compares the fqn of the row the server withheld, and only the live server
  # says whether those are the same string.
  if [ -n "$material_fqn" ]; then
    local rd_session="${session}-rd" rd_main="" rd_sub="" rd_seen="" rd_window="" tries=0
    local short_fqn="${material_fqn#*::}"
    rd_main="$(_agent_state_dir "$repo_root" "$rd_session" "")"
    rd_sub="$(_agent_state_dir "$repo_root" "$rd_session" "fffffffffffffff01")"
    _agent_state_run "$repo_root" "$tree" "$rd_session" "$token" "$subject" \
      "$SMOKE_CONTEXT_HOOK" PreToolUse Read "" "$tmp/rd1"
    rd_seen="$(_agent_state_seen "$tmp/rd1" "$rd_main")"

    # Matched IN-PROCESS, never through a pipe — and this cell learned why the hard way.
    # `printf … | grep -q` exits on the first match, the producer takes EPIPE on its next write,
    # and `pipefail` (line 1) promotes that to the pipeline's status: a MATCH reads as a MISS.
    # Measured here on the first live run — 29 277 characters of delivered knowledge reported as
    # "carries none on this stand". The project's MUST about this names destruction as the cost;
    # here the cost was a cell that declared a skip over a stand that had answered it perfectly.
    #
    # `[Knowledge/` and not `Knowledge:` — the second is the inline channel's accounting header,
    # and a wide render is PARKED rather than printed, so on this very subject it never appears.
    # The per-entry prefix is what a delivered entry carries in either channel.
    if [[ "$rd_seen" != *"[Knowledge/"* ]]; then
      warn "no knowledge came back for the redelivery cell" \
        "$subject carries none on this stand, so there is nothing to withhold and the server-side window is UNVERIFIED — saw ${#rd_seen} chars: $(printf '%s' "$rd_seen" | head -c 160 | tr '\n' ' ')"
    else
      # The hand-over. What it prints is cell 3's business; here it only makes the reader HOLD what
      # it was sent, which is the state the ADR-157 assertion below is about.
      _agent_state_run "$repo_root" "$tree" "$rd_session" "$token" "$subject" \
        "$SMOKE_DELIVERY_HOOK" PreToolUse Read "" "$tmp/rd_handover"

      # The row is written detached and travels gateway -> telemetry before graph-service can read
      # it, so this POLLS rather than assuming. The hook's own per-file skip is cleared each time:
      # it would stop the request before it reached the server, and a request never sent is not
      # evidence about what the server would have answered.
      while [ "$tries" -lt 10 ]; do
        tries=$((tries + 1))
        rd_window="$(_agent_state_window "$repo_root" "$rd_session" "" "$tree/.smoke-agent-transcript.jsonl")"
        [ -n "$rd_window" ] && rm -f "$rd_window/seen"/* 2>/dev/null
        _agent_state_run "$repo_root" "$tree" "$rd_session" "$token" "$subject" \
          "$SMOKE_CONTEXT_HOOK" PreToolUse Read "" "$tmp/rd2"
        rd_seen="$(_agent_state_seen "$tmp/rd2" "$rd_main")"
        [[ "$rd_seen" == *"delivered to this session earlier"* ]] && break
        sleep 1
      done

      if [[ "$rd_seen" != *"delivered to this session earlier"* ]]; then
        warn "the server never withheld a repeat for the main agent" \
          "window off, telemetry not recording, or the ledger unreadable — so 'the subagent was not withheld from' would pass on a filter that suppresses nothing"
      else
        c green "  PASS  redelivery: the server withholds a repeat from the same agent (control)"
        PASS=$((PASS + 1))

        # The entry's own body must be ABSENT for this to mean anything: had the server sent it
        # again there would be nothing withheld to address, and "no address" would pass on a
        # ledger that never ran.
        if [[ "$rd_seen" == *"$AGENT_STATE_MATERIAL_MARKER"* ]]; then
          warn "the server sent the leg's entry again instead of withholding it" \
            "so 'its address is not repeated' cannot be asked of this delivery — the hook's ledger (ADR-157) is UNVERIFIED"
        # No quote in the pattern, on purpose: what the hook prints inline is JSON, where the
      # address reads `get_knowledge(\"knowledge/…\")`. The first cut matched the bare-quote
      # form, never matched anything, and stayed GREEN against a hook whose ledger was never
      # read — seen on the stand 2026-09-23, fixed before this cell was trusted.
      elif [[ "$rd_seen" == *"re-read it with get_knowledge("*"$short_fqn"* ]]; then
          c red "  FAIL  redelivery: the hook re-addressed an entry this agent had been shown (ADR-157)"
          c red "        the ledger did not recognise the server's withheld row as the entry it"
          c red "        delivered — its fqn differs from the one recorded, or the hand-over did not count"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - agent-state: a withheld entry this agent had been shown was addressed again"
        else
          c green "  PASS  redelivery: an entry this agent was shown is withheld without its address (ADR-157)"
          PASS=$((PASS + 1))
        fi

        _agent_state_run "$repo_root" "$tree" "$rd_session" "$token" "$subject" \
          "$SMOKE_CONTEXT_HOOK" PreToolUse Read "fffffffffffffff01" "$tmp/rd3"
        rd_seen="$(_agent_state_seen "$tmp/rd3" "$rd_sub")"
        if [[ "$rd_seen" == *"delivered to this session earlier"* ]]; then
          c red "  FAIL  redelivery: a subagent was refused entries its PARENT was handed"
          c red "        they share the client session id, so a ledger keyed by session alone"
          c red "        names entries the subagent has never seen and tells it to re-read them"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - agent-state: the server withheld knowledge from a subagent that never received it"
        elif [[ "$rd_seen" != *"[Knowledge/"* ]]; then
          # The excerpt is the point: a skip that only says "nothing came back" sends the next
          # reader guessing, and this cell's first live run cost exactly that.
          warn "the subagent got no knowledge at all in the redelivery cell" \
            "cannot tell 'delivered whole' from 'delivered nothing'; the server-side split is UNVERIFIED — saw ${#rd_seen} chars: $(printf '%s' "$rd_seen" | head -c 160 | tr '\n' ' ')"
        else
          c green "  PASS  redelivery: a subagent still receives what its parent already holds"
          PASS=$((PASS + 1))
        fi
      fi
    fi
  fi

  # ---- Cell 5b: an entry the agent READ over MCP is one it holds (KC-0.4) --------------------
  #
  # What a reader holds is said by the hook that showed it (KC-0.1): the knowledge-read hook, on the
  # PostToolUse of `get_knowledge` / `brief_me_on`, writes what the answer handed over WHOLE into the
  # calling agent's window, and the next Read sends it as `held`. No client runs here, so the leg
  # asks the REAL server over MCP and hands the answer to the hook the way the client would — the
  # hook is judged on the server's actual answer, not on a fixture of it.
  #
  # Each half has a session of its own that no hook has delivered to: a hook delivery would make
  # the entry held by itself, and the cell would pass with the MCP read contributing nothing.
  #
  #   subject  `get_knowledge` by the SHORT form — the one the hooks print and agents pass. The hook
  #            keys an entry by the full fqn the answer names, so the answer must name it; the next
  #            Read must then withhold the body.
  #   control  `list_knowledge` naming the same entry, through the same hook: a listing shows a
  #            title, not a body, so the next Read must still carry it.
  if [ -n "$material_fqn" ]; then
    local mcp_url="$agent_state_mcp_url" mcp_answer="" mcp_seen="" mcp_short="${material_fqn#*::}" mcp_held=0
    local mcp_get_session="${session}-mcpg" mcp_list_session="${session}-mcpl"
    mcp_answer="$(smoke_mcp_call "$mcp_url" "$token" "$mcp_get_session" get_knowledge \
      "{\"project\":\"${PROJECT_ID:-}\",\"fqn\":\"$mcp_short\"}")"
    if [[ "$mcp_answer" != *"$AGENT_STATE_MATERIAL_MARKER"* ]]; then
      warn "get_knowledge over MCP did not hand the leg's entry over" \
        "so 'an MCP read is held' cannot be asked — saw ${#mcp_answer} chars: $(printf '%s' "$mcp_answer" | head -c 160 | tr '\n' ' ')"
    elif [[ "$mcp_answer" != *"fqn=\"$material_fqn\""* ]]; then
      c red "  FAIL  redelivery: get_knowledge did not name the entry it found by its full fqn"
      c red "        the hook keys a read by the fqn the answer names, so this read is held by"
      c red "        nothing — asked with '$mcp_short'"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - agent-state: get_knowledge echoed the caller's fqn, so the read was not recorded"
    else
      printf '%s' "$mcp_answer" > "$tmp/mcpg.answer"
      _agent_state_mcp_read "$repo_root" "$tree" "$mcp_get_session" "$token" get_knowledge \
        "$tmp/mcpg.answer" "$tmp/mcpg.hook"
      _agent_state_run "$repo_root" "$tree" "$mcp_get_session" "$token" "$subject" \
        "$SMOKE_CONTEXT_HOOK" PreToolUse Read "" "$tmp/mcpg"
      mcp_seen="$(_agent_state_seen "$tmp/mcpg" "$(_agent_state_dir "$repo_root" "$mcp_get_session" "")")"
      if [[ "$mcp_seen" == *"delivered to this session earlier"* ]] \
        && [[ "$mcp_seen" != *"$AGENT_STATE_MATERIAL_MARKER"* ]]; then
        c green "  PASS  redelivery: an entry the agent read over MCP is withheld from its next Read"
        PASS=$((PASS + 1))
        mcp_held=1
      elif [[ "$mcp_seen" == *"$AGENT_STATE_MATERIAL_MARKER"* ]]; then
        c red "  FAIL  redelivery: an entry the agent had just read over MCP was sent again in full"
        c red "        the knowledge-read hook recorded nothing for this read, the Read did not send it as"
        c red "        held, or graph-service ignored what the reader holds"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - agent-state: an entry read over MCP was re-delivered in full by the next Read"
      else
        warn "the Read after an MCP read delivered no knowledge at all" \
          "cannot tell 'withheld' from 'nothing to deliver'; whether an MCP read is held is UNVERIFIED — saw ${#mcp_seen} chars: $(printf '%s' "$mcp_seen" | head -c 160 | tr '\n' ' ')"
      fi
    fi

    if [ "$mcp_held" = "1" ]; then
      mcp_answer="$(smoke_mcp_call "$mcp_url" "$token" "$mcp_list_session" list_knowledge \
        "{\"project\":\"${PROJECT_ID:-}\",\"tags\":\"smoke-agent-state\"}")"
      if [[ "$mcp_answer" != *"$mcp_short"* ]]; then
        warn "list_knowledge did not name the leg's entry" \
          "so 'a listing is not a read' cannot be asked — saw ${#mcp_answer} chars: $(printf '%s' "$mcp_answer" | head -c 160 | tr '\n' ' ')"
      else
        printf '%s' "$mcp_answer" > "$tmp/mcpl.answer"
        _agent_state_mcp_read "$repo_root" "$tree" "$mcp_list_session" "$token" list_knowledge \
          "$tmp/mcpl.answer" "$tmp/mcpl.hook"
        _agent_state_run "$repo_root" "$tree" "$mcp_list_session" "$token" "$subject" \
          "$SMOKE_CONTEXT_HOOK" PreToolUse Read "" "$tmp/mcpl"
        mcp_seen="$(_agent_state_seen "$tmp/mcpl" "$(_agent_state_dir "$repo_root" "$mcp_list_session" "")")"
        if [[ "$mcp_seen" == *"$AGENT_STATE_MATERIAL_MARKER"* ]]; then
          c green "  PASS  redelivery: a listing that named an entry does not withhold its body (control)"
          PASS=$((PASS + 1))
        else
          c red "  FAIL  redelivery: a listing withheld a body the reader never saw"
          c red "        list_knowledge shows titles; counting it as a read suppresses the entry itself"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - agent-state: a list_knowledge call withheld the body of an entry it only named"
        fi
      fi
    fi
  fi

  # The entry this leg wrote. The smoke deletes the whole project later, but a leg that ends early,
  # or a run pointed at a real project, would leave it behind — it is this leg's to take back.
  if [ -n "$material_fqn" ] && [ -n "${PROJECT_ID:-}" ] && [ -n "${BASE:-}" ]; then
    curl -s --max-time 20 -o /dev/null -X DELETE -H "Authorization: Bearer $token" \
      "$BASE/api/v1/projects/$PROJECT_ID/knowledge/$material_fqn" 2>/dev/null || true
  fi

  # Only this leg's own session. Anything else under the state root belongs to a live agent. The root
  # is asked of the program the hooks ran with, so the sweep cannot aim where they did not write.
  local state
  state="$("${agent_state_program:-/nonexistent/council-hooks}" place state-root 2>/dev/null \
    || echo "")"
  if [ -n "$state" ] && [ -n "$session" ]; then
    rm -rf "${state:?}/${session}" "${state:?}/${session}-c3" \
      "${state:?}/${session}-rb" "${state:?}/${session}-rd" \
      "${state:?}/${session}-mcpg" "${state:?}/${session}-mcpl"
  fi
  _agent_state_forget_project_name "$repo_root" "$tree"
  [ -n "$tmp" ] && rm -rf "$tmp"
  return 0
}
