#!/usr/bin/env bash
# Gate leg 16x — a hook keeps what it remembers under the root it is given, and a Stop after an edit
# still asks the stand for the batch analysis.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL counters
# this file increments.
#
# ## What this exists to catch
#
# ADR-123 moved everything the hooks keep per PROJECT — the name cache, the list of files changed
# since the last batch, the batch debounce, the reanalyze dedup — from literal /tmp paths into the
# state root, and made the hook log and a detached curl's side logs follow AI_COUNCIL_HOOK_LOG_FILE.
# Two hooks meet on one of those places across a Stop — both on the hook program since HK-3.1: the
# reanalyze hook writes the changed-file list on every Write/Edit, the finish-analysis hook reads it on
# Stop and asks the stand for the L4-L10 batch. If
# the two ever name the list differently, every Stop sends nothing — and nothing says so: the hook
# logs "no changed files", which is also what an idle session logs.
#
# So the leg drives the REAL hooks under a root of its own, against the stand, and reads the verdict
# from whoever acts on it: the stand's own answer to the batch, the job that answer names, and the
# directories themselves — never the hook's own log, which can only ever say "sent". The answer is
# recorded by the hook's detached request in its side log (`hook_side_log finish-analysis`): the
# stand's words, captured where the hook cannot edit them.
#
# The first live run (2026-09-22) was red on the real product, and the leg was wrong twice. It
# expected a job, while the stand's gateway had received the batch and IGNORED it — hook batches run
# only when AI_COUNCIL_AUTO_REANALYSIS_ENABLED is on, and it ships off
# (knowledge/decision/376292662d694e408073d4879baaf7af). And it named a cause it had not established
# ("the reader did not see the list"). The stub the offline test used had never been measured
# against the gateway. So: the verdict is the stand's answer, a switched-off stand is a declared
# UNVERIFIED rather than a failure, and a missing answer is read against the list itself — a list
# that still names the file was never read by the Stop.
#
# ## Markers
#
#   hook-state[changed-list-under-its-root]    the edit's path is in the list, under the given root
#   hook-state[batch-reaches-the-stand]        the Stop's batch reached the stand: the job the stand
#                                              started COMPLETED — or, on a stand that runs no hook
#                                              batch, the stand answered it "ignored" and completion
#                                              is declared UNVERIFIED
#   hook-state[nothing-outside-its-root]       no per-project file of this project appeared in /tmp or
#                                              under the machine's own state root
#   hook-state[log-where-it-is-told]           the hooks logged where they were told, and not one line
#                                              of this session reached the shared log
#   hook-state[shared-state-is-not-a-session]  a SessionEnd naming the per-project directory as its
#                                              session deleted nothing
#   hook-state[probe-stays-in-its-root]        the channel probe armed under one root stays silent
#                                              under another
#
# Each cell carries a control that goes the other way — a Stop with nothing listed sends nothing, an
# ordinary session IS purged, the probe DOES fire under its own root — because "nothing happened" is
# also what a hook that does nothing would answer.
#
# ## Seen red
#
# One mutation per marker, and two more on the batch cell (a path the stand does not serve; an answer
# no longer recorded), on a COPY of the hooks against a stub stand whose bodies are held to the
# gateway route's own source: tests/unit/test_release_gate/test_the_hook_state_leg_sees_its_own_defect.py.
# The installed hooks are the repository's own files (a symlink), so a mutation is never applied to
# them.
#
# ## What it cannot see
#
# A per-project file written somewhere other than /tmp and the machine's state root is not looked
# for — test_every_hook_keeps_its_state_under_one_root.py refuses such a literal in the source
# instead. A gate aimed at a remote install runs THIS checkout's hooks against it, which is the
# point: the hooks ship from this tree. On a stand whose auto-reanalysis switch is off — every stand
# built from the shipped compose — the batch's completion is not seen at all; the WARN says so.
#
# Returns 0 ALWAYS: this file runs under the smoke's `set -euo pipefail`, so a non-zero status here
# would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

