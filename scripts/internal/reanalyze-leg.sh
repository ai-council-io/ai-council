#!/usr/bin/env bash
# Gate leg 16r — per-file reanalysis: a file a hook reports reaches the graph, and leaves it.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# Every Write/Edit an agent makes fires the reanalyze hook, which POSTs
# /projects/{id}/reanalyze-file; the worker answers 202 and does the work in the background. On
# production the work's first query — every existing node of the file — named no label, the
# planner turned it into an AllNodesScan, and graph-service's plan guard refused it (AF-240):
# 52 reanalyses of 52 failed on 2026-09-14. The 202 kept arriving, the graph stopped following
# the code, and nothing in this gate noticed, because no leg had ever edited a file and then
# looked for the edit in the graph.
#
# So this leg does exactly that, on the product's own road:
#
#   write a new module into the analysed fixture, on the host — the project's clone root
#   links to the live tree (/clones/<pid>/<repo> -> /projects/<local_path>)
#     -> POST /api/v1/projects/{id}/reanalyze-file      the call the hook makes
#     -> poll /api/v1/projects/{id}/search?q=<class>    until the class it defines is there
#   delete the module
#     -> POST reanalyze-file again
#     -> poll until the class is gone
#
# ## Markers
#
#   reanalyze[accepted]     the gateway took the request — the form, never the verdict
#   reanalyze[appears]      the new module's class reached the graph within the budget
#   reanalyze[waiting-entry-linked]
#                           a knowledge entry written BEFORE the module existed (stored verdict
#                           `no_match`) now reaches it: the incremental linker honours only the
#                           precision guard's refusal, not a stale measurement (2026-09-23)
#   reanalyze[disappears]   after the module was deleted, its class left the graph
#
# A stand whose auto-reanalysis switch is off — the shipped default since 2026-10-30, when it came
# to cover the per-file road as well as the Stop batch — answers 202 "ignored / auto-reanalysis
# disabled". The leg then WARNs that per-file reanalysis was not verified, and asserts nothing:
# only the switch's own words are a skip; any other refusal stays a FAIL of reanalyze[accepted].
#
# ## What it cannot see
#
# A gate aimed at a remote install, where there is no host-side tree to write
# (SMOKE_REPO_HOST_PATH unset): declared and skipped, and the skip does not depend on whether
# reanalysis works. The cascade to importers and the vector half of reanalysis are not asserted.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo pipefail`,
# so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# Whether the search answer names exactly this class. Prints yes / no / unreadable.
_reanalyze_class_listed() {
  local class="$1" body="$2"
  python3 -c '
import json, sys
try:
    results = json.loads(sys.stdin.read()).get("results") or []
except ValueError:
    print("unreadable")
    raise SystemExit(0)
print("yes" if any(r.get("name") == sys.argv[1] for r in results) else "no")
' "$class" <<<"$body" 2>/dev/null || echo unreadable
}

# POST reanalyze-file until the worker ACCEPTS it. The worker drops a request for a file it is
# still processing ("already_in_progress"), and the leg's second POST can land while the first
# run is finishing its cascade — read as "the deletion was not reanalysed", that would be a red
# the product never earned. Prints `<http code>\t<status>\t<message>`.
_reanalyze_post_until_accepted() {
  local project_id="$1" rel="$2" budget="$3"
  local deadline response code status message
  deadline=$(( $(date +%s) + budget ))
  while : ; do
    response=$(smoke_curl -s -w $'\n%{http_code}' -X POST -H "Content-Type: application/json" \
      -d "{\"file_path\":\"$rel\"}" \
      "$BASE/api/v1/projects/$project_id/reanalyze-file" || echo $'\n000')
    code="${response##*$'\n'}"
    status=$(python3 -c "import sys,json; print(json.load(sys.stdin).get('status',''))" \
      <<<"${response%$'\n'*}" 2>/dev/null || echo "")
    message=$(python3 -c "import sys,json; print(json.load(sys.stdin).get('message',''))" \
      <<<"${response%$'\n'*}" 2>/dev/null || echo "")
    if [ "$status" != "already_in_progress" ] || [ "$(date +%s)" -ge "$deadline" ]; then
      printf '%s\t%s\t%s\n' "$code" "${status:-none}" "$message"
      return 0
    fi
    sleep 2
  done
}

