#!/usr/bin/env bash
# What the smoke legs that build a repository of their own and run branch passes over it share:
# 16zze (branch-writes-leg.sh) and 16zzl (commit-reads-leg.sh).
#
# NOT an entry point. Sourced by those legs; defines functions and sets nothing. The legs keep their
# PASS/FAIL counters and their markers themselves.
#
# The leg's branch pass is the project's branch button (`POST …/branches/sync`), followed by run id
# until it ends — the road a person takes, not a call into the orchestrator.

# `smoke_json <python expression over d>` — the expression over the JSON on stdin; nothing when stdin
# is not JSON or the expression fails, so a leg reads an absent value as "" rather than ending.
smoke_json() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    raise SystemExit
print(eval(sys.argv[1]))' "$1" 2>/dev/null || true
}

# `smoke_dated_git <repository> <git arguments…>` — git with the leg's identity and a fixed 2020 date.
# A line committed inside the activity window gets an overlay build, work no branch leg has a use for.
smoke_dated_git() {
  local host="$1"
  shift
  GIT_AUTHOR_DATE="2020-01-02T00:00:00Z" GIT_COMMITTER_DATE="2020-01-02T00:00:00Z" \
    git -C "$host" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" "$@"
}

# `smoke_send <method> <url> [json]` — the answer's body, then a last line with its HTTP status.
smoke_send() {
  if [ $# -ge 3 ]; then
    smoke_curl -s -w "\n%{http_code}" -X "$1" -H "Content-Type: application/json" -d "$3" "$2" 2>/dev/null || true
  else
    smoke_curl -s -w "\n%{http_code}" -X "$1" "$2" 2>/dev/null || true
  fi
}

# `smoke_branch_pass <project> <deadline> [poll seconds]` — one branch pass, followed until it ends;
# "" when it ended well, otherwise the sentence that says what it was.
smoke_branch_pass() {
  local project="$1" deadline="$2" poll="${3:-1}" answer run_id="" named
  while :; do
    if [ -n "$run_id" ]; then
      answer=$(smoke_curl -s -X POST -H "Content-Type: application/json" -d "{\"follow_run_id\":\"$run_id\"}" \
        "$BASE/api/v1/projects/$project/branches/sync" 2>/dev/null || echo "")
    else
      answer=$(smoke_curl -s -X POST "$BASE/api/v1/projects/$project/branches/sync" 2>/dev/null || echo "")
    fi
    named=$(printf '%s' "$answer" | smoke_json "d.get('run_id') or ''")
    [ -z "$named" ] || run_id="$named"
    [ "$(printf '%s' "$answer" | smoke_json "'yes' if d.get('still_running') else 'no'")" = "yes" ] || break
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "$poll"
  done
  printf '%s' "$answer" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    print("the branch button answered something that is not a pass"); raise SystemExit
if not isinstance(d, dict) or "still_running" not in d:
    print("the branch button answered something that is not a pass: " + json.dumps(d)[:200])
elif d.get("still_running"):
    print("the pass (run %s) did not end inside the budget" % (d.get("run_id") or "?"))
elif d.get("failed") or d.get("errors") or d.get("refused"):
    print("the pass (run %s) did not end well: %s" % (d.get("run_id") or "?",
          d.get("failure") or d.get("errors") or d.get("refused")))' 2>/dev/null \
    || echo "the branch button's answer could not be read"
}