# One hook run under the leg's own places; the hook's stdout lands in $out.
_hook_state_run() {
  local hooks="$1" hook="$2" root="$3" log="$4" tree="$5" token="$6" project="$7" payload="$8" out="$9"
  CLAUDE_PROJECT_DIR="$tree" \
  AI_COUNCIL_PROJECT_NAME="$project" \
  AI_COUNCIL_TOKEN="$token" \
  AI_COUNCIL_API_TOKEN="$token" \
  AI_COUNCIL_URL="${BASE:-}" \
  AI_COUNCIL_TELEMETRY_ENABLED=false \
  AI_COUNCIL_STATE_ROOT="$root" \
  AI_COUNCIL_HOOK_LOG_FILE="$log" \
  AI_COUNCIL_HOOK_LOG=1 \
  AI_COUNCIL_SESSION_MARKER_DIR="$root.markers" \
    _hook_state_exec "$hooks" "$hook" <<<"$payload" > "$out" 2>"$out.err" || true
  return 0
}

# A package script with bash, or — when `hook_state_program` names the hook program — that program's
# hook of the same name.
_hook_state_exec() {
  if [ -n "${hook_state_program:-}" ]; then
    timeout 60 "$hook_state_program" --agent claude-code "$2"
  else
    timeout 60 bash "$1/$2"
  fi
}

# A hook of the program, run the way _hook_state_run runs a script.
_hook_state_run_program() {
  local program="$1" hook="$2"
  shift 2
  hook_state_program="$program" _hook_state_run "" "$hook" "$@"
}

# Which project the leg's tree is, recorded where the hooks look first, under the leg's own root.
# Resolving a directory is mcp-server's business (`/mcp/hooks/project`, HK-1.2) and not what this leg
# verifies; asked over the network, a gate aimed at a remote install would need SMOKE_MCP_URL for a
# question that has nothing to do with where state lives.
_hook_state_know_project() {
  local program="$1" root="$2" tree="$3" project="$4" file
  file="$(_hook_state_path "$program" "$root" project-resolution "$tree" "$project")"
  if [ -n "$file" ]; then
    printf '%s' "$project" > "$file" 2>/dev/null || true
  fi
  return 0
}

# Where the hook program keeps something under a given root (`council-hooks place …`) — asked of the
# program that writes there, never spelt here.
_hook_state_path() {
  local program="$1" root="$2"
  shift 2
  AI_COUNCIL_STATE_ROOT="$root" "$program" place "$@" 2>/dev/null || echo ""
}

# Where a hook's DETACHED child records what the stand answered — asked of the hook program under the
# log the leg gave the hooks, never spelt here.
_hook_state_side_log() {
  local program="$1" log="$2" name="$3"
  AI_COUNCIL_HOOK_LOG_FILE="$log" "$program" place side-log "$name" 2>/dev/null || echo ""
}

# How many lines a file has (0 when it does not exist). Asked before it is opened: a `< file` that
# fails reports on the leg's stderr before any `2>/dev/null` after it has taken effect.
_hook_state_lines() {
  local n=0
  if [ -f "$1" ]; then
    n=$(wc -l < "$1" 2>/dev/null || echo 0)
  fi
  printf '%s' "${n// /}"
}

# Wait for the first line after line $skip that names $project_id; prints it, or nothing when the
# budget ran out. The detached request lands on its own clock, so the file is polled, not read once.
_hook_state_answer() {
  local file="$1" skip="$2" project_id="$3" budget="$4" deadline line n
  deadline=$(( $(date +%s) + budget ))
  while : ; do
    n=0
    if [ -f "$file" ]; then
      while IFS= read -r line || [ -n "$line" ]; do
        n=$((n + 1))
        if [ "$n" -gt "$skip" ]; then
          case "$line" in
            *" project=$project_id "*) printf '%s' "$line"; return 0 ;;
          esac
        fi
      done < "$file"
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
      return 0
    fi
    sleep 1
  done
}

