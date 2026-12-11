#!/usr/bin/env bash
# shellcheck shell=bash
#
# Gate leg 17d — deleting and clearing a project finish, and keep what people wrote (ADR-180).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters, `c`, `warn`, `smoke_curl`, `smoke_wait_purge`, `smoke_project_purge`, `$BASE`,
# `$SMOKE_REPO_PATH` and the analysis and purge timeouts read here.
#
# ## What this exists to catch
#
# Until ADR-180 both ran inline in the gateway under a 120 s deadline. On 2026-09-28 the deletion of
# a 123 204-node project gave up after 45 000, deleted the row anyway and answered 204; its
# branch overlays (`<id>::overlay/…`) had never been touched by any deletion, and the stand held
# 1.58 million nodes of 18 deleted projects. And "Clear data", which promises to keep the
# knowledge base, deleted everything under the project id — knowledge and conventions included.
#
# ## What it asserts
#
#   project-purge[clear-finished]           the clear was accepted and finished, and left its
#                                           receipt on the project (`last_clear`);
#   project-purge[clear-took-the-analysis]  what the analysis MARKED as its own is gone — beside a
#                                           control that it had marked something (0 marked after a
#                                           completed analysis is the mark missing, a FAIL too);
#   project-purge[clear-kept-knowledge]     the knowledge entry is still readable, and the receipt
#                                           counts it among what was kept;
#   project-purge[delete-finished]          the deletion was accepted and the project answers 404;
#   project-purge[nothing-left]             no node carries its id or its overlay prefix — counted
#                                           by a read that does not rely on the `:Entity` label
#                                           the purge relies on, beside a control taken before
#                                           the deletion that the same read DID see the nodes;
#   project-purge[knowledge-archived]       the archive of the deleted project holds the entry.
#
# The leg plants two nodes the analysis never writes (docker exec cypher-shell): one under a branch
# overlay of the project, one with the project's id and no `:Entity` label — the two kinds of data
# no deletion reached before ADR-180.
#
# ## Skips, declared and never silent
#
# Switched off (a SKIP line); a project, an analysis or an entry that could not be made; no docker
# or no neo4j container of this stack: each is a WARN naming the assertions it leaves unverified.
# None depends on how a purge deletes, so a skip cannot hide the defect this leg exists to catch.
#
# How to see it red: graph-service with `PURGE_OVERLAYS_BATCH` answering nothing — the overlay
# phase off — leaves the planted overlay node, and `nothing-left` names it. Offline, against a
# scripted API and neo4j: tests/unit/test_release_gate/test_the_project_purge_leg_sees_what_a_purge_left.py.
#
# Returns 0 ALWAYS, like every other leg: this runs under the smoke's `set -euo pipefail`.

# Every project this leg creates is owned by the shell running it until its deletion is confirmed,
# and deleted on that shell's way out if it is still owned (smoke-projects.sh).
# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# `_pp_field <expression> [arg]` — a value off the JSON on stdin, "" when absent. The expression
# sees the document as `d` and the optional argument as `arg`: a value from the run travels as data,
# never pasted into the expression's text.
_pp_field() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
arg = sys.argv[2] if len(sys.argv) > 2 else ""
try:
    # Globals, not locals: a generator in the expression sees only the global scope.
    value = eval(sys.argv[1], {"d": d, "arg": arg})
except Exception:
    sys.exit(0)
print("" if value is None else value)
' "$@" 2>/dev/null || true
}

# `_pp_neo4j` — the neo4j container of this stack, or "" when there is none to ask.
_pp_neo4j() {
  local -a cids=()
  command -v docker >/dev/null 2>&1 || return 0
  mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=neo4j" 2>/dev/null || true)
  echo "${cids[0]:-}"
}

