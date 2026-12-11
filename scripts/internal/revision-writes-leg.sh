#!/usr/bin/env bash
# Section 16zzq — an edit of an entry is a text on the writer's own line: it is not seen by the default
# branch until that line is merged, a line cut before an edit on the default branch keeps the text it
# was cut under, and a merge brings the branch's text to the default line (program BR, stage BR-4;
# ADR-233 scenarios 2 and 3).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## The history it builds — in a repository of its own
#
#   main         A ── B ──────── Mt ── Mo   B is committed after the first pass; Mt merges smoke/topic,
#   smoke/cut    cut from A                  Mo merges smoke/other
#   smoke/topic  cut from A                  its own commit; merged into main first
#   smoke/other  cut from A                  its own commit; merged into main last
#
# Pass 1 observes main at A. An entry is written on main over a clean tree at A; pass 2 puts its text at
# the observation holding A. B is committed, pass 3 observes it, and the entry is edited on main over a
# clean tree at B — the edit keeps the text before it as a revision of main's line, so a line cut under
# A still reads what A held. An edit from smoke/topic over a clean tree at its own commit writes a text
# of its own line: main is not given it. Merging smoke/topic into main and passing again gives it to
# main.
#
# The writer states its tree the way the `knowledge-tree` hook does after an agent's write
# (`POST …/knowledge-tree`, R-KR-55) — on the address the write's answer named (`<entry>@<n>` for a
# revision). Without that reading a text gets its point only ten minutes after the write
# (`anchor_points.NO_READING_GRACE`). Commits are dated 2020 (`smoke_dated_git`); the project is not
# analysed.
#
# ## Markers
#
#   revision-writes[cut-sees-prior-text]   a reader on smoke/cut is given the text the entry held at A,
#                                          while a reader on main is given the text edited at B (the
#                                          control: a product that keeps no prior text fails here)
#   revision-writes[branch-edit-unseen]    an edit written from smoke/topic is read on smoke/topic and
#                                          NOT on main, whose reader keeps its own text
#   revision-writes[merged-seen]           after smoke/topic is merged into main and a pass observes it,
#                                          main's reader is given the branch's text
#   revision-writes[conflict-pair]         two branches edit one entry differently, both merged into main:
#                                          the reader on main is given the later branch's text and told its
#                                          rival's id; the sweep raises a review request with the reason
#                                          `revision_conflict` about the entry (ADR-233 scenario 4)
#   revision-writes[vector-unseen]         a vector search for the branch's text is handed to a reader on the
#                                          branch and NOT to a reader on another line, on `/semantic-search`
#                                          and on `/knowledge-similar` (ADR-233 invariant 5, AF-370)
#
# ## TO SEE IT RED
#
#   SMOKE_REVISION_WRITES_FROM=main   the branch edit states main's line, so a product that is right
#                                     puts it on main: main reads the branch's text and
#                                     branch-edit-unseen FAILS. merged-seen is judged after it, and with
#                                     main already holding the text it says it cannot be judged. The
#                                     product is untouched; only the line the writer is entitled to
#                                     judge by is changed.
#
# Offline, each marker is reddened by its own product mutation in
# tests/unit/test_release_gate/test_the_revision_writes_leg_sees_an_edit_outside_its_line.py.
#
# ## Switches
#
#   SMOKE_REVISION_WRITES_LEG=0          the leg is a declared skip
#   SMOKE_REVISION_WRITES_HOST_PATH      an EMPTY directory under the install's /projects on the host,
#   SMOKE_REVISION_WRITES_REPO_PATH      and the same directory as the stand sees it — both set by
#   SMOKE_REVISION_WRITES_BUDGET         `prepare_revision_writes_fixture` in scripts/run-tests.sh
#                                        (seconds for each branch pass, default 300)
#   SMOKE_REVISION_WRITES_SWEEP_BUDGET   seconds to wait for the knowledge-review sweep the conflict
#                                        marker triggers (default 600); SMOKE_REVISION_WRITES_POLL is
#                                        the seconds between looks at it (default 5)
#
# ## What it does NOT do
#
# It reads by address and by the listing on one line; the other readers take the same selection
# (`revision_select.SELECTED_TEXT`), which
# tests/unit/test_graph_service/test_every_reader_of_an_entry_s_text_takes_the_selection.py holds. The
# pair is judged as the review queue counts it (the health page's `raised_by_reason`), not by reading the
# request's own row. `/query` is not searched: the LLM chat is cut by design and hands back no knowledge
# body, so a promise about its text cannot be judged there.

# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"
# shellcheck source=scripts/internal/smoke-branch-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-branch-lib.sh"

REVISION_WRITES_CUT="smoke/cut"
REVISION_WRITES_TOPIC="smoke/topic"
REVISION_WRITES_OTHER="smoke/other"

#: The hourly knowledge-review sweep and its workflow, as `orchestrator_service.main` registers them —
#: the road that raises a conflict's review pair (BR-4.8b); there is no route that runs it on demand.
RW_SWEEP_SCHEDULE="claim-review-sweep"
RW_SWEEP_WORKFLOW="ClaimReviewSweepWorkflow"

_rw_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

_rw_commit() {
  printf 'def %s():\n    return %s\n' "${2%.py}" "\"$2\"" > "$1/$2"
  smoke_dated_git "$1" add "$2"
  smoke_dated_git "$1" commit -q -m "$2"
}

# `_rw_step <host> <what>` — one change to the history, run inside a subshell that sets -e:
# `build` (main at A, all three branches cut from it), `advance` (B on main), `merge` (smoke/topic into
# main), `merge-other` (smoke/other into main).
_rw_step() {
  case "$2" in
    build)
      git -c init.defaultBranch=main init -q "$1"
      _rw_commit "$1" rw_base.py
      smoke_dated_git "$1" checkout -q -b "$REVISION_WRITES_CUT" main
      _rw_commit "$1" rw_cut.py
      smoke_dated_git "$1" checkout -q -b "$REVISION_WRITES_TOPIC" main
      _rw_commit "$1" rw_topic.py
      smoke_dated_git "$1" checkout -q -b "$REVISION_WRITES_OTHER" main
      _rw_commit "$1" rw_other.py
      smoke_dated_git "$1" checkout -q main ;;
    advance)
      _rw_commit "$1" rw_late.py ;;
    merge)
      smoke_dated_git "$1" merge -q --no-ff -m "merge $REVISION_WRITES_TOPIC" "$REVISION_WRITES_TOPIC" ;;
    merge-other)
      smoke_dated_git "$1" merge -q --no-ff -m "merge $REVISION_WRITES_OTHER" "$REVISION_WRITES_OTHER" ;;
  esac
}

# `_rw_history <host> <what>` — `_rw_step` run plainly, never as a condition: bash suspends `set -e`
# inside one, and a history changed halfway would then read as changed. "" when it went through.
_rw_history() {
  local out verdict had_errexit=0
  case $- in *e*) had_errexit=1 ;; esac
  set +e
  out=$( ( set -e; _rw_step "$1" "$2" ) 2>&1 )
  verdict=$?
  if [ "$had_errexit" = "1" ]; then set -e; fi
  [ "$verdict" = "0" ] || printf 'the %s step failed (exit %s): %s' "$2" "$verdict" "${out:0:200}"
}