# Poll search until the class is listed (want=yes) or gone (want=no). Prints the last answer.
#
# Asks FIRST and checks the deadline after: the deadline is whole seconds (`date +%s`), so a loop
# that checked it first could run zero times on a short budget and print an answer it never got.
_reanalyze_wait_for() {
  local project_id="$1" class="$2" want="$3" budget="$4"
  local deadline body answer
  deadline=$(( $(date +%s) + budget ))
  while : ; do
    body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/search?q=$class&limit=10" || echo "")
    answer=$(_reanalyze_class_listed "$class" "$body")
    if [ "$answer" = "$want" ] || [ "$(date +%s)" -ge "$deadline" ]; then
      break
    fi
    sleep 3
  done
  echo "$answer"
}

# The verdict the product reports for one anchor of one knowledge entry. Prints the verdict, or
# `unreadable` when the answer carries none — a refusal, a missing entry, a dropped field — so a
# broken read is never mistaken for an anchor that simply has not bound yet.
_reanalyze_verdict() {
  local project_id="$1" fqn="$2" pattern="$3" body
  body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/knowledge/$fqn" || echo "")
  python3 -c '
import json, sys
try:
    bindings = json.loads(sys.stdin.read()).get("pattern_bindings") or []
except (ValueError, AttributeError):
    print("unreadable")
    raise SystemExit(0)
print(next((str(b.get("verdict") or "unreadable") for b in bindings
            if isinstance(b, dict) and b.get("pattern") == sys.argv[1]), "unreadable"))
' "$pattern" <<<"$body" 2>/dev/null || echo unreadable
}

# What the workers say about this probe, across EVERY replica.
#
# The stack runs more than one analysis-worker, and `docker ps -q … | head -n1` reads the logs of
# whichever one docker lists first. On the run that found this, the work landed on the other
# replica: the failure printed no evidence at all, and the leg's own instrument was answering a
# neighbouring question — which container did I happen to pick.
_reanalyze_worker_says() {
  local nonce="$1" cid lines all=""
  while read -r cid; do
    [ -n "$cid" ] || continue
    lines=$(docker logs --since 15m "$cid" 2>&1 \
      | grep -E "smoke_reanalyze_probe_${nonce}|Reanalysis failed" \
      | tail -n 3 | cut -c1-300 || true)
    [ -n "$lines" ] && all="${all}${lines}"$'\n'
  done <<<"$(docker ps -q --filter label=com.docker.compose.service=analysis-worker 2>/dev/null || true)"
  printf '%s' "$all" | tr '\n' ' '
}