# `_pp_cypher <container> <project id> <query>` — the single number the query returns, or
# "error: …". The id travels as parameters, never pasted into the text.
_pp_cypher() {
  local cid="$1" pid="$2" query="$3" out="" last=""
  out=$(printf '%s\n' "$query" | docker exec -i "$cid" sh -c \
    'cypher-shell -u "${NEO4J_AUTH%%/*}" -p "${NEO4J_AUTH#*/}" --format plain --param "pid => \"$1\"" --param "prefix => \"$2\""' \
    _ "$pid" "$pid::overlay/" 2>&1) || { echo "error: ${out:0:300}"; return 0; }
  last="${out##*$'\n'}"
  if [[ "$last" =~ ^[0-9]+$ ]]; then echo "$last"; else echo "error: ${out:0:300}"; fi
  return 0
}

# Nodes the analysis marked as its own, under the project's own id.
_PP_MARKED='MATCH (n:Entity) USING INDEX n:Entity(project_id) WHERE n.project_id = $pid AND coalesce(n.written_by, "") = "analysis" RETURN count(n) AS n;'
# Everything under the id and its overlays — every label, `:Entity` or not. A full scan, once:
# this is the read that must not share the purge's own assumption about labels.
_PP_EVERYTHING='MATCH (n) WHERE n.project_id = $pid OR n.project_id STARTS WITH $prefix RETURN count(n) AS n;'
# One node under a branch overlay, one under the base id with no `:Entity` label. The second label
# is the leg's own, so no schema constraint of a real label can refuse the write.
_PP_PLANT='CREATE (o:Entity:Function {project_id: $prefix + "branch/smoke-purge-leg/main", fqn: $prefix + "branch/smoke-purge-leg/main::python_function/purge_leg_planted", name: "purge_leg_planted"}) CREATE (s:SmokePurgeStraggler {project_id: $pid}) RETURN 2 AS n;'

_pp_pass() { c green "  PASS  $1"; PASS=$((PASS + 1)); }
_pp_fail() {
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# `_pp_analyse <project id>` — "COMPLETED", or what happened instead.
_pp_analyse() {
  local pid="$1" out="" job="" status="" deadline=""
  out=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    -d "{\"project_id\":\"$pid\"}" "$BASE/api/v1/analysis" || echo "")
  job=$(printf '%s' "$out" | _pp_field 'd.get("job_id")')
  if [ -z "$job" ]; then
    echo "not started: ${out:0:200}"
    return 0
  fi
  deadline=$(( $(date +%s) + ${SMOKE_ANALYSIS_TIMEOUT:-900} ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    out=$(smoke_curl -s "$BASE/api/v1/analysis/$job" || echo "")
    status=$(printf '%s' "$out" | _pp_field 'd.get("status")')
    case "$status" in
      COMPLETED) echo "COMPLETED"; return 0 ;;
      FAILED|CANCELLED)
        echo "$status: $(printf '%s' "$out" | _pp_field '(d.get("error_message") or "")[:200]')"
        return 0 ;;
    esac
    sleep "${SMOKE_POLL_INTERVAL:-5}"
  done
  echo "did not finish in ${SMOKE_ANALYSIS_TIMEOUT:-900}s (last status ${status:-?})"
  return 0
}