# `_rw_reading <project> <address> <tree head>` — the writer's tree as the `knowledge-tree` hook reports
# it: read, clean, standing on <tree head>. The answer's status.
_rw_reading() {
  local body out
  body=$(python3 -c '
import json, sys
print(json.dumps({"fqns": [sys.argv[1]], "tree": {"state": "read", "head": sys.argv[2], "dirty": []}}))' "$2" "$3")
  out=$(smoke_send POST "$BASE/api/v1/projects/$1/knowledge-tree" "$body")
  printf '%s' "${out##*$'\n'}"
}

# `_rw_write <project> <repo> <title> <content> <tree head>` — an entry on main, then the tree it was
# written from. Prints the fqn, or "" when either call was refused.
_rw_write() {
  local body out fqn
  body=$(python3 -c '
import json, sys
print(json.dumps({"type": "note", "title": sys.argv[1], "tags": ["smoke"], "content": sys.argv[2],
                  "anchors": [{"repo_id": sys.argv[3], "branch": "main"}]}))' "$3" "$4" "$2")
  out=$(smoke_send POST "$BASE/api/v1/projects/$1/knowledge?branch=main&repo_id=$2" "$body")
  fqn=$(printf '%s' "${out%$'\n'*}" | smoke_json "d.get('fqn') or ''")
  [ -n "$fqn" ] || return 0
  [ "$(_rw_reading "$1" "$fqn" "$5")" = "200" ] && printf '%s' "$fqn"
  return 0
}

# `_rw_edit <project> <repo> <line> <fqn> <content> <tree head>` — an edit from <line>, then the tree it
# was written from — on the address the answer named, which is the entry's own for a head that took the
# edit and `<entry>@<n>` for a revision of the writer's line. Prints "<status> <address>".
_rw_edit() {
  local body out code address
  body=$(python3 -c 'import json, sys; print(json.dumps({"content": sys.argv[1]}))' "$5")
  out=$(smoke_send PUT "$BASE/api/v1/projects/$1/knowledge/$4?branch=$3&repo_id=$2" "$body")
  code="${out##*$'\n'}"
  address=$(printf '%s' "${out%$'\n'*}" | smoke_json "d.get('revision') or '$4'")
  [ -n "$address" ] || address="$4"
  [ "$code" = "200" ] && _rw_reading "$1" "$address" "$6" >/dev/null
  printf '%s %s' "$code" "$address"
  return 0
}

# `_rw_text <project> <repo> <line> <fqn>` — the text a reader on <line> is given, then a tab and the
# address it was read at.
_rw_text() {
  smoke_curl -s "$BASE/api/v1/projects/$1/knowledge/$4?branch=$3&repo_id=$2" 2>/dev/null \
    | smoke_json "'%s\t%s' % (d.get('content') or '', d.get('revision') or '')"
}

# `_rw_conflict <project> <repo> <line> <fqn>` — the rival text a reader on <line> is told about, as the
# address its read names (`<entry>@<n>` / `<entry>@head`); "" when the read names none.
_rw_conflict() {
  smoke_curl -s "$BASE/api/v1/projects/$1/knowledge/$4?branch=$3&repo_id=$2" 2>/dev/null \
    | smoke_json "d.get('revision_conflict') or ''"
}

# `_rw_vector <project> <repo> <line> <route> <query> <fqn> [extra query]` — the texts of <fqn> that <route>
# (`semantic-search` / `knowledge-similar`) handed a reader on <line> for a search of <query>, as the addresses
# they were read at (`head` for the entry's own text), space-separated; "none" when no text of <fqn> came back.
# An index hands a point per TEXT (ADR-233, BR-D7), so a reader that gets one text must not be handed another.
_rw_vector() {
  local q
  q=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$5" 2>/dev/null) || return 0
  smoke_curl -s "$BASE/api/v1/projects/$1/$4?q=$q&limit=20&branch=$3&repo_id=$2${7:-}" 2>/dev/null \
    | smoke_json "' '.join((r.get('metadata') or {}).get('revision') or 'head'
                           for r in (d.get('results') or []) if (r.get('fqn') or '') == '$6') or 'none'"
}


# project, as the health page counts them inside its window; "" when the page carries no row for the
# project — a project no sweep has reached yet has no row, so nothing has been raised on it — and "?" is
# not used: an unreadable page answers "" too, which the marker reads as a red (it is asked to name a
# count AFTER the sweep, when a swept project must have a row). The page is the road the count has a
# reader on (KC-2.20); the request's own row is not read.
_rw_raised() {
  smoke_curl -s "$BASE/api/v1/admin/knowledge-review" 2>/dev/null | smoke_json "
next((int(((p.get('raised_by_reason') or {}).get('revision_conflict') or 0))
      for p in ((d or {}).get('projects') or []) if p.get('project_id') == '$1'), '')"
}

# `_rw_temporal <args…>` — the stack's own temporal CLI, from inside its container, the way 16zg asks it.
# Sets RW_TEMPORAL_RC (127: there is no CLI to ask, and RW_TEMPORAL_SAID says why) and RW_TEMPORAL_SAID.
_rw_temporal() {
  local cid="" ip=""
  local -a cids=() ips=()
  RW_TEMPORAL_RC=127
  RW_TEMPORAL_SAID=""
  if ! command -v docker >/dev/null 2>&1; then
    RW_TEMPORAL_SAID="no docker on this host"
    return 0
  fi
  mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=temporal" 2>/dev/null || true)
  cid="${cids[0]:-}"
  if [ -z "$cid" ]; then
    RW_TEMPORAL_SAID="no temporal container of this stack"
    return 0
  fi
  # 127.0.0.1 is refused inside that container; the CLI must dial the container's own address.
  read -r -a ips <<<"$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$cid" 2>/dev/null || true)"
  ip="${ips[0]:-}"
  if [ -z "$ip" ]; then
    RW_TEMPORAL_SAID="the temporal container has no address"
    return 0
  fi
  RW_TEMPORAL_SAID=$(docker exec "$cid" temporal --address "$ip:7233" \
    --namespace "${SMOKE_TEMPORAL_NAMESPACE:-ai-council}" "$@" 2>&1) && RW_TEMPORAL_RC=0 || RW_TEMPORAL_RC=$?
  return 0
}

