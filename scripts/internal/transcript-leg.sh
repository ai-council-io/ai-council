#!/usr/bin/env bash
# Section 16b, second half — the transcript itself: can a long task be READ, and does a poll
# see edits?
#
# On 2026-08-21 a task with 684 persisted rows rendered 500 of them and said nothing about the
# rest. The messages the window cut were the task statement, the plan discussion, and the
# "continue" that sent the agent off building another task's feature — so the evidence that
# the task had gone wrong was exactly the evidence that was invisible.
#
# The fake agent has by now emitted enough rows to outgrow the opening window
# (SMOKE_FILLER_ROWS), and ended one turn twice so a persisted row was REWRITTEN in place.
# Both are things no fixture-backed test can produce.
#
# THE TURN IS READ ONLY ONCE IT IS WHOLE — transcript[first-turn-landed]. The gate answers the
# card the moment the fake agent says it dropped its runner, and that is while agent-gateway
# is still writing the turn: one ordered RecordPromptEvents stream per turn, measured
# 2026-09-23 at 3.7-4.2 s for 607 rows on the local stand. Read at once, this leg saw 467
# rows (288 on 2026-09-09), warned "raise SMOKE_FILLER_ROWS" about a fixture that had emitted
# 600 every time, and left pagination unverified on runs where nothing was wrong with it. So
# it first waits for the turn's TERMINAL row — the last thing that stream writes, so every row
# before it is in — and a terminal that never lands inside SMOKE_TRANSCRIPT_SETTLE_S (default
# 60) is a FAILURE: ADR-043 promises a terminal row on every exit path, and a history writer
# that loses the tail of a burst turn loses its terminal first.
#
# THE ANSWER'S OWN TURN IS WAITED FOR TOO — transcript[resumed-turn-landed]. Answering the dead
# card starts a turn of its own, and that turn writes into the same transcript (its question and
# a terminal ended twice) while this leg reads. On 2026-10-15 the first turn was whole, the read
# went ahead, and the idle poll met the resumed turn's rows: "an idle delta poll returned 2 rows
# (cursor 606 → 609)" — red about a poll that was not idle, not about the delta read. The
# caller passes the turn's id from the answer's own response; its terminal is waited for the
# same way and on the same budget, and one that never lands is a FAILURE for the same promise.
#
# What it cannot see, said here rather than in a report:
#
#   * With SMOKE_DOUBLE_TERMINAL=0 the fake agent ends its turn with no terminal, nothing marks
#     the end of the write, and the transcript is read once — declared, not silent.
#   * With no resuming turn named (the answer returned none — its own FAIL upstream) there is
#     nothing to wait for; the idle poll is judged and the warning says it may meet a turn.
#   * The idle poll proves nothing ELSE writes after both turns end; a writer this leg does not
#     know about would turn it red, and that is the poll doing its job.
#   * The wait proves the write FINISHED, not that it finished inside the close's own wait
#     (agent-gateway's _CLOSE_TIMEOUT_SECONDS): a write handed to the background still lands,
#     and the leg cannot tell the two apart. The unit tests of prompt_persistence can.
#
# HOW EACH IS MADE RED — tests/unit/test_release_gate/test_the_transcript_leg_reads_a_whole_turn.py
# sources this file against a stub transcript API:
#
#     transcript[first-turn-landed]        the turn's terminal row never appears
#     transcript[resumed-turn-landed]      the answer's turn's terminal row never appears
#     "an idle poll returns nothing …"     the resumed turn's wait removed: its rows land
#                                          between the tail read and the poll
#     "a truncated transcript says so",    the wait removed, so the read lands mid-write
#     "paging back reconstructs …"
#     "a resumed turn carries a            a transcript that fits the window — the brief used
#      recovery brief"                     to share the pagination's early return, and went
#                                          unjudged whenever the window was not outgrown
#
# Switch and knob: none of its own — it runs inside the workspace leg (SMOKE_WORKSPACE_LEG).
# SMOKE_TRANSCRIPT_SETTLE_S bounds the wait.