# Poll one job to a terminal state. Prints `<status> <error>`; `TIMEOUT` when the budget ran out.
_hook_state_job_outcome() {
  local job="$1" budget="$2" deadline body status error
  deadline=$(( $(date +%s) + budget ))
  while : ; do
    body=$(smoke_curl -s "$BASE/api/v1/analysis/$job" || echo "")
    status=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("status",""))' \
      <<<"$body" 2>/dev/null || echo "")
    case "$status" in
      COMPLETED|FAILED|CANCELLED)
        error=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("error_message") or "")' \
          <<<"$body" 2>/dev/null || echo "")
        printf '%s %s' "$status" "$error"
        return 0 ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      printf 'TIMEOUT last=%s' "${status:-unreadable}"
      return 0
    fi
    sleep 3
  done
}

hook_state_leg() {
  local project_id="$1"
  local repo_root hooks outside shared_log budget quiet token
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  hooks="${SMOKE_HOOK_STATE_HOOKS:-$repo_root/scripts/hooks/ai-council-conventions}"
  outside="${SMOKE_HOOK_STATE_OUTSIDE:-/tmp}"
  shared_log="${SMOKE_HOOK_STATE_SHARED_LOG:-}"
  budget="${SMOKE_HOOK_STATE_BUDGET:-300}"
  quiet="${SMOKE_HOOK_STATE_QUIET:-8}"
  local appear="${SMOKE_HOOK_STATE_APPEAR:-60}"
  if [ -z "$project_id" ]; then
    warn "hook-state leg skipped" \
      "no analysed project in this run — where the hooks keep their state was NOT verified"
    return 0
  fi
  # The detached Stop request cannot refresh the smoke driver's token.
  if ! smoke_reauth || [ -z "${TOKEN:-}" ]; then
    c red "  FAIL  hook-state[batch-reaches-the-stand] could not renew the smoke session before handing it to the hook"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[batch-reaches-the-stand]: could not renew the smoke session before handing it to the hook"
    return 0
  fi
  token="$TOKEN"

  local tmp root other log tree session rel started
  tmp="$(mktemp -d)"
  root="$tmp/root"
  other="$tmp/other-root"
  log="$tmp/logs/hooks.log"
  tree="$tmp/tree"
  mkdir -p "$tree"
  session="smoke-hook-state-$(date +%s)-$$"
  # A file the analysed project has, so the stand's batch is about something real. The tree the hooks
  # stand in is NOT a git checkout: `git diff` cannot then feed the batch, and the list is its only
  # source — which is what makes the batch cell say anything about the list.
  rel="${SMOKE_HOOK_STATE_FILE:-inventory/models.py}"
  started="$tmp/started"
  touch "$started"

  # The reanalyze and finish-analysis hooks are the program's, and it is also what names the places
  # they write; none to run them with is a FAIL, said once, and every run below then finds nothing.
  local program
  program="$(smoke_hook_program "$hooks" "$repo_root")"
  if [ -z "$program" ]; then
    c red "  FAIL  hook-state[changed-list-under-its-root] no hook program to run the reanalyze and finish-analysis hooks with (SMOKE_HOOK_PROGRAM, an install beside $hooks, or cargo to build council-hooks/)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[changed-list-under-its-root]: no hook program to run the reanalyze and finish-analysis hooks with"
  fi
  program="${program:-/nonexistent/council-hooks}"
  _hook_state_know_project "$program" "$root" "$tree" "$project_id"

  # The machine's own log, the one live sessions write: the program names it (it lies in the hooks
  # root since HK-D17). Unnamed, cell 4 has nothing to look into and says so instead of passing.
  if [ -z "$shared_log" ]; then
    shared_log="$(env -u AI_COUNCIL_HOOK_LOG_FILE "$program" place log 2>/dev/null)"
  fi

  # Where the finish-analysis hook's detached request records the stand's answer: one line per request,
  # `<time> project=<id> curl=<exit> <body> HTTP <code>`. That line is the STAND's word — the hook's
  # own log can only say "sent".
  local answers
  answers="$(_hook_state_side_log "$program" "$log" finish-analysis)"

  # ---- control: a Stop with nothing listed sends nothing ---------------------------------------
  local lines attributable=1 idle
  lines="$(_hook_state_lines "$answers")"
  _hook_state_run_program "$program" finish-analysis "$root" "$log" "$tree" "$token" "$project_id" \
    "{\"hook_event_name\":\"Stop\",\"session_id\":\"$session-idle\"}" "$tmp/idle.out"
  idle="$(_hook_state_answer "$answers" "$lines" "$project_id" "$quiet")"
  if [ -n "$idle" ]; then
    attributable=0
    warn "hook-state: a Stop with NOTHING listed sent a batch" \
      "an answer cannot then be attributed to the list, so the batch cell is UNVERIFIED — the stand answered: $idle"
  fi

  # ---- cell 1: the edit's path lands in the list, under the given root ------------------------
  local list listed=0
  _hook_state_run_program "$program" reanalyze "$root" "$log" "$tree" "$token" "$project_id" \
    "{\"hook_event_name\":\"PostToolUse\",\"session_id\":\"$session\",\"tool_name\":\"Edit\",\"cwd\":\"$tree\",\"tool_input\":{\"file_path\":\"$tree/$rel\"}}" \
    "$tmp/edit.out"
  list="$(_hook_state_path "$program" "$root" project-changed "$project_id")"
  if [ -n "$list" ] && [ "${list#"$root"/}" != "$list" ] && grep -qxF "$rel" "$list" 2>/dev/null; then
    listed=1
    c green "  PASS  hook-state[changed-list-under-its-root] $rel is listed in $list"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  hook-state[changed-list-under-its-root] after an Edit of $rel the list under $root does not name it (asked the hook program: ${list:-no path})"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[changed-list-under-its-root]: after an Edit of $rel the list under $root does not name it (asked the hook program: ${list:-no path})"
  fi

  # ---- cell 2: the Stop sends the batch, and the stand's own answer is the verdict ------------
  # A job id: the stand started the batch, and the job must COMPLETE. "ignored" with the gateway's
  # "auto-reanalysis disabled": the batch REACHED the stand, which runs no hook batch while its switch
  # is off — the shipped default (knowledge/decision/376292662d694e408073d4879baaf7af) — so whether
  # it would complete is declared UNVERIFIED rather than failed. Anything else is the stand's refusal,
  # printed as it gave it. No answer at all is read against the list itself: a list that still names
  # the file was never read by the Stop, which is the defect this cell exists for.
  local answer rc code job message outcome why=""
  lines="$(_hook_state_lines "$answers")"
  _hook_state_run_program "$program" finish-analysis "$root" "$log" "$tree" "$token" "$project_id" \
    "{\"hook_event_name\":\"Stop\",\"session_id\":\"$session\"}" "$tmp/stop.out"
  answer="$(_hook_state_answer "$answers" "$lines" "$project_id" "$appear")"
  rc=""; code=""; job=""; message=""
  if [[ $answer =~ curl=([0-9]+) ]]; then rc="${BASH_REMATCH[1]}"; fi
  if [[ $answer =~ HTTP\ ([0-9]{3}) ]]; then code="${BASH_REMATCH[1]}"; fi
  if [[ $answer =~ \"job_id\":\ ?\"([^\"]*)\" ]]; then job="${BASH_REMATCH[1]}"; fi
  if [[ $answer =~ \"message\":\ ?\"([^\"]*)\" ]]; then message="${BASH_REMATCH[1]}"; fi

  if [ "$attributable" = "0" ]; then
    : # declared above: the control failed, so an answer here proves nothing about the list
  elif [ -z "$answer" ]; then
    if [ -n "$list" ] && grep -qxF "$rel" "$list" 2>/dev/null; then
      why="the list under the root still names $rel: the Stop did not read the list the Edit wrote"
    elif [ "$listed" = "0" ]; then
      why="there was no list under the root to read (see hook-state[changed-list-under-its-root])"
    else
      why="the Stop emptied the list, but no answer from the stand was recorded in $answers"
    fi
    c red "  FAIL  hook-state[batch-reaches-the-stand] no batch reached the stand within ${appear} s — $why"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[batch-reaches-the-stand]: no batch reached the stand within ${appear} s — $why"
  elif [ "$rc" != "0" ] || [ "${code:0:1}" != "2" ]; then
    c red "  FAIL  hook-state[batch-reaches-the-stand] the stand did not take the batch (curl exit ${rc:-?}, HTTP ${code:-none}): ${answer:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[batch-reaches-the-stand]: the stand did not take the batch (curl exit ${rc:-?}, HTTP ${code:-none})"
  elif [ -n "$job" ]; then
    outcome="$(_hook_state_job_outcome "$job" "$budget")"
    if [ "${outcome%% *}" = "COMPLETED" ]; then
      c green "  PASS  hook-state[batch-reaches-the-stand] the Stop's batch ran as job $job and COMPLETED"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  hook-state[batch-reaches-the-stand] the Stop's batch (job $job) did not complete: $outcome"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - hook-state[batch-reaches-the-stand]: job $job did not complete: $outcome"
    fi
  elif [ "$message" = "auto-reanalysis disabled" ]; then
    c green "  PASS  hook-state[batch-reaches-the-stand] the Stop's batch reached the stand, which answered HTTP $code: ignored ($message)"
    PASS=$((PASS + 1))
    warn "hook-state: this stand runs no hook batch (auto-reanalysis disabled)" \
      "AI_COUNCIL_AUTO_REANALYSIS_ENABLED is off — the shipped default — so whether a Stop's batch COMPLETES is UNVERIFIED here"
  else
    c red "  FAIL  hook-state[batch-reaches-the-stand] the stand answered the batch without starting it: ${answer:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[batch-reaches-the-stand]: the stand answered the batch without starting it (${message:-no message})"
  fi

  # ---- cell 3: nothing of this project landed outside the root ---------------------------------
  local machine_root strays
  machine_root="$(env -u AI_COUNCIL_STATE_ROOT "$program" place state-root 2>/dev/null || echo "")"
  strays="$( {
    find "$outside" -maxdepth 1 -newer "$started" \
      -name ".ai-council-*${project_id}*" -print
    find "$outside/.ai-council-reanalyze-seen" -newer "$started" -type f -print
    if [ -n "$machine_root" ]; then
      find "$machine_root/_projects" -maxdepth 1 -newer "$started" \
        -name "*${project_id}*" -print
    fi
  } 2>/dev/null | tr '\n' ' ' || true)"
  if [ -z "$strays" ]; then
    c green "  PASS  hook-state[nothing-outside-its-root] no per-project file of $project_id appeared in $outside or under ${machine_root:-the machine root}"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  hook-state[nothing-outside-its-root] the hooks wrote outside the root they were given: $strays"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[nothing-outside-its-root]: the hooks wrote outside the root they were given: $strays"
  fi

  # ---- cell 4: the log is where it was told, and only there ------------------------------------
  if [ -z "$shared_log" ]; then
    c red "  FAIL  hook-state[log-where-it-is-told] the hook program named no log of this machine to compare against"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[log-where-it-is-told]: the hook program named no log of this machine to compare against"
  elif [ -s "$log" ] && grep -q '\[reanalyze:' "$log" 2>/dev/null && grep -q '\[finish-analysis:' "$log" 2>/dev/null; then
    if grep -qF "$session" "$shared_log" "$shared_log.1" 2>/dev/null; then
      c red "  FAIL  hook-state[log-where-it-is-told] lines of session $session reached the shared log $shared_log"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - hook-state[log-where-it-is-told]: lines of session $session reached the shared log $shared_log"
    else
      c green "  PASS  hook-state[log-where-it-is-told] both hooks logged into $log, and $shared_log has none of this session"
      PASS=$((PASS + 1))
    fi
  else
    c red "  FAIL  hook-state[log-where-it-is-told] the hooks wrote nothing into the log they were given ($log)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[log-where-it-is-told]: the hooks wrote nothing into the log they were given ($log)"
  fi

  # ---- cell 5: a session cannot name the per-project directory ---------------------------------
  local ordinary shared before_count after_count
  ordinary="$(_hook_state_path "$program" "$root" session "$session-ordinary")"
  _hook_state_run_program "$program" cleanup-dedup "$root" "$log" "$tree" "$token" "$project_id" \
    "{\"hook_event_name\":\"SessionEnd\",\"session_id\":\"$session-ordinary\"}" "$tmp/end-ordinary.out"
  shared="$(_hook_state_path "$program" "$root" project-state)"
  if [ -z "$ordinary" ] || [ -d "$ordinary" ]; then
    warn "hook-state: SessionEnd did not purge an ordinary session" \
      "the purge this cell bounds did not run, so shared-state-is-not-a-session is UNVERIFIED (${ordinary:-no path})"
  else
    before_count=$(find "$shared" -mindepth 1 2>/dev/null | wc -l | tr -d ' ' || echo 0)
    _hook_state_run_program "$program" cleanup-dedup "$root" "$log" "$tree" "$token" "$project_id" \
      "{\"hook_event_name\":\"SessionEnd\",\"session_id\":\"${shared##*/}\"}" "$tmp/end-shared.out"
    after_count=$(find "$shared" -mindepth 1 2>/dev/null | wc -l | tr -d ' ' || echo 0)
    if [ -d "$shared" ] && [ "$after_count" = "$before_count" ] && [ "$before_count" != "0" ]; then
      c green "  PASS  hook-state[shared-state-is-not-a-session] a SessionEnd named ${shared##*/} left its $before_count entries alone"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  hook-state[shared-state-is-not-a-session] a SessionEnd naming ${shared##*/} as its session changed it: $before_count entries before, ${after_count:-none} after"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - hook-state[shared-state-is-not-a-session]: a SessionEnd naming ${shared##*/} as its session changed it: $before_count entries before, ${after_count:-none} after"
    fi
  fi

  # ---- cell 6: the probe armed under one root stays in it --------------------------------------
  local sentinel
  # The probe is the program's (HK-3.2): its sentinel is asked of the program under the leg's root.
  sentinel="$(AI_COUNCIL_STATE_ROOT="$root" "$program" --agent claude-code channel-probe --sentinel 2>/dev/null || echo "")"
  if [ -z "$sentinel" ]; then
    c red "  FAIL  hook-state[probe-stays-in-its-root] the hook program named no sentinel for the channel probe"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - hook-state[probe-stays-in-its-root]: the hook program named no sentinel for the channel probe"
  else
    mkdir -p "${sentinel%/*}" 2>/dev/null || true
    echo "allow 2000" > "$sentinel" 2>/dev/null || true
    _hook_state_run_program "$program" channel-probe "$root" "$log" "$tree" "$token" "$project_id" \
      "{\"hook_event_name\":\"PreToolUse\",\"session_id\":\"$session-probe-own\",\"tool_name\":\"Read\"}" "$tmp/probe-own.out"
    _hook_state_run_program "$program" channel-probe "$other" "$log" "$tree" "$token" "$project_id" \
      "{\"hook_event_name\":\"PreToolUse\",\"session_id\":\"$session-probe-other\",\"tool_name\":\"Read\"}" "$tmp/probe-other.out"
    rm -f "$sentinel" 2>/dev/null || true
    if ! grep -q 'AICPROBE BEGIN' "$tmp/probe-own.out" 2>/dev/null; then
      warn "hook-state: the probe did not fire under the root that armed it" \
        "the control failed, so probe-stays-in-its-root is UNVERIFIED — $(head -c 160 "$tmp/probe-own.out.err" 2>/dev/null)"
    elif [ -s "$tmp/probe-other.out" ]; then
      c red "  FAIL  hook-state[probe-stays-in-its-root] a probe armed under one root fired under another"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - hook-state[probe-stays-in-its-root]: a probe armed under one root fired under another"
    else
      c green "  PASS  hook-state[probe-stays-in-its-root] armed under one root, it fired there and stayed silent under another"
      PASS=$((PASS + 1))
    fi
  fi

  rm -rf "$tmp" 2>/dev/null || true
  return 0
}