# `_rw_sweep` — triggers the hourly claim-review sweep and waits for a run that STARTED after the trigger
# to end. Prints "" when one ended, else why not. A run started earlier does not count: it may have swept
# the project before the two texts were merged.
_rw_sweep() {
  local since deadline state budget="${SMOKE_REVISION_WRITES_SWEEP_BUDGET:-600}"
  local poll="${SMOKE_REVISION_WRITES_POLL:-5}"
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  _rw_temporal schedule trigger --schedule-id "$RW_SWEEP_SCHEDULE" --overlap-policy BufferOne
  if [ "$RW_TEMPORAL_RC" != "0" ]; then
    printf 'temporal did not trigger %s: %s' "$RW_SWEEP_SCHEDULE" "${RW_TEMPORAL_SAID:0:200}"
    return 0
  fi
  deadline=$(( $(date +%s) + budget ))
  while :; do
    _rw_temporal workflow list -o json --limit 5 \
      --query "WorkflowType='$RW_SWEEP_WORKFLOW' AND StartTime >= '$since'"
    state=$(printf '%s' "$RW_TEMPORAL_SAID" | smoke_json "
print(','.join(str(r.get('status') or '') for r in (d if isinstance(d, list) else [])))")
    case "$state" in
      *COMPLETED*) return 0 ;;
      *FAILED*|*TERMINATED*|*CANCELED*|*TIMED_OUT*)
        printf 'the sweep started at %s ended %s' "$since" "$state"
        return 0 ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      printf 'the sweep started at %s is still %s after %s s' "$since" "${state:-unreadable}" "$budget"
      return 0
    fi
    sleep "$poll"
  done
}