transcript_assertions() {
  local task_id="$1" agent_log="$2" resumed_prid="${3:-}"

  _transcript_wait_for_first_turn "$task_id" "$agent_log"
  if [ "$_TRANSCRIPT_FIRST_TURN" = "missing" ]; then
    warn "the transcript was not paged" \
      "its first turn is missing its tail, so pagination over it would prove nothing"
  else
    _TRANSCRIPT_RESUMED_TURN="unknown"
    if [ "$_TRANSCRIPT_FIRST_TURN" = "unknown" ]; then
      : # nothing marks the end of a write in this run; that is already declared
    elif [ -z "$resumed_prid" ]; then
      warn "no resuming turn to wait for" \
        "the answer named no turn, so the idle poll below may meet one mid-write"
    else
      _transcript_wait_for_turn "transcript[resumed-turn-landed]" "the turn the answer started" \
        "$task_id" "$resumed_prid"
      _TRANSCRIPT_RESUMED_TURN="$_TRANSCRIPT_TURN"
    fi
    _transcript_read_back "$task_id" "$agent_log"
  fi
  # Judged on every run: whether Council put a brief on the wire has nothing to do with how
  # long the transcript is, and it used to be skipped with the pagination.
  _transcript_recovery_brief "$agent_log"

  # Explicit, so the function's exit status never depends on which branch above
  # happened to run last. MEASURED (bash 5.2.21): a function whose LAST command
  # is a failing AND-list returns 1, and a plain call to it then ends the script
  # under `set -e`. The same list in the MIDDLE of a function is harmless —
  # POSIX suppresses -e for every element of an AND-OR list but the last — so
  # the rule worth remembering is about the function's ENDING, not about `&&`.
  return 0
}

# Sets _TRANSCRIPT_FIRST_TURN to `landed`, `missing` (a FAIL was recorded), or `unknown` (a
# declared warning: there is nothing to wait for). A variable rather than an exit status: this
# runs under `set -e`, and a function called as a condition runs with `-e` suspended.
_transcript_wait_for_first_turn() {
  local task_id="$1" agent_log="$2"
  local prid="" line=""
  _TRANSCRIPT_FIRST_TURN="unknown"

  # The first turn is the first one the fake agent reports raising its card on. Read in bash,
  # not through a pipe: `grep | head` under pipefail turns an early exit into a failure.
  while IFS= read -r line; do
    case "$line" in
      *"raised smoke-q-1 on "*", then dropped the runner"*)
        prid="${line#*raised smoke-q-1 on }"
        prid="${prid%%,*}"
        break
        ;;
    esac
  done < "$agent_log"

  if ! grep -q "superseding terminal" "$agent_log" 2>/dev/null; then
    warn "the fake agent ended its first turn with no terminal row" \
      "nothing marks the end of that turn's write, so the transcript is read once and may be read mid-write"
    return 0
  fi
  if [ -z "$prid" ]; then
    warn "the agent log names no turn that raised the card" \
      "the transcript is read once and may be read mid-write"
    return 0
  fi

  _transcript_wait_for_turn "transcript[first-turn-landed]" "the first turn" "$task_id" "$prid"
  _TRANSCRIPT_FIRST_TURN="$_TRANSCRIPT_TURN"
  return 0
}

# Waits for turn <prid>'s terminal row in the task's history, on the SMOKE_TRANSCRIPT_SETTLE_S
# budget, and reports <marker> — passed WHOLE by the caller, so the marker stands literally in this
# file where the gate that every marker has a reddening mutation looks for it. Sets
# _TRANSCRIPT_TURN to `landed` or `missing` (a FAIL was recorded) — a variable, for the reason
# given above.
_transcript_wait_for_turn() {
  local marker="$1" what="$2" task_id="$3" prid="$4"
  local budget="${SMOKE_TRANSCRIPT_SETTLE_S:-60}" started="$SECONDS"
  local body="" landed="" rows=""

  while :; do
    body=$(smoke_curl -s "$BASE/api/v1/tasks/$task_id/messages" || echo "")
    landed=$(echo "$body" | python3 -c "
import sys, json
prid = sys.argv[1]
rows = json.load(sys.stdin).get('messages') or []
print('yes' if any(m.get('kind') == 'turn_complete' and m.get('prompt_request_id') == prid
                   for m in rows if isinstance(m, dict)) else 'no')
" "$prid" 2>/dev/null || echo "unreadable")
    [ "$landed" = "yes" ] && break
    if [ $((SECONDS - started)) -ge "$budget" ]; then
      rows=$(echo "$body" | python3 -c \
        "import sys,json; print(json.load(sys.stdin).get('total_count','?'))" 2>/dev/null || echo "?")
      c red "  FAIL  $marker turn $prid has no terminal row in history after ${budget} s ($rows rows readable, last read: $landed)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - $marker: turn $prid never reached its terminal row"
      _TRANSCRIPT_TURN="missing"
      return 0
    fi
    sleep 1
  done

  _TRANSCRIPT_TURN="landed"
  c green "  PASS  $marker the history of $what is whole — its terminal row was readable after $((SECONDS - started)) s"
  PASS=$((PASS + 1))
  return 0
}

_transcript_read_back() {
  local task_id="$1" agent_log="$2"
  local tail_body="" total="" returned="" more="" oldest="" cursor=""

  tail_body=$(smoke_curl -s "$BASE/api/v1/tasks/$task_id/messages" || echo "")
  total=$(echo "$tail_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('total_count',0))" 2>/dev/null || echo 0)
  returned=$(echo "$tail_body" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('messages') or []))" 2>/dev/null || echo 0)
  more=$(echo "$tail_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('has_more_before'))" 2>/dev/null || echo "?")
  oldest=$(echo "$tail_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('oldest_seq',0))" 2>/dev/null || echo 0)
  cursor=$(echo "$tail_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('latest_change_seq',0))" 2>/dev/null || echo 0)

  if [ "$total" -le "$returned" ]; then
    warn "the smoke transcript did not outgrow the opening window" \
      "total=$total returned=$returned — raise SMOKE_FILLER_ROWS; pagination is UNVERIFIED"
    return 0
  fi

  # 1. The window ADMITS it is a window. This is the assertion whose absence
  #    made the truncation invisible in the first place.
  if [ "$more" = "True" ]; then
    c green "  PASS  a truncated transcript says so ($returned of $total rows)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  $total rows exist, $returned returned, has_more_before=$more"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - the chat window hides history without saying so"
  fi

  # 2. Paging back reaches seq 1, with no gaps and no repeats. Gaps and repeats
  #    are the two ways pagination lies, and neither is visible in one page.
  local page_body="" walked="" cur="$oldest" guard=0 seqs_file
  seqs_file=$(mktemp)
  echo "$tail_body" | python3 -c "
import sys, json
for m in json.load(sys.stdin).get('messages') or []:
    print(m['seq'])
" >>"$seqs_file" 2>/dev/null || true
  while [ "$cur" -gt 1 ] && [ "$guard" -lt 40 ]; do
    guard=$((guard + 1))
    page_body=$(smoke_curl -s \
      "$BASE/api/v1/tasks/$task_id/messages?before_seq=$cur&limit=200" || echo "")
    walked=$(echo "$page_body" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('messages') or []))" 2>/dev/null || echo 0)
    [ "$walked" = "0" ] && break
    echo "$page_body" | python3 -c "