reanalyze_leg() {
  local project_id="$1"
  local host_root="${SMOKE_REPO_HOST_PATH:-}"
  # The budget covers the QUEUE as well as the work, and the queue is the larger half.
  # Measured 2026-09-14 on a loaded machine (the unit suite running beside the gate): the POST
  # was accepted at 20:16, the worker picked the file up at 20:18:11 and finished it in five
  # seconds. At 120 s the leg gave up first and then reported the graph — a poll shorter than
  # the thing it polls, which is the shape this gate's own rules forbid.
  local budget="${SMOKE_REANALYZE_BUDGET:-300}"

  if [ -z "$project_id" ]; then
    warn "reanalyze leg skipped" "no analysed project in this run — per-file reanalysis was NOT verified"
    return 0
  fi
  if [ -z "$host_root" ] || [ ! -d "$host_root/inventory" ]; then
    warn "reanalyze leg skipped" \
      "SMOKE_REPO_HOST_PATH does not name the analysed fixture on this host — per-file reanalysis was NOT verified"
    return 0
  fi

  local nonce class rel path
  nonce="$(date +%s)$$"
  class="SmokeReanalyzeProbe${nonce}"
  rel="inventory/smoke_reanalyze_probe_${nonce}.py"
  path="$host_root/$rel"

  # An entry that WAITS for this file, written before the file exists — so its stored verdict
  # is `no_match`, which is the discriminating start: an entry written after the file would
  # bind at write time and say nothing about the incremental linker. Up to 2026-09-23 that
  # linker refused every stored `no_match`, and such an entry never reached its file until the
  # next full analysis. It dies with the project in section 17.
  local waiting_pattern waiting_body waiting_fqn="" waiting_start=""
  waiting_pattern="smoke_reanalyze_probe_${nonce}.py"
  waiting_body=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    -d "{\"type\":\"note\",\"title\":\"smoke entry waiting for $waiting_pattern\",\"content\":\"written by leg 16r before its file exists\",\"format\":\"markdown\",\"affected_patterns\":[\"$waiting_pattern\"]}" \
    "$BASE/api/v1/projects/$project_id/knowledge" || echo "")
  waiting_fqn=$(python3 -c "import sys,json; print(json.load(sys.stdin).get('fqn',''))" \
    <<<"$waiting_body" 2>/dev/null || echo "")
  if [ -z "$waiting_fqn" ]; then
    warn "the waiting entry could not be written" \
      "an entry reaching a file created after it is NOT verified this run: ${waiting_body:0:200}"
  else
    waiting_start=$(_reanalyze_verdict "$project_id" "$waiting_fqn" "$waiting_pattern")
    if [ "$waiting_start" != "no_match" ]; then
      warn "the waiting entry did not start unbound (verdict: $waiting_start)" \
        "the file it names is already in the graph, so the cell below would prove nothing — it is NOT verified this run"
    fi
  fi

  if ! printf 'class %s:\n    """Written by smoke leg 16r, and removed by it."""\n\n    def probe(self) -> int:\n        return 16\n' \
      "$class" > "$path"; then
    warn "reanalyze leg skipped" "could not write $path — per-file reanalysis was NOT verified"
    return 0
  fi

  local posted code status message listed
  posted=$(_reanalyze_post_until_accepted "$project_id" "$rel" 30)
  IFS=$'\t' read -r code status message <<<"$posted"
  # The stand's own decision, not a fault: since 2026-10-30 the auto-reanalysis switch — off by
  # default — ignores the per-file road as it ignores the Stop batch. Only that answer is a skip.
  if [ "$code" = "202" ] && [ "$status" = "ignored" ] && [ "$message" = "auto-reanalysis disabled" ]; then
    warn "reanalyze: this stand runs no per-file reanalysis (auto-reanalysis disabled)" \
      "AI_COUNCIL_AUTO_REANALYSIS_ENABLED is off — the shipped default — so per-file reanalysis was NOT verified"
    rm -f "$path"
    return 0
  fi
  if [ "$code" = "202" ] && [ "$status" = "accepted" ]; then
    c green "  PASS  reanalyze[accepted]: the gateway took $rel (HTTP 202, accepted)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  reanalyze[accepted]: POST reanalyze-file answered HTTP $code, status $status"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - reanalyze[accepted]: HTTP $code, status $status"
    rm -f "$path"
    return 0
  fi

  listed=$(_reanalyze_wait_for "$project_id" "$class" yes "$budget")
  if [ "$listed" = "yes" ]; then
    c green "  PASS  reanalyze[appears]: $class reached the graph"
    PASS=$((PASS + 1))
    if [ "$waiting_start" = "no_match" ]; then
      # Polled, not read once: the relink runs after the upsert that made the class searchable.
      local verdict_now deadline_waiting
      deadline_waiting=$(( $(date +%s) + budget ))
      verdict_now=$(_reanalyze_verdict "$project_id" "$waiting_fqn" "$waiting_pattern")
      while [ "$verdict_now" != "linked" ] && [ "$(date +%s)" -lt "$deadline_waiting" ]; do
        sleep 2
        verdict_now=$(_reanalyze_verdict "$project_id" "$waiting_fqn" "$waiting_pattern")
      done
      if [ "$verdict_now" = "linked" ]; then
        c green "  PASS  reanalyze[waiting-entry-linked]: the entry written before $rel existed now reaches it"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  reanalyze[waiting-entry-linked]: the entry waiting for $rel is still '$verdict_now' ${budget}s after the file reached the graph"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - reanalyze[waiting-entry-linked]: an entry written before its file never reached it"
      fi
    fi
  else
    local evidence started
    evidence=$(_reanalyze_worker_says "$nonce")
    started=$(printf '%s' "$evidence" | grep -c "Reanalyzing file" || true)
    c red "  FAIL  reanalyze[appears]: $class was not in the graph ${budget}s after the reanalysis was accepted (search: $listed)"
    if [ "$started" = "0" ]; then
      c red "        the worker never started on this file inside the budget — the queue, not the graph"
    fi
    [ -n "$evidence" ] && c red "        worker: $evidence"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - reanalyze[appears]: $class never reached the graph"
    rm -f "$path"
    return 0
  fi

  rm -f "$path"
  posted=$(_reanalyze_post_until_accepted "$project_id" "$rel" "$budget")
  IFS=$'\t' read -r code status message <<<"$posted"
  listed=$(_reanalyze_wait_for "$project_id" "$class" no "$budget")
  if [ "$listed" = "no" ]; then
    c green "  PASS  reanalyze[disappears]: $class left the graph once its file was deleted"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  reanalyze[disappears]: $class still in the graph ${budget}s after its file was deleted (POST: HTTP $code, $status; search: $listed)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - reanalyze[disappears]: $class outlived its file"
  fi
  return 0
}