# Never returns non-zero, like every leg here: under `set -euo pipefail` a leg that did would end
# the whole gate.
revision_writes_leg() {
  local host="${SMOKE_REVISION_WRITES_HOST_PATH:-}" path="${SMOKE_REVISION_WRITES_REPO_PATH:-}"
  local budget="${SMOKE_REVISION_WRITES_BUDGET:-300}" from="${SMOKE_REVISION_WRITES_FROM:-$REVISION_WRITES_TOPIC}"
  local prior_m="revision-writes[cut-sees-prior-text]" unseen_m="revision-writes[branch-edit-unseen]"
  local merged_m="revision-writes[merged-seen]" conflict_m="revision-writes[conflict-pair]"
  local vector_m="revision-writes[vector-unseen]"
  local failed tag name body project repo sha_a sha_b sha_topic sha_other fqn at_a at_b word topic_text
  local cut_read topic_read edited topic_addr other_text main_before_merge main_after verdict conflict
  local raised_before raised_after said cut_semantic topic_semantic cut_similar topic_similar topic_point
  if [ "${SMOKE_REVISION_WRITES_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  revision-writes leg (SMOKE_REVISION_WRITES_LEG=0) — that an edit is a text on its writer's line is NOT verified on this run"
    return 0
  fi
  echo "--- 16zzq. Branches: an edit of an entry is a text on the writer's own line ---"
  if [ -z "$host" ] || [ -z "$path" ]; then
    c yellow "  SKIP  $prior_m, $unseen_m, $merged_m, $vector_m — SMOKE_REVISION_WRITES_HOST_PATH is unset"
    c yellow "        no host-side /projects to build the leg's repository in; an edit on a branch was NOT checked"
    return 0
  fi
  if [ ! -d "$host" ] || [ -n "$(ls -A "$host" 2>/dev/null)" ]; then
    # Refused rather than cleared: a path from the environment that holds something may be anybody's.
    _rw_fail "$prior_m" "$host is not an empty directory, and the leg builds its history only in one it was handed empty"
    return 0
  fi
  if [ "$from" != "$REVISION_WRITES_TOPIC" ]; then
    c yellow "        the branch edit states $from (SMOKE_REVISION_WRITES_FROM) — $unseen_m must FAIL"
  fi

  failed=$(_rw_history "$host" build)
  if [ -n "$failed" ]; then
    _rw_fail "$prior_m" "the leg's repository could not be built: $failed"
    return 0
  fi
  sha_a=$(git -C "$host" rev-parse main 2>/dev/null || true)
  sha_topic=$(git -C "$host" rev-parse "$REVISION_WRITES_TOPIC" 2>/dev/null || true)
  sha_other=$(git -C "$host" rev-parse "$REVISION_WRITES_OTHER" 2>/dev/null || true)
  tag=$(date +%s)
  name="smoke-revision-writes-$tag"
  body=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$path\",\"language\":\"python\"}" 2>/dev/null || echo "")
  project=$(printf '%s' "$body" | smoke_json "d.get('id') or ''")
  if [ -z "$project" ]; then
    _rw_fail "$prior_m" "the leg's project could not be created: ${body:0:200}"
    return 0
  fi
  smoke_own_project "$project" "$name"

  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$prior_m" "the first branch pass: $verdict"
    return 0
  fi
  repo=$(smoke_curl -s "$BASE/api/v1/projects/$project/branches" 2>/dev/null \
    | smoke_json "next((b.get('repo_id') for b in d.get('branches', []) if b.get('name') == '$REVISION_WRITES_CUT'), '')")
  if [ -z "$repo" ]; then
    _rw_fail "$prior_m" "after a branch pass the project lists no $REVISION_WRITES_CUT to read on"
    return 0
  fi

  word="rw$tag"
  at_a="The entry as it stood at A ($word)."
  at_b="The entry as it was edited on main at B ($word)."
  topic_text="The entry as $REVISION_WRITES_TOPIC reads it ($word)."
  fqn=$(_rw_write "$project" "$repo" "smoke $word" "$at_a" "$sha_a")
  if [ -z "$fqn" ]; then
    _rw_fail "$prior_m" "an entry and its tree could not be written on main"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$prior_m" "the pass that places the entry at A: $verdict"
    return 0
  fi

  failed=$(_rw_history "$host" advance)
  if [ -n "$failed" ]; then
    _rw_fail "$prior_m" "main could not be moved on: $failed"
    return 0
  fi
  sha_b=$(git -C "$host" rev-parse main 2>/dev/null || true)
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$prior_m" "the pass that observes B: $verdict"
    return 0
  fi

  edited=$(_rw_edit "$project" "$repo" main "$fqn" "$at_b" "$sha_b")
  if [ "${edited%% *}" != "200" ]; then
    _rw_fail "$prior_m" "an edit of the entry on main answered '${edited%% *}', not 200"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$prior_m" "the pass that places the text edited at B: $verdict"
    return 0
  fi

  cut_read=$(_rw_text "$project" "$repo" "$REVISION_WRITES_CUT" "$fqn")
  main_after=$(_rw_text "$project" "$repo" main "$fqn")
  if [ "${main_after%%$'\t'*}" != "$at_b" ]; then
    _rw_fail "$prior_m" "not judged: a reader on main was given '${main_after%%$'\t'*}' as the text edited at B"
    return 0
  elif [ "${cut_read%%$'\t'*}" = "$at_a" ]; then
    c green "  PASS  $prior_m: a reader on $REVISION_WRITES_CUT is given the text the entry held at A; a reader on main is given the text edited at B"
    PASS=$((PASS + 1))
  else
    _rw_fail "$prior_m" "a reader on $REVISION_WRITES_CUT was given '${cut_read%%$'\t'*}' (read at '${cut_read#*$'\t'}'), not the text the entry held at A"
  fi

  edited=$(_rw_edit "$project" "$repo" "$from" "$fqn" "$topic_text" "$sha_topic")
  if [ "${edited%% *}" != "200" ]; then
    _rw_fail "$unseen_m" "an edit of the entry from $from answered '${edited%% *}', not 200 — a line that reads the entry may edit it"
    return 0
  fi
  topic_addr="${edited#* }"
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$unseen_m" "the pass that places the branch's text: $verdict"
    return 0
  fi
  main_before_merge=$(_rw_text "$project" "$repo" main "$fqn")
  topic_read=$(_rw_text "$project" "$repo" "$REVISION_WRITES_TOPIC" "$fqn")
  if [ "${topic_read%%$'\t'*}" != "$topic_text" ]; then
    _rw_fail "$unseen_m" "not judged: $REVISION_WRITES_TOPIC was given '${topic_read%%$'\t'*}' as its own edited text"
  elif [ "${main_before_merge%%$'\t'*}" = "$at_b" ]; then
    c green "  PASS  $unseen_m: an edit from $REVISION_WRITES_TOPIC is read on $REVISION_WRITES_TOPIC and not on main, which keeps its own text"
    PASS=$((PASS + 1))
  else
    _rw_fail "$unseen_m" "a reader on main was given '${main_before_merge%%$'\t'*}' (read at '${main_before_merge#*$'\t'}') after an edit from $from, not its own text"
  fi

  # The vector index's half of the same promise (ADR-233 invariant 5, AF-370, BR-4.5): the index holds a point
  # per TEXT, and graph-service names the one text a reader gets, so a search aimed at the branch's text must
  # hand it to that branch and to nobody else. Both roads that hand knowledge rows out of the index are asked.
  # The control is the branch itself: an index that never indexed the revision would otherwise read as clean.
  cut_semantic=$(_rw_vector "$project" "$repo" "$REVISION_WRITES_CUT" semantic-search "$topic_text" "$fqn" "&collection=architecture_insights")
  cut_similar=$(_rw_vector "$project" "$repo" "$REVISION_WRITES_CUT" knowledge-similar "$topic_text" "$fqn" "&bar=relevance")
  topic_semantic=$(_rw_vector "$project" "$repo" "$REVISION_WRITES_TOPIC" semantic-search "$topic_text" "$fqn" "&collection=architecture_insights")
  topic_similar=$(_rw_vector "$project" "$repo" "$REVISION_WRITES_TOPIC" knowledge-similar "$topic_text" "$fqn" "&bar=relevance")
  # The address the edit's answer named, spelled the way a point's payload spells the entry's own text (# "").
  topic_point="$topic_addr"
  [ "$topic_point" != "$fqn" ] || topic_point="head"
  if [[ " $cut_semantic $cut_similar " == *" $topic_point "* ]]; then
    _rw_fail "$vector_m" "a search for the branch's text handed it to a reader on $REVISION_WRITES_CUT (/semantic-search: '$cut_semantic', /knowledge-similar: '$cut_similar')"
  elif [[ " $topic_semantic $topic_similar " != *" $topic_point "* ]]; then
    _rw_fail "$vector_m" "not judged: a search for its own text did not hand $REVISION_WRITES_TOPIC $topic_point (/semantic-search: '$topic_semantic', /knowledge-similar: '$topic_similar')"
  else
    c green "  PASS  $vector_m: a search for the branch's text is handed to $REVISION_WRITES_TOPIC and not to $REVISION_WRITES_CUT, on /semantic-search and on /knowledge-similar"
    PASS=$((PASS + 1))
  fi

  if [ "${main_before_merge%%$'\t'*}" = "$topic_text" ]; then
    _rw_fail "$merged_m" "not judged: main was given the branch's text before $REVISION_WRITES_TOPIC was merged into it"
    return 0
  fi
  failed=$(_rw_history "$host" merge)
  if [ -n "$failed" ]; then
    _rw_fail "$merged_m" "$REVISION_WRITES_TOPIC could not be merged into main: $failed"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$merged_m" "the pass after the merge: $verdict"
    return 0
  fi
  main_after=$(_rw_text "$project" "$repo" main "$fqn")
  if [ "${main_after%%$'\t'*}" = "$topic_text" ]; then
    c green "  PASS  $merged_m: once $REVISION_WRITES_TOPIC is merged into main, main's reader is given the branch's text"
    PASS=$((PASS + 1))
  else
    _rw_fail "$merged_m" "after the merge a reader on main was given '${main_after%%$'\t'*}' (read at '${main_after#*$'\t'}'), not the merged branch's text"
  fi

  # Scenario 4 (ADR-233): a SECOND branch edits the same entry differently and is merged too. main then
  # reads one of the two texts and is told the other as its rival (BR-D5), and the sweep raises a review
  # pair about the entry by identity. The count is read from the health page, which is where the queue's
  # raise has a reader (KC-2.20); the pair's own row is not read.
  raised_before=$(_rw_raised "$project")
  other_text="The entry as $REVISION_WRITES_OTHER reads it ($word)."
  edited=$(_rw_edit "$project" "$repo" "$REVISION_WRITES_OTHER" "$fqn" "$other_text" "$sha_other")
  if [ "${edited%% *}" != "200" ]; then
    _rw_fail "$conflict_m" "a second branch's edit of the entry answered '${edited%% *}', not 200 — a line that reads the entry may edit it"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$conflict_m" "the pass that places the second branch's text: $verdict"
    return 0
  fi
  failed=$(_rw_history "$host" merge-other)
  if [ -n "$failed" ]; then
    _rw_fail "$conflict_m" "$REVISION_WRITES_OTHER could not be merged into main: $failed"
    return 0
  fi
  verdict=$(smoke_branch_pass "$project" "$(( $(date +%s) + budget ))" "${SMOKE_REVISION_WRITES_POLL:-1}")
  if [ -n "$verdict" ]; then
    _rw_fail "$conflict_m" "the pass after the second merge: $verdict"
    return 0
  fi
  said=$(_rw_sweep)
  if [ -n "$said" ]; then
    _rw_fail "$conflict_m" "the sweep that raises the pair did not end well: $said"
    return 0
  fi
  main_after=$(_rw_text "$project" "$repo" main "$fqn")
  conflict=$(_rw_conflict "$project" "$repo" main "$fqn")
  raised_after=$(_rw_raised "$project")
  if [ "${main_after%%$'\t'*}" != "$other_text" ]; then
    _rw_fail "$conflict_m" "not judged: after $REVISION_WRITES_OTHER was merged a reader on main was given '${main_after%%$'\t'*}' (read at '${main_after#*$'\t'}'), not that branch's text"
  elif [ "$conflict" != "$topic_addr" ]; then
    _rw_fail "$conflict_m" "a reader on main reads $REVISION_WRITES_OTHER's text and is told its rival is '${conflict:-nothing}', not the text $REVISION_WRITES_TOPIC wrote ($topic_addr)"
  elif [[ "$raised_after" =~ ^[0-9]+$ ]] && { [ -z "$raised_before" ] || [[ "$raised_before" =~ ^[0-9]+$ ]]; } \
       && [ "$raised_after" -gt "${raised_before:-0}" ]; then
    c green "  PASS  $conflict_m: two branches' texts of the entry are merged into main, main's reader is told $REVISION_WRITES_TOPIC's text is the rival of the one it reads, and the sweep raised a revision_conflict request about it (${raised_before:-0} → $raised_after)"
    PASS=$((PASS + 1))
  elif [[ ! "$raised_after" =~ ^[0-9]+$ ]]; then
    _rw_fail "$conflict_m" "the health page did not count the project's revision_conflict requests after the sweep (it said '$raised_after')"
  elif [[ -n "$raised_before" && ! "$raised_before" =~ ^[0-9]+$ ]]; then
    _rw_fail "$conflict_m" "the health page's count before the sweep was unreadable ('$raised_before')"
  else
    _rw_fail "$conflict_m" "no review request for reason revision_conflict was raised about the entry: the health page counts $raised_after after the sweep and ${raised_before:-0} before it"
  fi
  return 0
}