project_purge_leg() {
  # Initialised, not merely declared: this runs under `set -u`.
  local run_tag="" name="" pid="" out="" code="" analysed="" cid="" title="" fqn=""
  local marked_before="" marked_after="" planted="" seen_before="" left="" archive_id=""
  local removed="" kept_authored=""
  if [ "${SMOKE_PROJECT_PURGE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  project-purge (SMOKE_PROJECT_PURGE_LEG=${SMOKE_PROJECT_PURGE_LEG})"
    return 0
  fi
  run_tag="$(date +%s)-$$"
  name="smoke-purge-$run_tag"
  title="smoke purge-leg entry $run_tag"

  out=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$SMOKE_REPO_PATH\",\"language\":\"python\"}" \
    "$BASE/api/v1/projects" || printf '\n000')
  code="${out##*$'\n'}"
  pid=$(printf '%s' "${out%$'\n'*}" | _pp_field 'd.get("id")')
  if [ "$code" != "201" ] || [ -z "$pid" ]; then
    warn "project-purge: the leg's project could not be created (HTTP $code)" \
      "deleting and clearing are NOT verified on this run"
    return 0
  fi
  smoke_own_project "$pid" "$name"

  # The clear's subject is what an analysis marked, so the leg analyses for real.
  analysed=$(_pp_analyse "$pid")
  if [ "$analysed" != "COMPLETED" ]; then
    warn "project-purge: the leg's analysis did not complete ($analysed)" \
      "project-purge[clear-took-the-analysis] is NOT verified on this run"
  fi

  out=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
    -d "{\"type\":\"note\",\"title\":\"$title\",\"content\":\"written by the smoke so a clear has something to keep and a deletion something to archive\",\"format\":\"markdown\"}" \
    "$BASE/api/v1/projects/$pid/knowledge" || printf '\n000')
  code="${out##*$'\n'}"
  fqn=$(printf '%s' "${out%$'\n'*}" | _pp_field 'd.get("fqn")')
  if [ "$code" != "201" ] || [ -z "$fqn" ]; then
    warn "project-purge: no knowledge entry could be written (HTTP $code)" \
      "project-purge[clear-kept-knowledge] and project-purge[knowledge-archived] are NOT verified on this run"
    fqn=""
  fi

  cid=$(_pp_neo4j)
  if [ -z "$cid" ]; then
    warn "project-purge: no docker or no neo4j container of this stack to count with" \
      "project-purge[clear-took-the-analysis] and project-purge[nothing-left] are NOT verified on this run"
  else
    marked_before=$(_pp_cypher "$cid" "$pid" "$_PP_MARKED")
    planted=$(_pp_cypher "$cid" "$pid" "$_PP_PLANT")
    if [ "$planted" != "2" ]; then
      warn "project-purge: the overlay and label-less nodes could not be planted ($planted)" \
        "project-purge[nothing-left] counts only what the analysis wrote on this run"
    fi
  fi

  # --- the clear ------------------------------------------------------------------------------
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST \
    "$BASE/api/v1/projects/$pid/clear-data" || echo "000")
  if [ "$code" != "202" ]; then
    _pp_fail "project-purge[clear-finished]" "POST clear-data answered HTTP $code, not 202"
  elif ! smoke_wait_purge "$pid" clear; then
    _pp_fail "project-purge[clear-finished]" \
      "the clear did not finish in ${SMOKE_PURGE_TIMEOUT}s — $SMOKE_PURGE_LAST"
  else
    out=$(smoke_curl -s "$BASE/api/v1/projects/$pid" || echo "")
    removed=$(printf '%s' "$out" | _pp_field '(d.get("last_clear") or {}).get("nodes_deleted")')
    kept_authored=$(printf '%s' "$out" | _pp_field '(d.get("last_clear") or {}).get("nodes_kept_authored")')
    if [ -z "$removed" ] || [ -z "$kept_authored" ]; then
      _pp_fail "project-purge[clear-finished]" \
        "the clear finished and the project carries no receipt (last_clear: removed '${removed}', kept authored '${kept_authored}')"
    else
      _pp_pass "project-purge[clear-finished] the receipt: $removed removed, $kept_authored authored kept"
    fi

    if [ -n "$cid" ] && [ "$analysed" = "COMPLETED" ]; then
      marked_after=$(_pp_cypher "$cid" "$pid" "$_PP_MARKED")
      if [[ "$marked_before" == error* ]] || [[ "$marked_after" == error* ]]; then
        warn "project-purge[clear-took-the-analysis] not verified: the count failed" \
          "before: $marked_before; after: $marked_after"
      elif [ "$marked_before" = "0" ]; then
        _pp_fail "project-purge[clear-took-the-analysis]" \
          "the analysis COMPLETED and marked no node as its own, so a clear takes nothing"
      elif [ "$marked_after" != "0" ]; then
        _pp_fail "project-purge[clear-took-the-analysis]" \
          "$marked_after of $marked_before marked nodes are still there after the clear"
      else
        _pp_pass "project-purge[clear-took-the-analysis] $marked_before marked nodes, 0 after"
      fi
    fi

    if [ -n "$fqn" ]; then
      code=$(smoke_curl -s -o /dev/null -w "%{http_code}" \
        "$BASE/api/v1/projects/$pid/knowledge/$fqn" || echo "000")
      if [ "$code" != "200" ]; then
        _pp_fail "project-purge[clear-kept-knowledge]" "the entry answers HTTP $code after the clear"
      elif [ -z "$kept_authored" ] || [ "$kept_authored" = "0" ]; then
        _pp_fail "project-purge[clear-kept-knowledge]" \
          "the entry survived but the receipt counts no kept authored node ('${kept_authored}')"
      else
        _pp_pass "project-purge[clear-kept-knowledge] the entry is readable and counted as kept"
      fi
    fi
  fi

  # --- the deletion ---------------------------------------------------------------------------
  if [ -n "$cid" ]; then
    # The control for `nothing-left`: the same read, before, must SEE the project's nodes, or a 0
    # afterwards says nothing about the deletion.
    seen_before=$(_pp_cypher "$cid" "$pid" "$_PP_EVERYTHING")
  fi
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    -H "Content-Type: application/json" -d "{\"confirm_name\":\"$name\"}" \
    "$BASE/api/v1/projects/$pid" || echo "000")
  smoke_project_deleted "$pid" "$code"
  if [ "$code" != "202" ]; then
    _pp_fail "project-purge[delete-finished]" "DELETE answered HTTP $code, not 202"
    return 0
  fi
  if ! smoke_wait_purge "$pid" delete; then
    _pp_fail "project-purge[delete-finished]" \
      "the deletion did not finish in ${SMOKE_PURGE_TIMEOUT}s — $SMOKE_PURGE_LAST"
    return 0
  fi
  _pp_pass "project-purge[delete-finished] the project answers 404"

  if [ -n "$cid" ]; then
    left=$(_pp_cypher "$cid" "$pid" "$_PP_EVERYTHING")
    if [[ "$seen_before" == error* ]] || [[ "$left" == error* ]]; then
      warn "project-purge[nothing-left] not verified: the count failed" \
        "before: $seen_before; after: $left"
    elif [ "$seen_before" = "0" ]; then
      warn "project-purge[nothing-left] not verified: the read saw no node before the deletion" \
        "a 0 after it would say nothing"
    elif [ "$left" != "0" ]; then
      _pp_fail "project-purge[nothing-left]" \
        "$left of $seen_before nodes under $pid or its overlays are still there"
    else
      _pp_pass "project-purge[nothing-left] $seen_before nodes before, 0 after, overlays included"
    fi
  fi

  if [ -n "$fqn" ]; then
    out=$(smoke_curl -s "$BASE/api/v1/admin/project-archives" || echo "")
    archive_id=$(printf '%s' "$out" | _pp_field \
      'next((a["id"] for a in d.get("archives", []) if a.get("project_id") == arg and a.get("knowledge_entries", 0) >= 1), "")' \
      "$pid")
    if [ -z "$archive_id" ]; then
      _pp_fail "project-purge[knowledge-archived]" "no archive of $pid lists a knowledge entry"
    else
      out=$(smoke_curl -s "$BASE/api/v1/admin/project-archives/$archive_id/download" || echo "")
      # Matched in bash, not through `| grep -q`: under pipefail a match can read as a miss.
      if [[ "$out" == *"$title"* ]]; then
        _pp_pass "project-purge[knowledge-archived] the archive carries '$title'"
      else
        _pp_fail "project-purge[knowledge-archived]" "the archive's bundle does not carry '$title'"
      fi
    fi
  fi
  return 0
}