import sys, json
for m in json.load(sys.stdin).get('messages') or []:
    print(m['seq'])
" >>"$seqs_file" 2>/dev/null || true
    cur=$(echo "$page_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('oldest_seq',0))" 2>/dev/null || echo 0)
  done
  # What "reconstructs the transcript" means, precisely:
  #
  #   * every row exactly once — repeats and omissions are the two ways
  #     pagination lies, and neither shows up inside a single page;
  #   * it reaches seq 1 — the task's first message, the thing that was
  #     unreachable on 2026-08-21;
  #   * at least as many rows as the tail read said exist — the turn is still
  #     running, so MORE is normal and fewer is a loss.
  #
  # NOT contiguity. ``seq`` has holes by design: superseding a turn's terminal
  # REUSES the row and moves it to the tail, vacating the seq it came from
  # (chat_storage.ChatStorage.append_chat_message). Asserting a gapless range encoded a
  # belief the table does not hold, and this leg reported "gaps" on a perfectly
  # correct transcript until the live run showed 607 rows spanning seq 1..609.
  local verdict
  verdict=$(python3 -c "
import sys
seqs = sorted(int(x) for x in open(sys.argv[1]) if x.strip())
expected = int(sys.argv[2])
if not seqs:
    print('empty')
elif len(seqs) != len(set(seqs)):
    print('repeats')
elif seqs[0] != 1:
    print(f'never-reached-the-first-row-stopped-at-{seqs[0]}')
elif len(seqs) < expected:
    print(f'lost-rows-{expected - len(seqs)}')
else:
    print(f'ok-{len(seqs)}')
" "$seqs_file" "$total" 2>/dev/null || echo "error")
  rm -f "$seqs_file"
  case "$verdict" in
    ok-*)
      c green "  PASS  paging back reconstructs the whole transcript (${verdict#ok-} rows, each once)"
      PASS=$((PASS + 1))
      ;;
    *)
      c red "  FAIL  paging back does not reconstruct the transcript ($verdict)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - transcript pagination is lossy: $verdict"
      ;;
  esac

  # 3. An idle delta costs nothing and still hands back a usable cursor. "Idle" is a claim about
  #    the transcript: a turn known to be still writing makes the poll non-empty for a reason
  #    that has nothing to do with the delta read, so it is not judged then — and says so.
  local delta_body delta_rows delta_cursor
  if [ "${_TRANSCRIPT_RESUMED_TURN:-unknown}" = "missing" ]; then
    warn "the idle poll was not judged" \
      "the turn the answer started has not reached its terminal row, so the transcript is still being written"
  else
    delta_body=$(smoke_curl -s \
      "$BASE/api/v1/tasks/$task_id/messages?since_change_seq=$cursor" || echo "")
    delta_rows=$(echo "$delta_body" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('messages') or []))" 2>/dev/null || echo -1)
    delta_cursor=$(echo "$delta_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('latest_change_seq',0))" 2>/dev/null || echo 0)
    if [ "$delta_rows" = "0" ] && [ "$delta_cursor" = "$cursor" ]; then
      c green "  PASS  an idle poll returns nothing and keeps its cursor"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  an idle delta poll returned $delta_rows rows (cursor $cursor → $delta_cursor)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - the delta read is not idle-cheap"
    fi
  fi

  # 4. The assertion ``change_seq`` exists for. The fake agent ended a turn
  #    twice; state-service REWROTE the existing terminal row rather than
  #    appending one. That edit happens below any seq-based cursor, so a poller
  #    keyed on seq would render the superseded verdict forever.
  if grep -q "superseding terminal" "$agent_log" 2>/dev/null; then
    # The agent ended a turn TWICE: an error, then a completion. A completion
    # outranks a failure whenever it arrives, so state-service REWROTE the
    # existing terminal row instead of appending one — the turn still ends
    # exactly once, and the row that says so is the one already in the
    # transcript, edited where it lies.
    local edited_id
    edited_id=$( (smoke_curl -s \
      "$BASE/api/v1/tasks/$task_id/messages?before_seq=999999&limit=2000" || echo "") \
      | python3 -c "
import sys, json
rows = json.load(sys.stdin).get('messages') or []
terminals = {}
for m in rows:
    if m.get('kind') in ('turn_complete', 'error'):
        terminals.setdefault(m.get('prompt_request_id') or '', []).append(m)
# A turn ends exactly once. Two rows would mean the supersede appended.
doubled = [p for p, ms in terminals.items() if len(ms) > 1]
if doubled:
    print('doubled')
else:
    done = [ms[0] for ms in terminals.values() if ms[0].get('kind') == 'turn_complete']
    print(done[0]['id'] if done else 'no-completion')
    print(done[0]['change_seq'] if done else 0)
" 2>/dev/null || echo "error")
    local want_id want_cursor
    want_id=$(echo "$edited_id" | head -n1)
    want_cursor=$(echo "$edited_id" | tail -n1)
    if [ "$want_id" = "doubled" ] || [ "$want_id" = "no-completion" ] \
        || [ "$want_id" = "error" ]; then
      c red "  FAIL  the superseding terminal did not rewrite the existing row ($want_id)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - a turn ended twice in the transcript"
    else
      # …and asking for changes since JUST BEFORE that row's revision must
      # return it. A cursor on ``seq`` could not: the edit happens below any
      # poller's high-water mark, so the UI would render the superseded verdict
      # until something forced a full refetch.
      local carried
      carried=$( (smoke_curl -s \
        "$BASE/api/v1/tasks/$task_id/messages?since_change_seq=$((want_cursor - 1))" || echo "") \
        | python3 -c "
import sys, json
want = int(sys.argv[1])
rows = json.load(sys.stdin).get('messages') or []
print('yes' if any(m.get('id') == want for m in rows) else 'no')
" "$want_id" 2>/dev/null || echo "error")
      if [ "$carried" = "yes" ]; then
        c green "  PASS  a row rewritten in place is carried by the delta read"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  an in-place row edit is invisible to the delta read ($carried)"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - change_seq does not track in-place edits"
      fi
    fi
  else
    warn "the fake agent did not supersede a terminal" \
      "in-place edits are UNVERIFIED in this run"
  fi
  return 0
}

_transcript_recovery_brief() {
  local agent_log="$1"
  # 5. Council composed a recovery brief and put it on the wire. The agent-side
  #    half — that run_prompt splices it into the retry — is proven against a
  #    real vendor process in tests/unit/test_council_agent/
  #    test_run_prompt_real_runner.py; the fake agent REPLACES council-agent, so
  #    it cannot run that branch and this leg must not pretend otherwise.
  if grep -q "run_prompt brief: chars=" "$agent_log" 2>/dev/null; then
    if grep -q "run_prompt brief: chars=[1-9]" "$agent_log" 2>/dev/null; then
      c green "  PASS  a resumed turn carries a recovery brief"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  every dispatched turn carried an EMPTY recovery brief"
      c red "        $(grep -m2 'run_prompt brief' "$agent_log" || true)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - session_recovery_brief never reaches the agent"
    fi
  else
    warn "no run_prompt reached the fake agent with a brief line" \
      "recovery-brief delivery is UNVERIFIED in this run"
  fi
  return 0
}
