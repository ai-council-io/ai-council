#!/usr/bin/env bash
# E2E smoke test for the AI Council API — the body of `run-tests.sh e2e`.
#
# NOT an entry point. It lives under scripts/internal/ so that the top level of
# scripts/ holds only things a person runs, and "which of these two do I call?"
# stops being a question:
#
#     bash scripts/run-tests.sh e2e
#
# That wrapper also runs the Prometheus alert-rule tests, which guard the channel
# that is supposed to TELL someone when an analysis gets stuck — running this file
# directly skips them, so do that only when debugging the HTTP checks themselves.
#
# Usage (direct, debugging only): bash scripts/internal/e2e-smoke.sh [BASE_URL]

# The whole body is ONE compound command, closed on the last line together with `exit`.
# bash reads a script file one command at a time, resuming from the byte offset where the
# previous command ended, so an edit saved while the gate runs (35-40 minutes) used to be
# executed from a stale offset in the NEW text: on 2026-09-21 one killed a running gate at
# line 1822 with a syntax error. A `{ … }` group is parsed whole before any of it runs.
# Held by tests/unit/test_release_gate/test_a_running_gate_is_not_cut_by_an_edit_of_its_file.py.
{
set -euo pipefail

BASE="${1:-http://localhost:8000}"
# Resolved once, so a helper that needs a sibling file does not depend on the
# working directory the gate happened to be started from.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PASS=0
FAIL=0
WARN=0
ERRORS=""
WARNINGS=""

# The repository the smoke project is created against. Analysing a big tree is
# minutes; a gate nobody has time to run before a deploy is not a gate, so point
# this at the smallest real repo the install has.
SMOKE_REPO_PATH="${SMOKE_REPO_PATH:-/projects/ai_council}"

# How long an analysis may take before the gate calls it stuck. This bound is
# the point of the whole step: on 2026-08-18 seven analyses sat at 61% for days
# because the old assertion only checked that the status string was uppercase,
# so "still ANALYZING" read as success. Here it reads as FAIL.
SMOKE_ANALYSIS_TIMEOUT="${SMOKE_ANALYSIS_TIMEOUT:-900}"
SMOKE_POLL_INTERVAL="${SMOKE_POLL_INTERVAL:-5}"

# The ego-graph assertion normally centres on an entity this run produced. Set
# this to an FQN that exists nowhere and the NAMED half must go RED — that is
# how the assertion below was seen to fail, and how anyone can see it again:
#
#   SMOKE_EGO_FQN=python_package/nowhere.at.all bash scripts/run-tests.sh e2e
#
# An assertion nobody has watched fail is a claim, not a check.
SMOKE_EGO_FQN="${SMOKE_EGO_FQN:-}"

# Who the gate logs in as. The dev defaults are the install's bootstrap admin;
# a real deployment must pass its own, which is what lets this run as a
# post-deploy check there instead of only on a dev box.
SMOKE_ADMIN_EMAIL="${SMOKE_ADMIN_EMAIL:-admin@ai-council.local}"
SMOKE_ADMIN_PASSWORD="${SMOKE_ADMIN_PASSWORD:-admin}"

# Every status the API may legitimately report. A value outside this set is a
# contract break (the old check — "starts with a capital letter" — accepted
# anything, including a stuck run).
SMOKE_KNOWN_STATUSES="PENDING RUNNING COMPLETED FAILED CANCELLED"

c() { # colored output
  local color="$1"; shift
  case "$color" in
    green)  echo -e "\033[32m$*\033[0m" ;;
    red)    echo -e "\033[31m$*\033[0m" ;;
    yellow) echo -e "\033[33m$*\033[0m" ;;
    *)      echo "$*" ;;
  esac
}

assert_status() {
  local label="$1" expected="$2" actual="$3" body="$4"
  if [ "$actual" = "$expected" ]; then
    c green "  PASS  $label (HTTP $actual)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  $label — expected $expected, got $actual"
    c red "        body: ${body:0:200}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - $label: expected $expected, got $actual"
  fi
}

assert_json() {
  local label="$1" jq_expr="$2" expected="$3" body="$4"
  local actual
  actual=$(echo "$body" | python3 -c "import sys,json; d=json.load(sys.stdin); print($jq_expr)" 2>/dev/null || echo "__error__")
  if [ "$actual" = "$expected" ]; then
    c green "  PASS  $label ($jq_expr == $expected)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  $label — $jq_expr: expected '$expected', got '$actual'"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - $label: $jq_expr expected '$expected', got '$actual'"
  fi
}

warn() { # a real condition worth reporting that must not fail the gate
  local label="$1" detail="$2"
  c yellow "  WARN  $label"
  [ -n "$detail" ] && c yellow "        $detail"
  WARN=$((WARN + 1))
  WARNINGS="${WARNINGS}\n  - $label: $detail"
}

echo "========================================"
echo "  E2E Smoke Tests — $BASE"
echo "========================================"
echo ""

# ──────────────────────────────────────────
echo "--- 1. Health checks ---"
for path in /health/live /health/ready /health/startup; do
  resp=$(curl -s -o /dev/null -w "%{http_code}" "$BASE$path")
  assert_status "GET $path" "200" "$resp" ""
done

# ──────────────────────────────────────────
echo ""
echo "--- 2. Auth: setup check ---"
BODY=$(curl -s "$BASE/api/v1/auth/setup")
STATUS=$(curl -s -o /dev/null -w "%{http_code}" "$BASE/api/v1/auth/setup")
assert_status "GET /auth/setup" "200" "$STATUS" "$BODY"
assert_json "setup has needs_setup field" "str(type(d.get('needs_setup')))" "<class 'bool'>" "$BODY"

# ──────────────────────────────────────────
echo ""
echo "--- 3. Auth: login (admin) ---"
BODY=$(curl -s -X POST "$BASE/api/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$SMOKE_ADMIN_EMAIL\",\"password\":\"$SMOKE_ADMIN_PASSWORD\"}")
STATUS=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE/api/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$SMOKE_ADMIN_EMAIL\",\"password\":\"$SMOKE_ADMIN_PASSWORD\"}")
assert_status "POST /auth/login (admin)" "200" "$STATUS" "$BODY"
TOKEN=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null || echo "")
if [ -z "$TOKEN" ]; then
  c red "  FATAL: no token received, cannot continue"
  echo ""
  echo "Body: $BODY"
  exit 1
fi
assert_json "login returns user.email" "d['user']['email']" "$SMOKE_ADMIN_EMAIL" "$BODY"
c yellow "  Token: ${TOKEN:0:30}..."

AUTH="Authorization: Bearer $TOKEN"
# Where the live token and the retry budget are kept so a SUBSHELL can hand them back.
# Nearly every call site reads its answer (`BODY=$(smoke_curl …)`), and a command
# substitution is a subshell: a refresh made there sets `AUTH` in a copy that dies on
# return. Measured live 2026-09-09 against the real gateway with a dead token — three
# calls, three logins, `AUTH` never updated and the advertised budget never spent. A
# file is the only channel out of a subshell.
SMOKE_TOKEN_FILE=$(mktemp)
SMOKE_REAUTH_BUDGET_FILE=$(mktemp)
printf '%s' "$TOKEN" > "$SMOKE_TOKEN_FILE"
printf '%s' "${SMOKE_MAX_REAUTHS:-8}" > "$SMOKE_REAUTH_BUDGET_FILE"

# The admin JWT is taken ONCE, here, and every later section reuses it through `$AUTH`. On the
# default target (`SMOKE_REPO_PATH=/projects/ai_council`, the whole repository) the analysis in
# section 13 runs for minutes, and the token expires DURING the poll — after which `/analysis`,
# `/jobs`, `/query` and every later section answer 401 (AF-258, reproduced twice on 2026-08-20).
#
# Two things went wrong, and the second is the expensive one:
#
#   the run dies                 recoverable — a token can be re-issued
#   the gate blames the PRODUCT  a 401 body carries no `status`, so the poll read '?' and
#                                reported "unknown status" — a defect of the API's vocabulary.
#                                Seven red lines, none of them about what actually happened.
#
# A gate that names the wrong cause is worse than one that dies, because the reader spends the
# next hour on the API. So the fix is not only "keep going": it is that an expired token must be
# reported as an expired token, and never as anything else.
#
# `AUTH` is a plain shell variable read by 44 later call sites; reassigning it here reaches all
# of them, which is why this is a function rather than 44 edits.
smoke_reauth() {
  local body status
  body=$(curl -s -w "\n%{http_code}" -X POST "$BASE/api/v1/auth/login" \
    -H "Content-Type: application/json" \
    -d "{\"email\":\"$SMOKE_ADMIN_EMAIL\",\"password\":\"$SMOKE_ADMIN_PASSWORD\"}")
  status="${body##*$'\n'}"
  body="${body%$'\n'*}"
  if [ "$status" != "200" ]; then
    return 1
  fi
  local fresh
  fresh=$(echo "$body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null || echo "")
  [ -n "$fresh" ] || return 1
  TOKEN="$fresh"
  AUTH="Authorization: Bearer $TOKEN"
  # …and OUTSIDE this shell. Nearly every call site reads the answer
  # (`BODY=$(smoke_curl …)`), which runs in a SUBSHELL: an assignment made there
  # dies with it, so the next call would use the dead token, re-login, and repeat —
  # measured live 2026-09-09 as three calls, three logins, `AUTH` never updated and
  # the retry budget never spent. A file is the only channel a subshell has back.
  if [ -n "${SMOKE_TOKEN_FILE:-}" ]; then
    printf '%s' "$TOKEN" > "$SMOKE_TOKEN_FILE" 2>/dev/null || true
  fi
  # The budget is spent where it is decided, for the same reason.
  if [ -n "${SMOKE_REAUTH_BUDGET_FILE:-}" ]; then
    local left
    left=$(cat "$SMOKE_REAUTH_BUDGET_FILE" 2>/dev/null || echo 0)
    printf '%s' "$(( left > 0 ? left - 1 : 0 ))" > "$SMOKE_REAUTH_BUDGET_FILE" 2>/dev/null || true
  fi
  return 0
}

# Every authenticated request goes through here, and the reason is a measurement.
#
# The access token lives TEN MINUTES by design (ADR-028: short access token, refresh token for
# renewal). A gate run takes 13-15. Before this existed, `smoke_reauth` was called from exactly
# ONE place — the analysis poll — and the other 54 authenticated calls carried whatever token
# section 3 had minted. Measured 2026-09-09 on a healthy stand: section 16h answered 401 and
# EIGHT assertions blamed review-service, then section 17 answered 401 three times and left two
# projects and a user behind. The same route with a fresh token answered 200 a minute later.
#
# So this is not a resilience nicety. A gate that reports its own inability to ask as the answer
# it received is the exact defect the gate exists to catch in the product, one layer out.
#
# ## Why retrying is safe here, and why the trigger is the ANSWER
#
# A 401 means the request was refused before doing anything, so re-sending it cannot duplicate
# work — that is what makes this safe on POST and DELETE alike, and why the trigger is the
# response rather than a clock. A clock would need to know the token's lifetime, which is the
# product's business and changes without telling the gate.
#
# ## What it does NOT do
#
# It does not notice a token that dies MID-request, and it does not help a call whose status
# nobody reads: three deletions in `drop_project`/`stop_agent` send their output to /dev/null
# under `|| true`, so a 401 there is indistinguishable from a successful delete no matter what
# this function does. Those are fixed at their own sites, not here.
#
# Usage: exactly like `curl`, minus the `-H "$AUTH"` — this adds it, because a retry that
# re-sent the caller's already-captured header would re-send the dead one.
smoke_curl() {
  local dump body rc code retried=0 had_errexit=0
  # RESTORE what the caller had, never assert what this function prefers. The first version
  # ended its critical section with a bare `set -e`, which switched errexit ON for every caller
  # that did not have it — and then `return "$rc"` on an unreachable host ended the whole
  # script instead of handing the status back. Caught by the test that reads the status.
  case $- in *e*) had_errexit=1 ;; esac
  # Pick up a token refreshed by an earlier call, including one made inside a
  # command substitution whose assignments never reached this shell.
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "$SMOKE_TOKEN_FILE" ]; then
    AUTH="Authorization: Bearer $(cat "$SMOKE_TOKEN_FILE")"
  fi
  dump=$(mktemp); body=$(mktemp)
  while : ; do
    # `set +e` around the call, not a condition: bash suspends `set -e` inside a condition and
    # the suspension propagates, so a multi-command step there loses its failures silently.
    set +e
    # The ONE bare `curl` that may carry `$AUTH`: this is the wrapper making the real
    # request. The sweep in test_every_authenticated_call_survives_the_token_dying.py
    # exempts it by shape — a mechanical migration once rewrote this very line into a
    # call to smoke_curl itself, which is infinite recursion no test would have run.
    curl -s -D "$dump" -H "$AUTH" "$@" > "$body"
    rc=$?
    if [ "$had_errexit" = "1" ]; then set -e; fi
    # The LAST status line: a redirect or a 100-continue leaves earlier ones in the dump.
    code=$(awk 'toupper($0) ~ /^HTTP\// { c = $2 } END { printf "%s", c }' "$dump" 2>/dev/null)
    case "$code" in
      401|403)
        local budget
        budget="${SMOKE_REAUTHS_LEFT:-0}"
        if [ -n "${SMOKE_REAUTH_BUDGET_FILE:-}" ] && [ -s "$SMOKE_REAUTH_BUDGET_FILE" ]; then
          budget=$(cat "$SMOKE_REAUTH_BUDGET_FILE")
        fi
        if [ "$retried" = "0" ] && [ "${budget:-0}" -gt 0 ] && smoke_reauth; then
          SMOKE_REAUTHS_LEFT=$(( budget - 1 ))
          retried=1
          continue
        fi
        ;;
    esac
    break
  done
  # `cat`, not `$(…)`: the body reaches the caller byte for byte, including the trailing newline
  # that `-w "\n%{http_code}"` call sites split on.
  cat "$body"
  rm -f "$dump" "$body"
  return "$rc"
}

# Say when a best-effort reclaim did NOT happen. A cleanup is allowed to fail without failing
# the gate — the product is not what broke — but it may not fail SILENTLY: debris is how a gate
# becomes something people stop running, and it accumulates invisibly by construction, because
# the next run creates its own and never looks at what the last one left.
#
# 2xx is done and 404 is done (already gone). Everything else is named, with the thing's id, so
# the reader can remove it by hand instead of discovering eight of them a month later.
#
# Usage: smoke_note_reclaim "<what>" "<http status>"
smoke_note_reclaim() {
  case "$2" in
    2??|404) return 0 ;;
  esac
  warn "could not reclaim $1 (HTTP $2)" "remove it by hand so the next run starts clean"
  return 0
}

# Every project this run creates is owned by this shell until its deletion is confirmed, and what
# is still owned when the shell exits is deleted then — however the run ended (smoke-projects.sh).
# shellcheck source=scripts/internal/smoke-projects.sh
source "$SCRIPT_DIR/smoke-projects.sh"
# And every machine it enrols, until it is revoked AND purged from the registry (smoke-machines.sh).
# shellcheck source=scripts/internal/smoke-machines.sh
source "$SCRIPT_DIR/smoke-machines.sh"

# Deleting and clearing a project run in the background (ADR-180). DELETE /projects/{id} and
# POST /projects/{id}/clear-data answer 202 once the project is marked; a deletion is finished when
# the project answers 404, a clear when the project carries no purge any more. Before ADR-180 the
# deletion answered 204 after deleting the row even when its graph purge had given up — 78 204 of
# 123 204 nodes left with no owner on 2026-09-28 — so "the request was accepted" is never read as
# "it is done" here.
SMOKE_PURGE_TIMEOUT="${SMOKE_PURGE_TIMEOUT:-300}"
SMOKE_PURGE_POLL="${SMOKE_PURGE_POLL:-2}"

# `smoke_project_purge` (a project's JSON on stdin) — "none"; the kind while the work runs; or
# "<kind>: <reason>" when a step stopped, in the product's words.
smoke_project_purge() {
  python3 -c '
import json, sys
try:
    project = json.load(sys.stdin)
except ValueError:
    print("unreadable project record")
    sys.exit(0)
purge = project.get("purge") if isinstance(project, dict) else None
if not isinstance(purge, dict) or not purge.get("kind"):
    print("none")
elif purge.get("error"):
    print(("%s: %s" % (purge["kind"], purge["error"])).replace("\n", " ")[:400])
else:
    print(purge["kind"])
' 2>/dev/null || echo "unreadable project record"
}

# `smoke_wait_purge <project id> <delete|clear>` — 0 once the purge is finished; 1 when it stopped
# or did not finish inside SMOKE_PURGE_TIMEOUT, with what the project last said in
# SMOKE_PURGE_LAST. A stopped step ends the wait at once: waiting longer cannot finish it.
smoke_wait_purge() {
  local pid="$1" kind="$2" out="" code="" deadline=""
  SMOKE_PURGE_LAST="not asked yet"
  deadline=$(( $(date +%s) + SMOKE_PURGE_TIMEOUT ))
  while :; do
    out=$(smoke_curl -s -w "\n%{http_code}" "$BASE/api/v1/projects/$pid" || printf '\n000')
    code="${out##*$'\n'}"
    if [ "$code" = "404" ]; then
      if [ "$kind" = "delete" ]; then return 0; fi
      SMOKE_PURGE_LAST="the project is gone (404) — a clear must keep it"
      return 1
    elif [ "$code" = "200" ]; then
      SMOKE_PURGE_LAST=$(printf '%s' "${out%$'\n'*}" | smoke_project_purge)
      if [ "$kind" = "clear" ] && [ "$SMOKE_PURGE_LAST" = "none" ]; then return 0; fi
      case "$SMOKE_PURGE_LAST" in *": "*) return 1 ;; esac
    else
      SMOKE_PURGE_LAST="GET /projects/$pid answered HTTP $code"
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then return 1; fi
    sleep "$SMOKE_PURGE_POLL"
  done
}

# ──────────────────────────────────────────
echo ""
echo "--- 4. Auth: login with wrong password ---"
STATUS=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE/api/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$SMOKE_ADMIN_EMAIL\",\"password\":\"definitely-not-the-password\"}")
assert_status "POST /auth/login (wrong pw)" "401" "$STATUS" ""

# ──────────────────────────────────────────
echo ""
echo "--- 4b. Auth: repeated failed sign-ins are limited ---"
# A throwaway e-mail fails until the gateway refuses it: past login_failure_rate_limit the
# sign-in answers 429 before state-service hashes anything, and the admin still signs in from
# the same address (OC-6.11). Straight at the gateway, and through the UI's nginx, where every
# person used to arrive as the ui container. The probe stops at 30 attempts: the stand's own
# limit (10/minute) is reached well before, and the address limit (60/minute) is not.
# Seen red with AI_COUNCIL_LOGIN_FAILURE_RATE_LIMIT=1000/minute on the stand's api-gateway:
# no 429 arrives within the probe.
smoke_sign_in_limit() {
  local road="$1" base="$2" email n code body admin
  email="sign-in-limit-$(date +%s)-$$-${road}@ai-council.local"
  for n in $(seq 1 30); do
    body=$(curl -s -w "\n%{http_code}" -X POST "$base/api/v1/auth/login" \
      -H "Content-Type: application/json" -d "{\"email\":\"$email\",\"password\":\"wrong-$n\"}")
    code="${body##*$'\n'}"
    [ "$code" = "429" ] && break
  done
  assert_status "POST /auth/login ($road): failed sign-ins past the limit are refused" "429" "$code" "${body%$'\n'*}"
  admin=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$base/api/v1/auth/login" \
    -H "Content-Type: application/json" \
    -d "{\"email\":\"$SMOKE_ADMIN_EMAIL\",\"password\":\"$SMOKE_ADMIN_PASSWORD\"}")
  assert_status "POST /auth/login ($road): another person from the same address signs in" "200" "$admin" ""
}
smoke_sign_in_limit gateway "$BASE"
smoke_sign_in_limit nginx "${SMOKE_UI_URL:-http://localhost}"

# ──────────────────────────────────────────
echo ""
echo "--- 5. Users: admin creates a user ---"
# Self-service ``POST /auth/register`` no longer exists (404 with a token, 401
# without one — the auth middleware answers before routing). These steps used to
# assert that dead contract, so two of them could never pass: a permanently red
# gate that everybody learns to skim past. Pinned here is what the API actually
# does today, including the part worth defending — that creating a user needs an
# admin.
RAND=$(python3 -c "import random,string; print(''.join(random.choices(string.ascii_lowercase,k=6)))")
REG_EMAIL="test-${RAND}@ai-council.local"
# Named once. The rights leg logs in as this user, and a second literal would let
# the two drift into a permanent declared skip that reads like a passing gate.
REG_PASSWORD="testpass123"
BODY=$(smoke_curl -s -X POST "$BASE/api/v1/admin/users" \
  -H "Content-Type: application/json" \
  -w "\n%{http_code}" \
  -d "{\"email\":\"$REG_EMAIL\",\"name\":\"Test User\",\"password\":\"$REG_PASSWORD\",\"role\":\"user\"}")
STATUS=$(echo "$BODY" | tail -n1)
BODY=$(echo "$BODY" | head -n-1)
assert_status "POST /admin/users" "201" "$STATUS" "$BODY"
assert_json "created user echoes its email" "d['email']" "$REG_EMAIL" "$BODY"
NEW_USER_ID=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null || echo "")

# ──────────────────────────────────────────
echo ""
echo "--- 6. Users: duplicate email, and no-token ---"
STATUS2=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE/api/v1/admin/users" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$REG_EMAIL\",\"name\":\"Dup\",\"password\":\"testpass123\",\"role\":\"user\"}")
assert_status "POST /admin/users (dup email)" "409" "$STATUS2" ""
STATUS3=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$BASE/api/v1/admin/users" \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"nobody-$RAND@ai-council.local\",\"name\":\"NoAuth\",\"password\":\"testpass123\",\"role\":\"user\"}")
assert_status "POST /admin/users (no token)" "401" "$STATUS3" ""

# ──────────────────────────────────────────
echo ""
echo "--- 7. Auth: GET /me ---"
BODY=$(smoke_curl -s "$BASE/api/v1/auth/me")
STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" "$BASE/api/v1/auth/me")
assert_status "GET /auth/me" "200" "$STATUS" "$BODY"
assert_json "/me returns email" "d['email']" "$SMOKE_ADMIN_EMAIL" "$BODY"

# ──────────────────────────────────────────
echo ""
echo "--- 8. Auth: request without token ---"
STATUS=$(curl -s -o /dev/null -w "%{http_code}" "$BASE/api/v1/projects")
assert_status "GET /projects (no auth)" "401" "$STATUS" ""

# ──────────────────────────────────────────
echo ""
echo "--- 9. Auth: request with bad token ---"
STATUS=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer invalid.token.here" "$BASE/api/v1/projects")
assert_status "GET /projects (bad token)" "401" "$STATUS" ""

# ──────────────────────────────────────────
echo ""
echo "--- 10. Projects: list ---"
BODY=$(smoke_curl -s "$BASE/api/v1/projects")
STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" "$BASE/api/v1/projects")
assert_status "GET /projects" "200" "$STATUS" "$BODY"

# ──────────────────────────────────────────
echo ""
echo "--- 11. Projects: create ---"
# Named once. The export leg asserts that the bundle names THIS project, and a
# second literal would drift into an assertion about a name nobody creates.
SMOKE_PROJECT_NAME="smoke-test"
BODY=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
  -d "{\"name\":\"$SMOKE_PROJECT_NAME\",\"repository_url\":\"$SMOKE_REPO_PATH\",\"language\":\"python\"}")
BODY2=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/projects" \
  -w "\n%{http_code}" \
  -d "{\"name\":\"smoke-test-2\",\"repository_url\":\"$SMOKE_REPO_PATH\",\"language\":\"python\"}")
STATUS=$(echo "$BODY2" | tail -n1)
assert_status "POST /projects" "201" "$STATUS" "$BODY"
PROJECT_ID=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null || echo "")
# Kept so the run cleans up after itself: every smoke run used to leave two
# projects (and, once the analysis gate below actually waits, a whole graph)
# behind, which is how a smoke test becomes something people stop running.
# NEVER ANALYSED, and the name says so because three separate authors have now
# assumed otherwise. It exists to carry the 201 assertion above and to be cleaned
# up; nothing starts an analysis on it (section 12 posts $PROJECT_ID). Two legs
# were handed it as "the project the analysis leg built" and got a truthful empty
# graph, and knowledge/note/7bef6aea records the same belief as fact. A leg that
# needs an analysed project takes $ANALYSED_PROJECT_ID, which only exists once one
# has completed.
UNANALYSED_PROJECT_ID=$(echo "$BODY2" | head -n-1 | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null || echo "")
smoke_own_project "${PROJECT_ID:-}" "$SMOKE_PROJECT_NAME"
smoke_own_project "${UNANALYSED_PROJECT_ID:-}" "smoke-test-2"
if [ -n "$PROJECT_ID" ]; then
  c yellow "  Project ID: $PROJECT_ID"
fi

# The control for the branch-freshness gate below, and it has to be taken HERE:
# by the time that section runs the project has already been swept, because step
# 2.6d of the analysis asks for a refresh of its own. That is the product working
# — and it is exactly why the control cannot live next to the assertion it guards.
# A project nothing has touched must say so, or "found" means nothing later.
if [ -n "$PROJECT_ID" ]; then
  BODY=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/branches/last-sync")
  assert_json "a never-swept project says so" "d.get('found')" "False" "$BODY"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 12. Analysis: start ---"
if [ -n "$PROJECT_ID" ]; then
  BODY=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/analysis" \
    -d "{\"project_id\":\"$PROJECT_ID\"}")
  STATUS=$(echo "$BODY" | python3 -c "import sys,json; d=json.load(sys.stdin); print('202' if 'job_id' in d else '500')" 2>/dev/null || echo "ERR")
  JOB_ID=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('job_id',''))" 2>/dev/null || echo "")
  if [ -n "$JOB_ID" ]; then
    c green "  PASS  POST /analysis (job=$JOB_ID)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  POST /analysis — no job_id in response"
    c red "        body: ${BODY:0:200}"
    FAIL=$((FAIL + 1))
  fi
else
  c yellow "  SKIP  Analysis (no project ID)"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 13. Analysis: an analysis that starts must FINISH ---"
# The one check in this file that needs no knowledge of how the pipeline works:
# a real analysis, through the real API, against the real services, has to reach
# COMPLETED. It is generic where a type gate is specific — it does not care
# WHETHER the run died on a decode error, a nondeterminism zombie, or a
# downstream service; it only asks whether the analysis finished.
#
# What it replaced: three 2-second polls followed by "the status string starts
# with a capital letter". That accepted PENDING, accepted FAILED, and on the
# 2026-08-18 incident would have printed "PASS Status is uppercase: ANALYZING"
# for every one of the thirty-three runs that never finished.
if [ -n "$JOB_ID" ]; then
  DEADLINE=$(( $(date +%s) + SMOKE_ANALYSIS_TIMEOUT ))
  FINAL_STATUS=""
  LAST_STATUS="?"
  LAST_PCT="?"
  LAST_LAYER="?"
  BODY=""
  # Set when the API answered with a status outside its own vocabulary: that is
  # already a recorded failure, so the timeout branch must not report a second.
  VOCAB_BROKEN=0
  # How many times the poll may re-issue an expired token before giving up. Bounded rather than
  # unlimited: a gate that re-authenticates forever turns "auth is broken" into "the analysis is
  # slow", which is the same substitution of causes this block exists to remove.
  REAUTHS_LEFT=${SMOKE_MAX_REAUTHS:-3}
  AUTH_DEAD=0
  while [ "$(date +%s)" -lt "$DEADLINE" ]; do
    BODY=$(smoke_curl -s -w "\n%{http_code}" "$BASE/api/v1/analysis/$JOB_ID")
    HTTP="${BODY##*$'\n'}"
    BODY="${BODY%$'\n'*}"
    # The token died mid-poll. Recover, and say so — a 401 body carries no `status`, so left
    # alone this arrives at the vocabulary check below as '?' and is reported as a defect of
    # the API. That is the wrong cause, printed with confidence.
    if [ "$HTTP" = "401" ] || [ "$HTTP" = "403" ]; then
      if [ "$REAUTHS_LEFT" -gt 0 ] && smoke_reauth; then
        REAUTHS_LEFT=$((REAUTHS_LEFT - 1))
        c yellow "  … admin token expired mid-analysis, re-issued (${REAUTHS_LEFT} left)"
        continue
      fi
      c red "  FAIL  GET /analysis/{id} — HTTP $HTTP and the token could not be re-issued"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - Analysis poll: auth expired and re-login failed (HTTP $HTTP)"
      AUTH_DEAD=1
      break
    fi
    LAST_STATUS=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('status','?'))" 2>/dev/null || echo "?")
    LAST_PCT=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('progress_percent',0))" 2>/dev/null || echo "?")
    LAST_LAYER=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('current_layer') or '-')" 2>/dev/null || echo "?")
    case " $SMOKE_KNOWN_STATUSES " in
      *" $LAST_STATUS "*) ;;
      *)
        c red "  FAIL  GET /analysis/{id} — unknown status '$LAST_STATUS'"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - Analysis status vocabulary: got '$LAST_STATUS'"
        VOCAB_BROKEN=1
        break
        ;;
    esac
    case "$LAST_STATUS" in
      COMPLETED|FAILED|CANCELLED) FINAL_STATUS="$LAST_STATUS"; break ;;
    esac
    c yellow "  … $LAST_STATUS ${LAST_PCT}% layer=$LAST_LAYER"
    sleep "$SMOKE_POLL_INTERVAL"
  done

  ERR_MSG=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('error_message') or '')" 2>/dev/null || echo "")

  if [ "$FINAL_STATUS" = "COMPLETED" ]; then
    c green "  PASS  Analysis reached COMPLETED (${LAST_PCT}%)"
    PASS=$((PASS + 1))

    # The one id a downstream leg may use when it needs a graph, and it is minted
    # HERE — inside the branch that has just seen COMPLETED — rather than beside
    # the project creation. That placement is the guarantee: a leg cannot be
    # handed a project that was never analysed, because on every other path this
    # variable does not exist and the leg takes its declared "no project id" skip.
    # Fail-closed, and the cost of the closed direction is one announced skip.
    ANALYSED_PROJECT_ID="$PROJECT_ID"

    # "Finished" is not "worked". An analysis can reach COMPLETED and build
    # NOTHING — a parser that saw no files, a storage step that wrote no nodes —
    # and the status alone cannot tell that apart from a healthy run. The graph
    # IS the product, so the gate asks for it. Measured on the carried fixture:
    # 62 nodes and 23 edges as /stats counts them (the pipeline's own log says 53
    # and 31 — it counts what it stored, /stats counts what the project holds, so
    # do not expect the two to agree). Edges are checked too, not just nodes: a
    # graph of isolated files is not an analysis of a codebase.
    STATS=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/stats" || echo "{}")
    NODES=$(echo "$STATS" | python3 -c "import sys,json; print(int(json.load(sys.stdin).get('total_nodes',0)))" 2>/dev/null || echo 0)
    EDGES=$(echo "$STATS" | python3 -c "import sys,json; print(int(json.load(sys.stdin).get('total_edges',0)))" 2>/dev/null || echo 0)
    if [ "$NODES" -gt 0 ] && [ "$EDGES" -gt 0 ]; then
      c green "  PASS  The analysis produced a graph ($NODES nodes, $EDGES edges)"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  Analysis reported COMPLETED but produced no graph (nodes=$NODES edges=$EDGES)"
      c red "        A green status over an empty graph is the same class of lie as"
      c red "        a run frozen at a layer: the product reports success and has"
      c red "        nothing to answer questions with."
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - Analysis completed with an empty graph (nodes=$NODES edges=$EDGES)"
    fi
    # The fixture carries one Rust crate (`ledger/`). A language whose layers do not run still has
    # its files in the graph — the filesystem scan writes a File for every file — so only Rust's
    # own labels say that its layers ran. Red when the analysis writes none: seen on a project
    # analysed before the Rust plugins were registered (`runner.create_plugin_manager`).
    RUST_GROUPS=$(echo "$STATS" | python3 -c "import sys,json; t=json.load(sys.stdin).get('nodes_by_type',{}); print(min(int(t.get('RustModule',0)), int(t.get('RustFile',0))))" 2>/dev/null || echo 0)
    if [ "$RUST_GROUPS" -gt 0 ]; then
      c green "  PASS  The fixture's Rust crate was analysed (RustModule and RustFile nodes)"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  The analysis built no Rust modules or files for the fixture's Rust crate"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - The analysis built no Rust modules or files for the fixture's crate"
    fi
    # The graph around ONE entity is a second promise, served by a different
    # branch of the same RPC (graph_view._ego_graph). That branch returned nodes
    # with empty ids and a hard-coded `edges: []` for as long as it existed — an
    # unusable picture that nothing reported, because a graph with no edges looks
    # like a graph that is merely sparse. It was fixed (AF-98) and checked ONCE,
    # by hand, through MCP; the UI could not reach it at all until AF-245. This
    # is what keeps it fixed.
    #
    # Two halves, and this fixture can only prove one of them:
    #
    #   NAMED  — every node the ego walk returns carries an id and a label.
    #            Provable on any graph, so it is a FAIL. Seen red by pointing
    #            START_FQN at a nonexistent entity (the control below is the
    #            same probe with the answer inverted).
    #   EDGES  — the neighbourhood carries relationships. Needs a graph with a
    #            dependency edge, and the carried fixture produces none at any
    #            level (see AF-302 and smoke-fixture/README.md). Reported as a
    #            WARN naming exactly what went unproven, never skipped silently.
    #
    # The start FQN and the level are both taken from what this run produced,
    # never written down: a literal would rot with the fixture and would fail as
    # "no edges" instead of "no such entity".
    EGO_LEVEL=""
    START_FQN=""
    EGO_EDGE_LEVEL=""
    for LVL in package module class; do
      LVL_GRAPH=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/graph?level=$LVL" || echo "{}")
      # Prefer a node that HAS an edge — the neighbourhood of a leaf makes an
      # empty answer the correct one, which proves nothing about the walk.
      CANDIDATE=$(echo "$LVL_GRAPH" | python3 -c "
import sys, json
try:
    payload = json.load(sys.stdin)
except Exception:
    payload = {}
edges = payload.get('edges') or []
nodes = payload.get('nodes') or []
if edges:
    print('edge\t' + edges[0]['source'])
elif nodes:
    print('node\t' + (nodes[0].get('fqn') or ''))
" 2>/dev/null || echo "")
      KIND=$(printf '%s' "$CANDIDATE" | cut -f1)
      FQN=$(printf '%s' "$CANDIDATE" | cut -f2)
      if [ "$KIND" = "edge" ] && [ -n "$FQN" ]; then
        EGO_LEVEL="$LVL"; START_FQN="$FQN"; EGO_EDGE_LEVEL="$LVL"
        break
      fi
    done

    # The whole-project graph returns a node only THROUGH an edge, so a fixture
    # with no dependency edge yields nothing to centre on. Search does not have
    # that constraint: it answers with entities, connected or not. The NAMED
    # half is then still provable — which is the half that matters most, because
    # an unnamed node is what AF-98 actually shipped.
    if [ -z "$START_FQN" ]; then
      for LBL in Class Function; do
        FOUND=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/search?label=$LBL&limit=1" || echo "{}")
        FQN=$(echo "$FOUND" | python3 -c "
import sys, json
try:
    results = json.load(sys.stdin).get('results') or []
except Exception:
    results = []
print(results[0].get('fqn') or '' if results else '')
" 2>/dev/null || echo "")
        if [ -n "$FQN" ]; then
          START_FQN="$FQN"
          EGO_LEVEL="class"
          break
        fi
      done
    fi

    if [ -n "$SMOKE_EGO_FQN" ]; then
      START_FQN="$SMOKE_EGO_FQN"
      EGO_LEVEL="${EGO_LEVEL:-class}"
      EGO_EDGE_LEVEL=""
      c yellow "  (SMOKE_EGO_FQN override: centring on $START_FQN)"
    fi

    if [ -n "$START_FQN" ]; then
      EGO=$(smoke_curl -s \
        --get --data-urlencode "start_fqn=$START_FQN" --data "level=$EGO_LEVEL" --data "depth=2" \
        "$BASE/api/v1/projects/$PROJECT_ID/graph" || echo "{}")
      EGO_NODES=$(echo "$EGO" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('nodes') or []))" 2>/dev/null || echo 0)
      EGO_EDGES=$(echo "$EGO" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('edges') or []))" 2>/dev/null || echo 0)
      EGO_NAMED=$(echo "$EGO" | python3 -c "
import sys, json
try:
    nodes = json.load(sys.stdin).get('nodes') or []
except Exception:
    nodes = []
# Empty ids/labels are the exact shape of the defect this guards.
print(sum(1 for n in nodes if n.get('id') and n.get('label')))
" 2>/dev/null || echo 0)

      if [ "$EGO_NODES" -gt 0 ] && [ "$EGO_NAMED" -eq "$EGO_NODES" ]; then
        c green "  PASS  The graph around one entity names every node it returns ($EGO_NAMED/$EGO_NODES at $EGO_LEVEL level)"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  Ego graph for $START_FQN ($EGO_LEVEL level) is not drawable"
        c red "        nodes=$EGO_NODES named=$EGO_NAMED edges=$EGO_EDGES"
        c red "        A node with no id and no label renders as an unnamed box; a"
        c red "        canvas of them is indistinguishable from a broken query. That"
        c red "        is the picture AF-98 fixed."
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - Ego graph not drawable (nodes=$EGO_NODES named=$EGO_NAMED edges=$EGO_EDGES)"
      fi

      if [ -n "$EGO_EDGE_LEVEL" ]; then
        if [ "$EGO_EDGES" -gt 0 ]; then
          c green "  PASS  The graph around one entity carries relationships ($EGO_EDGES edges)"
          PASS=$((PASS + 1))
        else
          c red "  FAIL  Ego graph for $START_FQN returned no edges, but $EGO_EDGE_LEVEL level has them"
          c red "        This is the 'edges: []' half of AF-98 returning."
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - Ego graph returned no edges for a node that has them"
        fi
      else
        warn "Ego-graph EDGES half went unproven" \
          "the carried fixture produces no dependency edge at package, module or class level, so only the NAMED half ran — see AF-302"
      fi

      # The control: an FQN that resolves to nothing must come back EMPTY, not
      # near-missed into some other entity. graph-service's resolver drops
      # leading segments looking for a unique suffix, so a plausible-looking
      # string would be silently "fixed" into a hit — which is why this one
      # shares no suffix with anything in the graph.
      ABSENT=$(smoke_curl -s \
        --get --data-urlencode "start_fqn=python_package/zzz-smoke-control.no.such.entity" \
        --data "level=$EGO_LEVEL" \
        "$BASE/api/v1/projects/$PROJECT_ID/graph" || echo "{}")
      ABSENT_NODES=$(echo "$ABSENT" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('nodes') or []))" 2>/dev/null || echo -1)
      if [ "$ABSENT_NODES" -eq 0 ]; then
        c green "  PASS  An entity that does not exist comes back empty (control)"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  A nonexistent FQN returned $ABSENT_NODES node(s)"
        c red "        An answer to a question nobody asked is worse than no answer:"
        c red "        the caller cannot tell it from the entity they named."
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - Nonexistent FQN resolved to $ABSENT_NODES node(s)"
      fi
    else
      c red "  FAIL  Ego-graph gate had nothing to centre on — the analysis produced no node"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - Ego-graph gate had no start FQN"
    fi
    # A completed run that still carries a message finished AND reported a
    # degradation. Whether that is a warning or a failure depends on ONE thing:
    # was the degraded step something this deployment actually asked for?
    #
    #   * nothing configured — an external analysis source that is simply absent
    #     cannot run, the pipeline says so, and that is a DECLARED skip. Warn.
    #   * configured and BROKEN — the deployment asked for it, the step ran, and
    #     it failed. The run reports COMPLETED and the findings are missing.
    #     That is the product's core promise quietly not being kept, and it fails
    #     the gate.
    #
    # The distinction is not cosmetic; it is the whole value of this branch: a
    # WARN does not change the exit code, so a configured step that broke under a
    # COMPLETED run would otherwise ship with one yellow line in a log nobody
    # re-reads (measured 2026-08-21, an external scanner that could not scan a
    # front end). A build that adds a scanner checks its scan in a leg of its own.
    if [ -n "$ERR_MSG" ]; then
      # Ask the product what it thinks is configured, rather than parsing the
      # message: a source list is a fact, and a substring match on an error text
      # is a guess that goes stale the first time the wording changes. The
      # project's own source list names every connected external analyser
      # (`kind: external`); an answer that cannot be read counts as none, so this
      # errs towards the warning.
      SOURCES=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/analysis-sources" || echo "{}")
      CONFIGURED=$(echo "$SOURCES" | python3 -c "
import sys, json
try:
    rows = (json.load(sys.stdin) or {}).get('sources') or []
except ValueError:
    rows = []
print(','.join(sorted(r.get('source_id', '?') for r in rows if r.get('kind') == 'external')))
" 2>/dev/null || echo "")
      if [ -n "$CONFIGURED" ]; then
        c red "  FAIL  Analysis completed, but a CONFIGURED step degraded"
        c red "        configured external sources: $CONFIGURED"
        c red "        cause: $ERR_MSG"
        c red "        This deployment asked for that step. It ran, it failed, and the"
        c red "        run still says COMPLETED — so the findings are missing and"
        c red "        nothing but this line says so."
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - Configured step degraded ($CONFIGURED): $ERR_MSG"
      else
        warn "Analysis completed with a degradation, and no external source is configured" \
             "$ERR_MSG"
      fi
    fi
  elif [ -n "$FINAL_STATUS" ]; then
    c red "  FAIL  Analysis ended $FINAL_STATUS instead of COMPLETED"
    c red "        cause: ${ERR_MSG:-<none reported — worse than a cause>}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - Analysis ended $FINAL_STATUS: ${ERR_MSG:-no cause reported}"
  elif [ "$VOCAB_BROKEN" -eq 0 ] && [ "$AUTH_DEAD" -eq 0 ]; then
    # `AUTH_DEAD` for the same reason as `VOCAB_BROKEN`: the auth branch has already recorded a
    # failure with its own cause, and falling through to here would print a SECOND one naming a
    # stuck pipeline. Two red blocks for one event, and the louder of them wrong.
    #
    # Never reached a terminal state inside the budget. THIS is the shape of the
    # 2026-08-18 outage: the pipeline had finished and the graph was written,
    # while the job row said ANALYZING forever because a workflow task could not
    # be decoded and Temporal retried it for days.
    c red "  FAIL  Analysis never finished within ${SMOKE_ANALYSIS_TIMEOUT}s"
    c red "        last seen: $LAST_STATUS ${LAST_PCT}% layer=$LAST_LAYER"
    c red "        a run stuck at a layer is the signature of a workflow that"
    c red "        cannot progress and cannot report — check the orchestrator log"
    c red "        for 'Failed activation' and the reconciliation sweep counters"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - Analysis stuck at $LAST_STATUS ${LAST_PCT}% (layer $LAST_LAYER) after ${SMOKE_ANALYSIS_TIMEOUT}s"
  fi
else
  c red "  FAIL  Analysis gate skipped — no job id to poll"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - Analysis gate had no job to poll"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 13b. Code: a file and a method open with their source ---"
#
# 2026-11-19: every file opened on the Code screen arrived without its source while every test was
# green; the owner found it by opening one. Right after the analysis, before any leg touches the tree.
# shellcheck source=scripts/internal/code-source-leg.sh
source "$SCRIPT_DIR/code-source-leg.sh"
code_source_leg "${ANALYSED_PROJECT_ID:-}"

# ──────────────────────────────────────────
echo ""
echo "--- 14. Branch freshness: a sweep that runs must leave a record ---"
# The promise (audit AF-204): branch overlays stay fresh WITHOUT anybody pressing
# a button, and what each pass did survives the pass. Before this, those numbers
# existed only inside the scheduled fire's return value — so the fire had to WAIT
# for every project it swept, which on the live stand took about an hour against
# an hourly interval and made the schedule's SKIP policy drop the next fire.
#
# The chain this asserts is the whole one: a pass runs -> it journals a row ->
# state-service stores it (migration 051) -> the gateway reads it back. Break any
# link and `found` stays false; nothing else anywhere would say so.
#
# It drives the pass through the BUTTON rather than the schedule, because the
# button starts the same `SyncBranchesWorkflow` and writes the same row, and it
# is reachable over HTTP. What that leaves uncovered is stated rather than
# implied: this gate does not prove the SCHEDULED fire returns without waiting
# for its children — triggering a Temporal schedule needs more than the API.
if [ -n "$PROJECT_ID" ]; then
  # The control lives at project creation (section 11): "a never-swept project
  # says so". It cannot live here, because the analysis has already swept this
  # one.
  if [ "${SMOKE_SKIP_BRANCH_SYNC:-0}" = "1" ]; then
    # The knob that turns this section red, and the reason it is trusted. Skipping
    # the button leaves the row the ANALYSIS wrote, so `found` stays true — and the
    # trigger assertion below fails, which is the point: it proves the gate reads
    # the LATEST pass and reports honestly what started it, rather than answering
    # yes to any row it can find.
    c yellow "  SKIP  branch sweep (SMOKE_SKIP_BRANCH_SYNC=1) — the trigger check must FAIL"
  else
    SYNC_BODY=$(smoke_curl -s -w "\n%{http_code}" -X POST \
      "$BASE/api/v1/projects/$PROJECT_ID/branches/sync" 2>/dev/null || echo "")
    STATUS="${SYNC_BODY##*$'\n'}"
    SYNC_BODY="${SYNC_BODY%$'\n'*}"
    assert_status "POST /projects/{id}/branches/sync" "200" "$STATUS" "$SYNC_BODY"
    # Since ADR-168 a pass that failed is a 200 whose body says so, with its cause — the
    # route worked, the pass did not. The status alone would pass a dead pass, and the row
    # below would too: a failed pass journals itself under the same trigger.
    assert_json "the pass did not fail" "d.get('failed')" "False" "$SYNC_BODY"
  fi

  BODY=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/branches/last-sync")
  assert_json "the pass left a record" "d.get('found')" "True" "$BODY"
  # The trigger, not the counters. A pass that could resolve NOTHING still
  # journals — that is the case that matters most, because a project which never
  # sweeps must not read as fresh, so zeros here are a real answer rather than a
  # weak one. What must be true is WHOSE pass this row is: the button just ran,
  # and the screen distinguishes a human's click from system freshness.
  assert_json "the record names what started it" "d.get('trigger')" "manual" "$BODY"
else
  c red "  FAIL  Branch freshness gate skipped — no project id"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - Branch freshness gate had no project"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 15. Jobs: list ---"
if [ -n "$PROJECT_ID" ]; then
  BODY=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/jobs")
  STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" "$BASE/api/v1/projects/$PROJECT_ID/jobs")
  assert_status "GET /projects/{id}/jobs" "200" "$STATUS" "$BODY"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 15b. Agent impediments: a count nobody measured must not read as health ---"
# The admin's only view of what unattended host jobs could NOT do (ADR-055). Two
# fields carry the whole meaning, and the hop between the producer and this body has
# silently eaten five fields in this repository's history — a `response_model` drops
# an undeclared key with no error and no failing test, so the check is here rather
# than only in unit tests written by the same hand as the schema.
#
# The invariant asserted is the one the panel was built for: a horizon exists exactly
# when the population does. `runs_examined == 0` means no run could answer, and then
# there is no window to name; a non-zero count over rows whose `started_at` is NOT
# NULL in both journals must produce one. The two moving together is what stops
# "nothing was refused" from being printed over runs nobody ever looked at.
#
# The count invariant below is asserted over the OBSERVED half of the list only — see
# the comment above it for the measurement that forced that.
#
# TO SEE IT RED, and it takes TWO knobs because they reach different halves:
#   * the PATH knob — SMOKE_IMPEDIMENTS_PATH=/api/v1/admin/no-such-panel — reddens
#     the status and the two presence checks. Run: 0 PASS / 4 FAIL.
#   * it does NOT reach the two value invariants. On an install whose journal is
#     entirely unmeasured the live body is all zeros, and `(0>0) == (0>0)` with an
#     empty list holds identically — so a live run cannot tell a working panel from
#     one that measured nothing. Those two are held instead by
#     `TestTheImpedimentHorizonMustAgreeWithItsCount` in
#     tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py,
#     which feeds this section the contradictory BODIES. Seen red by deleting the
#     invariant from this file: exactly those two tests failed, the other two stayed
#     green. (The gap was found by a peer session reading the first version of this
#     comment, which claimed more than its knob proved.)
IMPEDIMENTS_PATH="${SMOKE_IMPEDIMENTS_PATH:-/api/v1/admin/agent-impediments}"
BODY=$(smoke_curl -s "$BASE$IMPEDIMENTS_PATH")
STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" "$BASE$IMPEDIMENTS_PATH")
assert_status "GET /admin/agent-impediments" "200" "$STATUS" "$BODY"
assert_json "the denominator crosses the gateway" \
  "'runs_examined' in d" "True" "$BODY"
assert_json "the horizon crosses the gateway" \
  "'examined_since_seconds' in d" "True" "$BODY"
# Both invariants below index the body rather than `.get`-with-a-default: a default
# lets the expression answer True over a body that carries none of these keys, so the
# knob's 404 would leave them green and only the two presence checks would fire. An
# assertion that can be satisfied without reaching the subject is not one.
assert_json "a horizon exists exactly when a measured population does" \
  "('runs_examined' in d and 'examined_since_seconds' in d) and (d['runs_examined'] > 0) == (d['examined_since_seconds'] > 0)" \
  "True" "$BODY"
# The denominator counts rows that could have answered THIS question, and only the
# runner's OBSERVATIONS are in that population. A self-report (section 15c) is a
# sentence an agent typed about itself: it needs no run to have been examined, and
# `runs_examined` is not its denominator. Measured 2026-09-10 on this stand — one
# self-report left by a peer session, `runs_examined: 0` — the old form went red and
# accused the panel of printing over runs nobody looked at, which is the one thing it
# was not doing. The discriminator is the one section 15c already uses: an observation
# carries `refused_tools`, a report carries `reported_by` and none.
assert_json "an unmeasured population lists no OBSERVED impediment" \
  "('impediments' in d and 'runs_examined' in d) and (d['runs_examined'] > 0 or not [i for i in d['impediments'] if i.get('refused_tools')])" \
  "True" "$BODY"

# ──────────────────────────────────────────
echo ""
echo "--- 15c. An agent can say what it could not do, and an operator sees it ---"
# The ACTIVE half of the same page (ADR-055). 15b above can pass over an install
# where nothing ever ran: all-zero body, empty list, every invariant satisfied. So
# it cannot see this half at all — the only way to know an agent's words reach a
# human is to send some and go and look.
#
# The promise: an unattended agent that hits a wall can report it WITHOUT an admin
# token, and what it wrote reaches the operator's page still distinguishable from
# what the runner merely observed. Both halves matter. If the reporting route ever
# inherits the admin gate, the population it exists for is silently dropped; if the
# two kinds merge into one list, a sentence a model typed becomes indistinguishable
# from a fact a machine measured, which is the collapse the feature exists to end.
#
# The dismissal at the end is BOTH the cleanup and an assertion. Leaving the row
# behind would grow the operator's page by one on every release, and a page that
# fills with debris stops being read — so the tidy-up is the thing that makes the
# rest of this section repeatable, and it is checked rather than assumed.
#
# TO SEE IT RED — three knobs, reaching three different halves:
#   * SMOKE_REPORTS_PATH=/api/v1/agent-impediments/no-such-route — the write never
#     lands: the POST status and every assertion after it go red.
#   * delete the four `reported_by=item.…` lines from
#     services/api-gateway/src/api_gateway/routes/agent_impediments.py — the write
#     still succeeds, the row still appears, and only "still says who said it" and
#     "distinguishable from an observation" go red. That is the field-dropping hop
#     this repository has lost five fields to, and it is the reason the section
#     asserts the CONTENT rather than the count.
#   * point the DELETE at an id nothing holds — "dismissed" comes back False and the
#     cleanup assertion goes red without touching anything else.
REPORTS_PATH="${SMOKE_REPORTS_PATH:-/api/v1/agent-impediments/reports}"
# Unique per run, so a leftover row from a previous run can never satisfy this one —
# an assertion that passes on somebody else's data is not an assertion.
IMPEDIMENT_MARKER="e2e-smoke-$$-$(date +%s)"
BODY=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE$REPORTS_PATH" \
  -d "{\"reported_by\":\"e2e-smoke\",\"subject\":\"release gate\",\"could_not\":\"$IMPEDIMENT_MARKER\",\"worked_around\":\"nothing — this is the gate itself\",\"would_unblock\":\"nothing; the report is the subject\"}")
STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" "$BASE$REPORTS_PATH" \
  -d "{\"reported_by\":\"e2e-smoke\",\"subject\":\"release gate\",\"could_not\":\"$IMPEDIMENT_MARKER-probe\",\"worked_around\":\"nothing\",\"would_unblock\":\"nothing\"}")
assert_status "POST /agent-impediments/reports" "201" "$STATUS" "$BODY"
REPORT_ID=$(echo "$BODY" | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null || echo "")
assert_json "the store hands back an id the agent can quote" \
  "'yes' if str(d.get('id','')).strip() else 'no'" "yes" "$BODY"

BODY=$(smoke_curl -s "$BASE$IMPEDIMENTS_PATH")
# The agent's OWN sentence, not merely a row: a listing that grew by one proves the
# insert, and says nothing about whether the words survived the gateway's schema.
assert_json "the agent's own words reach the operator's page" \
  "'yes' if any(i.get('could_not') == '$IMPEDIMENT_MARKER' for i in d.get('impediments',[])) else 'no'" \
  "yes" "$BODY"
assert_json "the report still says who said it" \
  "'yes' if any(i.get('could_not') == '$IMPEDIMENT_MARKER' and str(i.get('reported_by','')).strip() for i in d.get('impediments',[])) else 'no'" \
  "yes" "$BODY"
# `reported_by` is the discriminator the screen branches on. Without it a sentence a
# model typed and an observation nobody wrote arrive in the same shape.
assert_json "a report is distinguishable from a runner observation" \
  "'yes' if any(i.get('could_not') == '$IMPEDIMENT_MARKER' and not i.get('refused_tools') and str(i.get('reported_by','')).strip() for i in d.get('impediments',[])) else 'no'" \
  "yes" "$BODY"

# Cleanup, asserted rather than assumed — see the note above. Both rows created here
# go: the probe row is found by its own marker suffix.
BODY=$(smoke_curl -s -X DELETE "$BASE$IMPEDIMENTS_PATH/reports/$REPORT_ID")
assert_json "an operator can take a handled report off the page" \
  "str(d.get('dismissed'))" "True" "$BODY"
BODY=$(smoke_curl -s "$BASE$IMPEDIMENTS_PATH")
PROBE_ID=$(echo "$BODY" | python3 -c "
import sys, json
d = json.load(sys.stdin)
for i in d.get('impediments', []):
    if i.get('could_not') == '$IMPEDIMENT_MARKER-probe':
        print(i.get('report_id', ''))
        break
" 2>/dev/null || echo "")
[ -n "$PROBE_ID" ] && smoke_curl -s -o /dev/null -X DELETE "$BASE$IMPEDIMENTS_PATH/reports/$PROBE_ID"
BODY=$(smoke_curl -s "$BASE$IMPEDIMENTS_PATH")
assert_json "the smoke leaves no report behind" \
  "'yes' if not any(str(i.get('could_not','')).startswith('$IMPEDIMENT_MARKER') for i in d.get('impediments',[])) else 'no'" \
  "yes" "$BODY"

# ──────────────────────────────────────────
echo ""
echo "--- 15d. Host jobs: a job sent to the host worker is taken and answered ---"
# Every section above reaches a service compose runs. A family of jobs does not: ticket
# distillation, document ingestion, the review groups and the second pass, the knowledge
# review and branch-name suggestions all go to `ai-council-agent-jobs`, and only
# the agent-job-worker on the HOST takes from that queue — started by hand, outside compose
# (docs/agent-job-worker-deploy.md). Measured 2026-09-15 on the development stand: it had been
# down since 2026-09-11, 325 ticket distillations were dropped at the queue, and this gate
# stayed green the whole time, because no section sent that worker anything.
#
# One job stands for the family: `POST /tasks/suggest-branch-name`. It is the host job a person
# waits on inline, so it answers here rather than on a schedule, and it writes nothing — no
# task, no knowledge, nothing to clean up. It runs in the same worker process as every other
# host job, so an absent worker fails it exactly as it fails a distillation.
#
# Two ways to be broken, one marker each:
#   host-jobs[a-worker-took-it]       anything but 200. An absent worker comes back as 503
#                                     after the one-minute pickup budget, and the server's own
#                                     sentence names the worker and how to start it — printed
#                                     whole below, not paraphrased.
#   host-jobs[the-answer-is-a-name]   200 with an empty name: a worker took the job and handed
#                                     back nothing a person could use.
#
# There is NO skip, deliberately. The section exists for the install whose worker is missing,
# and a skip keyed on "is the worker there?" would switch it off exactly where the defect lives.
#
# SEEN RED 2026-09-16, live, with the host worker stopped by the tree's owner. The first red run
# caught a defect one layer above this section, of exactly the kind it exists to catch: the
# server answered `branch-name generation timed out — try again` — its OWN clock — because the
# RPC's inline wait and the queue's pickup budget are both 60 s and tie, so our timer beat the
# workflow's verdict and the cause died one hop from the dialog. Fixed in the servicer with a
# short verdict window; the second run printed the sentence this section is here for:
#   branch-name generation failed: OutOfBandUnreached: no agent-job-worker took
#   run_suggest_branch_name within 60 s — the host agent-job-worker is not running;
#   start it on the Council host (docs/agent-job-worker-deploy.md)
#
# The curl limit sits above the gateway's own transport deadline for this call
# (`deadline_for_budget(SUGGEST_BRANCH_NAME_BUDGET_SECONDS)`), so the gateway always answers
# first and its sentence reaches this log instead of curl's timeout. The relation — not the
# number — is pinned in tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py.
#
# TO SEE IT RED: stop the host agent-job-worker and run the gate. `host-jobs[a-worker-took-it]`
# goes red about a minute into this section, with the worker named.
HOST_JOB_MAX_TIME="${SMOKE_HOST_JOB_MAX_TIME:-150}"
HOST_JOB_BODY_FILE=$(mktemp)
HOST_JOB_STATUS=$(smoke_curl -s -o "$HOST_JOB_BODY_FILE" -w "%{http_code}" --max-time "$HOST_JOB_MAX_TIME" \
  -X POST -H "Content-Type: application/json" \
  -d '{"task_title":"Show the release gate result on the dashboard"}' \
  "$BASE/api/v1/tasks/suggest-branch-name" 2>/dev/null || true)
HOST_JOB_BODY=$(cat "$HOST_JOB_BODY_FILE" 2>/dev/null || true)
rm -f "$HOST_JOB_BODY_FILE"
if [ "$HOST_JOB_STATUS" = "200" ]; then
  c green "  PASS  host-jobs[a-worker-took-it]: a job sent to the host worker came back answered (HTTP 200)"
  PASS=$((PASS + 1))
  assert_json "host-jobs[the-answer-is-a-name]: the answer is a branch name, not an empty string" \
    "'named' if str(d.get('branch_name') or '').strip() else 'empty'" "named" "$HOST_JOB_BODY"
else
  HOST_JOB_SAYS=$(printf '%s' "$HOST_JOB_BODY" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("detail") or "")' 2>/dev/null || true)
  if [ -z "$HOST_JOB_SAYS" ]; then
    HOST_JOB_SAYS="${HOST_JOB_BODY:0:300}"
  fi
  if [ -z "$HOST_JOB_SAYS" ]; then
    HOST_JOB_SAYS="nothing — no answer within ${HOST_JOB_MAX_TIME} s"
  fi
  c red "  FAIL  host-jobs[a-worker-took-it]: expected 200, got ${HOST_JOB_STATUS:-no status}"
  c red "        the server said: $HOST_JOB_SAYS"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - host-jobs[a-worker-took-it]: HTTP ${HOST_JOB_STATUS:-none}: $HOST_JOB_SAYS"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 15e. Host processes and the model: both are scraped, and the model answers a check ---"
# RN-1.0. 15d proves a job reaches the host worker. It cannot say whether Prometheus sees the two
# host processes that spawn claude, nor whether a model answers through them — System health's
# «Claude CLI» tab exists for exactly that, and this section asks it the way that tab does.
#
#   host-processes[scraped]      GET /admin/system-health/host-processes: Prometheus answered, and
#                                claude-bridge and agent-job-worker both answered their scrape.
#                                Red names the process, or Prometheus' own reason.
#   connection-check[answered]   POST /admin/system-health/connection-check: 200 with the verdict
#                                `answered` — one real `claude -p` through the host worker reached
#                                a model that wrote back. Red prints the verdict and its words, or
#                                the server's sentence when the check could not run.
#
# No skip, as for 15d. The check spends one call of the installation's model; it is the one thing
# on that tab a person starts and waits on.
#
# The curl limit sits above the gateway's transport deadline for the check
# (`deadline_for_budget(CONNECTION_CHECK_BUDGET_SECONDS)`); the relation is pinned in
# tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py.
#
# TO SEE IT RED: stop claude-bridge — host-processes[scraped] names it and the check stays green;
# stop the agent-job-worker — both go red, the check with the worker named.
# To see this red, omit the terminal inventory page in state-service.
FORGE_REPORT=$(smoke_curl -fsS --max-time 50 -X POST "$BASE/api/v1/admin/system-health/forge-destinations" || true)
if python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("complete") is not True)' <<<"$FORGE_REPORT"; then
  c green "  PASS  forge-destinations[complete]: read every page and checked DNS"
  PASS=$((PASS + 1))
else
  c red "  FAIL  forge-destinations[complete]: no complete report (System health → Data)"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - forge-destinations[complete]: no complete report"
fi
HOST_CHECK_MAX_TIME="${SMOKE_HOST_CHECK_MAX_TIME:-150}"
HOSTS_BODY=$(smoke_curl -s --max-time 20 "$BASE/api/v1/admin/system-health/host-processes" 2>/dev/null || true)
HOSTS_SAY=$(printf '%s' "$HOSTS_BODY" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    print("no report: the route did not answer with JSON")
    sys.exit()
if not d.get("reachable"):
    print("Prometheus did not answer: " + str(d.get("unreachable_reason") or ""))
    sys.exit()
up = {p.get("process") for p in d.get("processes", []) if p.get("scrape_up")}
missing = sorted({"claude-bridge", "agent-job-worker"} - up)
print("both answer" if not missing else "not answering their scrape: " + ", ".join(missing))
' 2>/dev/null || echo "no report")
if [ "$HOSTS_SAY" = "both answer" ]; then
  c green "  PASS  host-processes[scraped]: Prometheus scrapes claude-bridge and agent-job-worker, and both answer"
  PASS=$((PASS + 1))
else
  c red "  FAIL  host-processes[scraped]: $HOSTS_SAY"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - host-processes[scraped]: $HOSTS_SAY"
fi
CHECK_BODY_FILE=$(mktemp)
CHECK_STATUS=$(smoke_curl -s -o "$CHECK_BODY_FILE" -w "%{http_code}" --max-time "$HOST_CHECK_MAX_TIME" \
  -X POST "$BASE/api/v1/admin/system-health/connection-check" 2>/dev/null || true)
CHECK_BODY=$(cat "$CHECK_BODY_FILE" 2>/dev/null || true)
rm -f "$CHECK_BODY_FILE"
CHECK_SAYS=$(printf '%s' "$CHECK_BODY" | CHECK_STATUS="$CHECK_STATUS" python3 -c '
import json, os, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    d = {}
status = os.environ.get("CHECK_STATUS") or "none"
if status != "200":
    print("HTTP " + status + ": " + str(d.get("detail") or "no sentence"))
    sys.exit()
if d.get("verdict") == "answered":
    print("answered by " + (", ".join(d.get("answered_by") or []) or "an unnamed model"))
    sys.exit()
print(str(d.get("verdict") or "no verdict") + ": " + str(d.get("reason") or ""))
' 2>/dev/null || echo "no answer within ${HOST_CHECK_MAX_TIME} s")
case "$CHECK_SAYS" in
  "answered by "*)
    c green "  PASS  connection-check[answered]: the model answered through the host worker ($CHECK_SAYS)"
    PASS=$((PASS + 1))
    ;;
  *)
    c red "  FAIL  connection-check[answered]: $CHECK_SAYS"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - connection-check[answered]: $CHECK_SAYS"
    ;;
esac

# ──────────────────────────────────────────
echo ""
echo "--- 16. Query ---"
if [ -n "$PROJECT_ID" ]; then
  BODY=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/query" \
    -d "{\"project_id\":\"$PROJECT_ID\",\"question\":\"What is this project about?\"}")
  STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" "$BASE/api/v1/query" \
    -d "{\"project_id\":\"$PROJECT_ID\",\"question\":\"What is this project about?\"}")
  assert_status "POST /query" "200" "$STATUS" "$BODY"
  # A 200 alone proved nothing: the route answered 200 with an empty string for as long as it
  # existed. Since ADR-072 the answer IS the product of this endpoint — retrieved evidence, no
  # synthesis — so the shape it promises is asserted here. `sources` may legitimately be empty on
  # a project with a thin graph; `answer` may not be, because the empty case has its own sentence.
  assert_json "/query answers with text" "'yes' if (d.get('answer') or '').strip() else 'no'" "yes" "$BODY"
  assert_json "/query declares its sources list" "str(type(d.get('sources')))" "<class 'list'>" "$BODY"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16b. Workspace: an answer whose turn is dead ---"
#
# The only step in this gate that drives a WORKSPACE turn, and the reason it
# exists is that nothing else could. Everything above proves a hop behaves as
# its author expected against a double of the next hop; a workspace turn needs
# a VM, so it had no test that crossed those seams at all. That is where its
# defects have lived: on 2026-08-20 a person answered a question card, got a
# 200 and a green tick, and nothing ever happened — the agent had replied "no
# active runner" and the sentence was thrown away one hop from them, while
# every unit test stayed green because every double said "delivered".
#
# The VM here is `scripts/internal/fake-agent/fake_agent.py`: a real enrolment,
# the real ControlChannel protocol, scripted answers. It raises a question and
# then forgets its runner WITHOUT disconnecting — so the turn has no terminal
# row, the card stays answerable, and the answer meets exactly the state that
# incident was in.
#
# Two assertions, and the second is the load-bearing one:
#   * the answer is not reported as delivered (the agent said otherwise);
#   * it is not lost either — it becomes a turn of its own.
# shellcheck source=scripts/internal/browser-transcript-leg.sh
source "$SCRIPT_DIR/browser-transcript-leg.sh"
# shellcheck source=scripts/internal/transcript-leg.sh
# The API half of the same transcript: `transcript_assertions`, called from inside
# `workspace_answer_leg`, so it has to be sourced before that function runs.
source "$SCRIPT_DIR/transcript-leg.sh"
# shellcheck source=scripts/internal/browser-overflow-leg.sh
source "$SCRIPT_DIR/browser-overflow-leg.sh"
# shellcheck source=scripts/internal/browser-knowledge-search-leg.sh
source "$SCRIPT_DIR/browser-knowledge-search-leg.sh"
# shellcheck source=scripts/internal/browser-pages-leg.sh
source "$SCRIPT_DIR/browser-pages-leg.sh"
# shellcheck source=scripts/internal/commit-timeline-leg.sh
source "$SCRIPT_DIR/commit-timeline-leg.sh"
# shellcheck source=scripts/internal/session-feed-leg.sh
source "$SCRIPT_DIR/session-feed-leg.sh"
# shellcheck source=scripts/internal/stand-sweep-leg.sh
# Sourced HERE and not beside the sections further down: this leg is called from INSIDE
# `workspace_answer_leg`, and that function runs before those lines are reached. A leg
# sourced too late is `command not found` — 127 under `set -euo pipefail`, which ends the
# whole gate mid-sentence. Measured 2026-09-15: the run died right after 16m and the ten
# sections after it never executed.
source "$SCRIPT_DIR/stand-sweep-leg.sh"
# shellcheck source=scripts/internal/rights-leg.sh
source "$SCRIPT_DIR/rights-leg.sh"
# shellcheck source=scripts/internal/publish-leg.sh
source "$SCRIPT_DIR/publish-leg.sh"
# shellcheck source=scripts/internal/export-leg.sh
source "$SCRIPT_DIR/export-leg.sh"
# shellcheck source=scripts/internal/knowledge-read-leg.sh
source "$SCRIPT_DIR/knowledge-read-leg.sh"
# shellcheck source=scripts/internal/crosslingual-leg.sh
source "$SCRIPT_DIR/crosslingual-leg.sh"
# shellcheck source=scripts/internal/schema-entry-leg.sh
source "$SCRIPT_DIR/schema-entry-leg.sh"
# shellcheck source=scripts/internal/fast-forward-leg.sh
source "$SCRIPT_DIR/fast-forward-leg.sh"
# shellcheck source=scripts/internal/branch-writes-leg.sh
source "$SCRIPT_DIR/branch-writes-leg.sh"
# shellcheck source=scripts/internal/commit-reads-leg.sh
source "$SCRIPT_DIR/commit-reads-leg.sh"
# shellcheck source=scripts/internal/revision-writes-leg.sh
source "$SCRIPT_DIR/revision-writes-leg.sh"
# shellcheck source=scripts/internal/defect-register-leg.sh
source "$SCRIPT_DIR/defect-register-leg.sh"
# shellcheck source=scripts/internal/origin-line-leg.sh
source "$SCRIPT_DIR/origin-line-leg.sh"
# shellcheck source=scripts/internal/convention-identity-leg.sh
source "$SCRIPT_DIR/convention-identity-leg.sh"
# shellcheck source=scripts/internal/hooks-install-leg.sh
source "$SCRIPT_DIR/hooks-install-leg.sh"
# shellcheck source=scripts/internal/agent-leg-lib.sh
source "$SCRIPT_DIR/agent-leg-lib.sh"
# shellcheck source=scripts/internal/codex-leg.sh
source "$SCRIPT_DIR/codex-leg.sh"
# shellcheck source=scripts/internal/qwen-leg.sh
source "$SCRIPT_DIR/qwen-leg.sh"
# shellcheck source=scripts/internal/grok-leg.sh
source "$SCRIPT_DIR/grok-leg.sh"
# shellcheck source=scripts/internal/hermes-leg.sh
source "$SCRIPT_DIR/hermes-leg.sh"
# shellcheck source=scripts/internal/plugin-leg.sh
source "$SCRIPT_DIR/plugin-leg.sh"
# shellcheck source=scripts/internal/antigravity-leg.sh
source "$SCRIPT_DIR/antigravity-leg.sh"
# shellcheck source=scripts/internal/gemini-cli-leg.sh
source "$SCRIPT_DIR/gemini-cli-leg.sh"
# shellcheck source=scripts/internal/crush-leg.sh
source "$SCRIPT_DIR/crush-leg.sh"
# shellcheck source=scripts/internal/dsh-leg.sh
source "$SCRIPT_DIR/dsh-leg.sh"
# shellcheck source=scripts/internal/copilot-leg.sh
source "$SCRIPT_DIR/copilot-leg.sh"
# shellcheck source=scripts/internal/factory-leg.sh
source "$SCRIPT_DIR/factory-leg.sh"
# shellcheck source=scripts/internal/codebuddy-leg.sh
source "$SCRIPT_DIR/codebuddy-leg.sh"
# shellcheck source=scripts/internal/goose-leg.sh
source "$SCRIPT_DIR/goose-leg.sh"
# shellcheck source=scripts/internal/kimi-leg.sh
source "$SCRIPT_DIR/kimi-leg.sh"
# shellcheck source=scripts/internal/junie-leg.sh
source "$SCRIPT_DIR/junie-leg.sh"
# shellcheck source=scripts/internal/cline-leg.sh
source "$SCRIPT_DIR/cline-leg.sh"
# shellcheck source=scripts/internal/vscode-leg.sh
source "$SCRIPT_DIR/vscode-leg.sh"
# shellcheck source=scripts/internal/signin-agents-leg.sh
source "$SCRIPT_DIR/signin-agents-leg.sh"
# shellcheck source=scripts/internal/mr-sweep-leg.sh
source "$SCRIPT_DIR/mr-sweep-leg.sh"
# shellcheck source=scripts/internal/review-lines-leg.sh
source "$SCRIPT_DIR/review-lines-leg.sh"


workspace_answer_leg() {
  local repo_path="$1"
  # Initialised, not merely declared: `local x` leaves x UNSET, and this file
  # runs under `set -u`, so a cleanup helper reading one of these on an early
  # exit dies with "unbound variable" — before it cleans anything up.
  local project_id="" vm_json="" vm_id="" vm_token="" task_id="" prid=""
  local answer_body="" answer_code="" agent_pid="" agent_log="" status="" i=""
  local stands=""

  # Its OWN project, on the git-backed fixture. The analysed project cannot back
  # a workspace task: its fixture is deliberately not a git repository, and the
  # local provider builds a git bundle from the working tree.
  project_id=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/projects" \
    -d "{\"name\":\"smoke-workspace\",\"repository_url\":\"$repo_path\",\"language\":\"python\"}" \
    | python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" 2>/dev/null || echo "")
  if [ -z "$project_id" ]; then
    warn "could not create the workspace smoke project" "workspace answer leg skipped"
    return 0
  fi
  smoke_own_project "$project_id" "smoke-workspace"

  # Every exit below goes through these two, or the run leaves a project (and
  # its graph partition) behind — the debris that makes people stop running a
  # gate.
  #
  # EVERY command here is status-safe, and that is not defensive style. This
  # file runs under `set -euo pipefail`, so a non-zero status inside a cleanup
  # helper can end the SCRIPT: `kill` on a process that already died, `wait` on
  # one we just signalled (143, or whatever it exited with).
  #
  # Measured on bash 5.2.21, because the precise rule is narrower than it looks
  # and this comment used to state it wrongly:
  #   * a plain failing command ends the script AT THAT LINE — the next line of
  #     the function never runs;
  #   * a `[ -n "$x" ] && …` guard whose test is false does NOT, mid-function:
  #     POSIX suppresses `-e` for every element of an AND-OR list but the last,
  #     and the trailing `return 0` IS reached;
  #   * …unless such a guard is the LAST command of the function, in which case
  #     the function returns 1 and the plain call ends the script.
  # So the rule to hold is: no function may END on a command that can fail, and
  # no plain simple command may be left unguarded.
  #
  # Measured: the first cut of this leg ended the gate right here. Every
  # assertion passed, `Results:` never printed, section 17 never ran, and the
  # script exited 1 — a gate that reports failure with nothing failing, and
  # leaves both smoke projects behind while doing it.
  # shellcheck disable=SC2317
  drop_project() {
    # The STATUS is read. `-o /dev/null` plus `|| true` used to make a refused delete
    # byte-identical to a successful one — no red, no warning, nothing — and that is how
    # eight `smoke-test*` projects from several runs were found on this install by hand on
    # 2026-09-09. Same shape as the cleanup `|| true` fixed in the push leg the same day:
    # a cleanup that records neither the outcome nor the attempt.
    #
    # 404 counts as done: the thing is gone, which is what the caller wanted.
    if [ -n "$task_id" ]; then
      smoke_note_reclaim "task $task_id" "$(smoke_curl -s -o /dev/null \
        -w '%{http_code}' -X DELETE "$BASE/api/v1/tasks/$task_id" || echo 000)"
    fi
    local gone
    gone=$(smoke_curl -s -o /dev/null -w '%{http_code}' -X DELETE -H "Content-Type: application/json" \
      -d '{"confirm_name":"smoke-workspace"}' "$BASE/api/v1/projects/$project_id") || true
    smoke_note_reclaim "project $project_id" "${gone:-000}"
    smoke_project_deleted "$project_id" "${gone:-000}"
    return 0
  }
  # shellcheck disable=SC2317
  stop_agent() {
    if [ -n "$agent_pid" ]; then
      kill "$agent_pid" 2>/dev/null || true
      wait "$agent_pid" 2>/dev/null || true
    fi
    if [ -n "$vm_id" ]; then
      smoke_retire_vm "$vm_id"
      smoke_note_reclaim "vm $vm_id" "$SMOKE_VM_RETIRED"
    fi
    return 0
  }

  vm_json=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/vms" \
    -d '{"name":"smoke-fake-vm","scopes":["workspace"],"expires_days":1}')
  vm_id=$(echo "$vm_json" | python3 -c "import sys,json; print(json.load(sys.stdin)['vm']['id'])" 2>/dev/null || echo "")
  smoke_own_vm "$vm_id" "smoke-fake-vm"
  vm_token=$(echo "$vm_json" | python3 -c "import sys,json; print(json.load(sys.stdin)['token'])" 2>/dev/null || echo "")
  if [ -z "$vm_id" ] || [ -z "$vm_token" ]; then
    warn "could not enrol the smoke VM" "workspace answer leg skipped"
    drop_project; return 0
  fi

  agent_log=$(mktemp)
  # A REAL stand, and a CONTAINER one (ADR-046): two git repos under
  # `task-<id>/`. The commit-timeline leg below needs that shape — a commit
  # belongs to exactly one repository, and on a single-repo stand the defect it
  # guards against cannot be expressed at all.
  stands=$(mktemp -d)
  uv run python "$SCRIPT_DIR/fake-agent/fake_agent.py" \
    --address "${SMOKE_AGENT_GATEWAY:-localhost:50100}" \
    --token "$vm_token" --vm-name smoke-fake-vm \
    --stands-dir "$stands" --stand-repos api,web \
    --ask-live-dir "$stands" >"$agent_log" 2>&1 &
  agent_pid=$!

  for i in $(seq 1 10); do
    grep -q "connected" "$agent_log" && break
    sleep 1
  done
  if ! grep -q "connected" "$agent_log"; then
    warn "the fake agent never connected" "$(head -c 200 "$agent_log")"
    stop_agent; drop_project; rm -f "$agent_log"; return 0
  fi

  task_id=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/tasks" \
    -d "{\"project_id\":\"$project_id\",\"vm_id\":\"$vm_id\",\"branch\":\"smoke-answer-leg\",\"base_branch\":\"main\",\"backend_config\":{}}" \
    | python3 -c "import sys,json; print(json.load(sys.stdin)['task']['id'])" 2>/dev/null || echo "")
  if [ -z "$task_id" ]; then
    warn "could not create the smoke task" "workspace answer leg skipped"
    stop_agent; drop_project; rm -f "$agent_log"; return 0
  fi

  for i in $(seq 1 20); do
    status=$(smoke_curl -s "$BASE/api/v1/tasks/$task_id" \
      | python3 -c "import sys,json; print(json.load(sys.stdin).get('status',''))" 2>/dev/null || echo "")
    [ "$status" = "active" ] && break
    [ "$status" = "abandoned" ] && break
    sleep 3
  done
  if [ "$status" != "active" ]; then
    c red "  FAIL  the smoke task never reached active (status=$status)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - workspace task stuck at ${status:-unknown}"
    stop_agent; drop_project; rm -f "$agent_log"; return 0
  fi

  smoke_curl -s -o /dev/null -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/tasks/$task_id/messages" -d '{"content":"smoke turn","attachments":[]}'
  for i in $(seq 1 20); do
    grep -q "dropped the runner" "$agent_log" && break
    sleep 1
  done
  if ! grep -q "dropped the runner" "$agent_log"; then
    c red "  FAIL  the smoke turn never reached its question card"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - workspace turn raised no question"
    stop_agent; drop_project; rm -f "$agent_log"; return 0
  fi

  # ONE call, body and status from the same response. Answering twice to read
  # both would be answering a card this run has already resumed — the second
  # attempt meets a different world, and the assertions below would describe it
  # instead of the one they were written for.
  local answer_raw
  answer_raw=$(smoke_curl -s -w "\n%{http_code}" -X POST \
    -H "Content-Type: application/json" \
    "$BASE/api/v1/tasks/$task_id/answer-question" \
    -d '{"question_id":"smoke-q-1","answer":"subscribed_users"}')
  answer_code=$(echo "$answer_raw" | tail -n1)
  answer_body=$(echo "$answer_raw" | head -n-1)
  assert_status "POST /answer-question (turn already dead)" "200" "$answer_code" "$answer_body"
  # The agent said nobody was listening. Reporting that is the whole point —
  # it is the sentence that used to die inside a Temporal signal handler.
  assert_json "the answer is not claimed as delivered" \
    "d.get('delivered')" "False" "$answer_body"
  # …and it was not lost either.
  assert_json "the answer became a turn of its own" \
    "d.get('resumed')" "True" "$answer_body"
  prid=$(echo "$answer_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('prompt_request_id',''))" 2>/dev/null || echo "")
  if [ -n "$prid" ]; then
    c green "  PASS  the resuming turn was started ($prid)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  no resuming turn id came back"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - answer resumed with no prompt_request_id"
  fi
  # The transcript has to say WHY a new turn appeared, or a reload reads it as
  # an answer that simply worked plus a turn from nowhere.
  local rows
  # `|| echo ""` on every read: `curl` exits non-zero when the connection
  # fails, and under `set -euo pipefail` that ends the SCRIPT here rather
  # than letting the assertion say what happened. An unreachable gateway must
  # read as a FAIL with a body, never as a gate that stops mid-sentence.
  rows=$(smoke_curl -s "$BASE/api/v1/tasks/$task_id/messages" || echo "")
  assert_json "the answered card records the turn that carried it" \
    "next((str((m.get('payload') or {}).get('resumed_as_new_turn')) for m in (d.get('messages') or []) if m.get('kind') == 'question_answered'), 'no-row')" \
    "True" "$rows"

  # The answer started a turn of its own; give it a moment to reach the agent
  # before reading the log for what Council sent with it. Bounded, and the
  # assertion below reports honestly if it never arrives. Waited for by ITS
  # line: "run_prompt brief: chars=" is printed by the first turn too, so a
  # wait for that phrase ended at once and the brief could be judged on the
  # first turn's empty one alone.
  if [ -n "$prid" ]; then
    for i in $(seq 1 15); do
      grep -q "raised smoke-q-1 on $prid, then dropped the runner" "$agent_log" && break
      sleep 1
    done
  fi

  # The resuming turn's id goes along: it writes into the same transcript, and
  # the leg waits for its terminal row before judging an idle poll.
  transcript_assertions "$task_id" "$agent_log" "$prid"

  # Read the SAME transcript in a browser, while the task still exists. The API
  # assertions above cannot see the thing that actually went wrong: that a
  # person opening this task would find no way back to its first message.
  browser_transcript_leg "$task_id"

  # Opening ONE commit from the timeline, on the two-repo stand the agent built.
  commit_timeline_leg "$task_id" "$stands"

  # The orphan-stand sweep's two halves, on this same real stand: the disk listing that read a
  # task's HOME as a stand, and the wire question whose refusal named no id (production,
  # 2026-09-14 — the sweep had reclaimed nothing on one VM for three days).
  if [ "${SMOKE_STAND_SWEEP_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  orphan-stand sweep leg (SMOKE_STAND_SWEEP_LEG=0)"
    warn "stand sweep leg skipped by switch" \
      "the home-vs-stand listing and the named refusal were NOT verified"
  else
    stand_sweep_leg "$stands" "$task_id"
  fi

  stop_agent
  drop_project
  rm -f "$agent_log"
  # The stand carries real git repos; leaving them behind is how a temp dir
  # becomes a place people stop looking at.
  if [ -n "$stands" ]; then rm -rf "$stands"; fi
  return 0
}


# The leg needs a real Council: an agent-gateway to dial and a task lifecycle to
# drive. ``SMOKE_WORKSPACE_LEG=0`` is the opt-out for the one caller that has
# neither — the release-gate harness in
# ``tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py``,
# which serves a stub HTTP API to check this script's ANALYSIS assertions. It is
# announced rather than silent: a leg that can turn itself off quietly is a leg
# that is off everywhere and nobody noticed.
if [ "${SMOKE_WORKSPACE_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  workspace answer leg (SMOKE_WORKSPACE_LEG=0)"
elif [ -n "${SMOKE_WORKSPACE_REPO_PATH:-}" ]; then
  workspace_answer_leg "$SMOKE_WORKSPACE_REPO_PATH"
else
  # run-tests.sh prepares it; a remote install has no host-side /projects to
  # write, and running this file directly skips that preparation entirely.
  warn "no git-backed fixture for the workspace answer leg" \
    "set SMOKE_WORKSPACE_REPO_PATH, or run via scripts/run-tests.sh e2e"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16g. Screens: nothing is drawn out of reach ---"
# Runs on the project leg 13 just analysed, while its graph still exists —
# section 17 deletes it, and the panel needs a node to open on. Empty when the
# analysis did not complete, which both legs report as a declared skip.
browser_overflow_leg "${ANALYSED_PROJECT_ID:-}"
browser_knowledge_search_leg "${ANALYSED_PROJECT_ID:-}"
browser_pages_leg "${ANALYSED_PROJECT_ID:-}"
rights_leg "$AUTH" "${PROJECT_ID:-}" "${REG_EMAIL:-}" "${REG_PASSWORD:-}"

# ──────────────────────────────────────────
echo ""
echo "--- MCP Live: a session's feed is read a page at a time, and names what it can ---"
#
# The panel an operator opens on a session. Two silent failures live here: a page that is not
# bounded (8 658 rows on the stand's largest session, fetched whole on every poll until the
# 2026-10-15 amendment) and a walk whose pages overlap or skip — cursors are the only thing
# keeping them apart, and two rows share a microsecond here routinely.
session_feed_leg "${PROJECT_ID:-}"
publish_leg "$AUTH" "${PROJECT_ID:-}"
export_leg "$AUTH" "${PROJECT_ID:-}" "${SMOKE_PROJECT_NAME:-}" "${REG_EMAIL:-}" "${REG_PASSWORD:-}" "${UNANALYSED_PROJECT_ID:-}"
# Not ANALYSED_PROJECT_ID: the write/read pair the customer install lost has
# nothing to do with analysis, so the leg must still run on a stack where leg 13
# skipped.
knowledge_read_leg "$AUTH" "${PROJECT_ID:-}"
# After 16k, and for the same reason it needs no analysis: two entries written, two questions asked.
crosslingual_leg "$AUTH" "${PROJECT_ID:-}"
# Needs no smoke project at all: it reads the schema entries of the project that holds the schema.
schema_entry_leg
# Nor does 16zl: it builds a repository and a project of its own, because moving the lines fixture's
# main would change the history every leg after it reads.
fast_forward_leg
# 16zze, the same way: two sibling branches of its own, and writes from one at the other's knowledge.
branch_writes_leg
# 16zzl, the same way: a branch cut before a write on main, rebased onto it, and a reader the graph never saw.
commit_reads_leg
# 16zzq, the same way as 16zzl: an edit on a branch, a line cut before an edit on main, and the same entry
# merged back — a text is written and read on the line that wrote it (ADR-233 scenarios 2 and 3).
revision_writes_leg
# 16zzm: the defect register on a project of its own — filed, counted, moved, and a defect without a status refused
# (ADR-234). Needs the MCP endpoint and the gate's token, no analysis.
defect_register_leg
# 16zzp, the same way as 16zze: two sibling branches of its own, and MCP sessions nobody measured whose new entries
# follow what they read — one line followed, two lines held, the agent's choice placing and releasing (HK-D25).
origin_line_leg
# AFTER 16j on purpose: the probe rules it creates and soft-deletes stay in the admin listing
# and leave the export bundle, and 16j compares the two.
convention_identity_leg "${PROJECT_ID:-}"
# No project and no token: the install one-liner is fetched unauthenticated from
# the UI origin, exactly as a remote developer's shell fetches it.
hooks_install_leg "${SMOKE_PROJECT_NAME:-}"
# 16zq, after the one-liner it installs with: Council in Codex, real codex on a fake model (HK-7.3).
codex_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zr, the same for Qwen Code: real qwen on a fake chat model, Council's tools as deferred ones (HK-7.5).
qwen_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zs, the same for Grok Build: real grok on a fake Messages model, Council's own hooks (HK-6.3).
grok_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zt, the same for Hermes Agent: real hermes on a fake chat model, the hook on pre_llm_call (HK-6.4).
hermes_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zu, 16zv and 16zw, the same for pi, oh-my-pi and opencode: the real agent on a fake chat model, Council's
# plugin in its own process (HK-6.6, HK-6.7).
pi_leg "${SMOKE_UI_URL:-http://localhost}"
omp_leg "${SMOKE_UI_URL:-http://localhost}"
opencode_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zx, the same for Antigravity CLI: real agy on a fake Gemini API, Council's entry in hooks.json (HK-6.9).
antigravity_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zy, the same for Gemini CLI: real gemini on the same fake Gemini API, the hook on BeforeAgent (HK-6.9).
gemini_cli_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zz, the same for Crush: real crush on a fake OpenAI-compatible model, Council's flat hooks in crush.json (HK-7.17).
crush_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zza, the same for DeepSeek Harness: real dsh on a fake Anthropic Messages model, Council's own Cordis
# plugin loaded from a row of the home patch (HK-6.8).
dsh_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzb, the same for GitHub Copilot CLI: real copilot offline on a fake OpenAI-compatible model, Council's
# hooks in a file of its own in ~/.copilot/hooks (HK-7.35).
copilot_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzc, the same for Factory Droid: real droid on a fake OpenAI-compatible custom model, Council's hooks at
# the top of ~/.factory/hooks.json (HK-7.35).
factory_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzd, the same for CodeBuddy Code: real codebuddy on a fake OpenAI-compatible custom model, Council's
# hooks in the hooks member of ~/.codebuddy/settings.json (HK-7.35).
codebuddy_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzf, the same for Goose: real goose on a fake OpenAI-compatible provider, Council's hooks a plugin of
# its own in ~/.agents/plugins (HK-7.35).
goose_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzg, the same for Kimi Code CLI: real kimi on a fake OpenAI-compatible provider, Council's hooks entries
# of [[hooks]] in ~/.kimi-code/config.toml (HK-7.35).
kimi_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzh, the same for Junie CLI: real junie on a fake LiteLLM proxy, Council's hooks in Claude Code's form in
# $JUNIE_HOME/config.json (HK-7.35).
junie_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzi, the same for Kilo Code: real kilo on a fake OpenAI-compatible provider, Council's plugin a single
# file in ~/.config/kilo/plugin (HK-7.35).
kilo_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzj, the same for OpenClaw: real openclaw agent --local on a fake OpenAI-compatible provider, Council's
# plugin package in ~/.openclaw/ai-council, loaded once the person consents (HK-7.35).
openclaw_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzk, the same for Cline: real cline on a fake OpenAI-compatible provider, Council's hooks a file per
# event in ~/Documents/Cline/Hooks (HK-7.35).
cline_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzn, Council in GitHub Copilot in VS Code: real VS Code under xvfb-run, Council's bridge in its user
# mcp.json, the bridge names the workspace's tree from the client's MCP roots (HK-7.43).
vscode_leg "${SMOKE_UI_URL:-http://localhost}"
# 16zzo, Council's MCP bridge in Cursor, Amp and Devin: each agent's own command that starts its servers
# with no account, the bridge names the tree of the folder the agent runs in (HK-7.43).
signin_agents_leg "${SMOKE_UI_URL:-http://localhost}"

echo "--- 16c. Workspace: one task cannot see another task's agent home ---"
#
# The only place in the repo with real containers, and the only way to check
# that docker honours the mount plan production builds. Unit tests cover the
# LIST; they cannot cover whether a symlink into a sibling mount still resolves
# to a file the host rewrites by rename — which is the whole mechanism keeping
# credentials shared while everything else is private (ADR-084).
#
# Skips loudly without docker: an unverified isolation property must never read
# as a verified one.
# shellcheck source=scripts/internal/claude-home-isolation-leg.sh
source "$SCRIPT_DIR/claude-home-isolation-leg.sh"
if [ "${SMOKE_ISOLATION_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  claude-home isolation leg (SMOKE_ISOLATION_LEG=0)"
else
  claude_home_isolation_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16u. MCP: a write lands on the branch of the checkout it was called from ---"
#
# Production, 2026-09-17: 18 of 32 knowledge writes made under a telemetry `-resumed-N` alias were
# refused "Two different branches", while the hook beside the file had measured the right branch
# seconds earlier. Nothing in-process can reproduce that — it needs a real pause, a real session
# detector renaming a real session, two real checkouts and the real MCP transport (ADR-098).
#
# The leg runs an mcp-server of its own (the stand's image, this tree's source, the detector's idle
# timeout at 5s) so the rename happens inside the gate rather than after thirty minutes.
# shellcheck source=scripts/internal/worktree-branch-leg.sh
source "$SCRIPT_DIR/worktree-branch-leg.sh"
if [ "${SMOKE_WORKTREE_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  worktree branch leg (SMOKE_WORKTREE_LEG=0)"
else
  worktree_branch_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16v. Hooks: two agents in one conversation do not answer for each other ---"
#
# A subagent's hook payload carries its PARENT's session_id (measured on 87 live payloads), so
# every marker the hook layer kept per session was really per conversation: the context one agent
# received closed the dedup for the others, and a knowledge call by one opened the KB-first gate
# for the others. The second is an ENFORCEMENT mechanism going quiet, which is indistinguishable
# from a rule being obeyed.
#
# Unit tests drive the same hooks offline, where a hook that exits early writes nothing and its
# case passes without exercising anything. This leg gives them a real gateway to answer, so the
# assertion lands on what the agent would actually SEE.
# shellcheck source=scripts/internal/agent-state-leg.sh
source "$SCRIPT_DIR/agent-state-leg.sh"
if [ "${SMOKE_AGENT_STATE_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  agent-state leg (SMOKE_AGENT_STATE_LEG=0)"
else
  agent_state_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zj. Knowledge: a brief by class name carries its file and methods, and opens its place ---"
#
# 2026-10-27, keycloak: `brief_me_on("DefaultBruteForceProtector")` answered "No saved knowledge"
# while the brief of the class's file carried seven tickets, and the agent's next Read of that file
# was refused by the KB-first gate — a question by name named no place. No leg looked inside a brief,
# and every hook fixture asked by path. The leg plants an entry on the fixture's file and one on its
# method, asks by the class name, and hands the real answer to the real marker and gate hooks.
# shellcheck source=scripts/internal/brief-by-name-leg.sh
source "$SCRIPT_DIR/brief-by-name-leg.sh"
brief_by_name_leg "${PROJECT_ID:-}"

# ──────────────────────────────────────────
echo ""
echo "--- 16l. MCP: a real client names its own session (AF-347) ---"
#
# Half of all tool calls were recorded UNATTRIBUTED for weeks while every unit test passed,
# because the fault lived entirely in what a REAL client puts on the wire: header templates
# in an MCP registration are resolved before the client mints its session id, so the value
# was always empty. No in-process test could see that — the hooks know the session and
# therefore cannot observe the defect, and the resolver's tests fed it headers they wrote
# themselves.
#
# The repair runs through three processes (client spawns bridge, hook publishes the id,
# bridge stamps it), so the only honest check drives the real `claude` binary through a
# recording proxy and reads what arrived. Its control is in the same leg: the OLD
# registration, same client, same prompt, must still send nothing — otherwise a green result
# says nothing about the instrument.
#
# Skips loudly without `claude`, without a token, or with no mcp-server answering.
# shellcheck source=scripts/internal/mcp-attribution-leg.sh
source "$SCRIPT_DIR/mcp-attribution-leg.sh"
if [ "${SMOKE_MCP_ATTRIBUTION_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  MCP attribution leg (SMOKE_MCP_ATTRIBUTION_LEG=0)"
else
  mcp_attribution_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16d. MCP: the running server hands every tool's contract to the client whole ---"
#
# 2026-09-23 a customer's agent assembled `create_convention`'s condition format from three
# consecutive refusals. Claude Code delivers 2 048 characters of a tool's description and the
# input schema whole, and every parameter's documentation sat at the end of a docstring — past
# the cut on six tools (ADR-140). The server now moves each `Args:` entry into its property's
# schema description at start-up, and the unit gate checks that on a server it builds itself.
# This leg asks the RUNNING server, over the protocol a client speaks, whether what it
# publishes still fits: the one place a container started another way would show.
#
# Needs no credential (tools/list is anonymous on this server, measured). Skips loudly when
# the gate targets a remote install and SMOKE_MCP_URL is not set.
# shellcheck source=scripts/internal/tool-contract-leg.sh
source "$SCRIPT_DIR/tool-contract-leg.sh"
if [ "${SMOKE_TOOL_CONTRACT_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  tool contract leg (SMOKE_TOOL_CONTRACT_LEG=0)"
else
  tool_contract_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16ze. MCP: one session's mode never changes another session's tools ---"
#
# 2026-09-28..30 on production one agent's switch_mode(["review"]) hid the write tools of every
# user of every company: the mode lived in one object per process and was applied by removing tools
# from the registry every connection reads, and no client was told (ADR-192). This leg opens two
# sessions on the RUNNING server, switches one, and asks both what they now see.
#
# Needs no credential. Skips loudly when the gate targets a remote install and SMOKE_MCP_URL is
# not set.
# shellcheck source=scripts/internal/tool-view-leg.sh
source "$SCRIPT_DIR/tool-view-leg.sh"
if [ "${SMOKE_TOOL_VIEW_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  tool view leg (SMOKE_TOOL_VIEW_LEG=0)"
else
  tool_view_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zn. Knowledge: files go into the base without the model typing them ---"
#
# store_knowledge_files takes paths; the stdio bridge reads the files and mcp-server assembles the
# entry (ADR-225). The first live write of ten times the largest file was cut off by the server's
# own HTTP body limit, a wall no unit test crossed. This leg runs this tree's bridge against the
# RUNNING server: three dry runs — a file read and hashed, ten times the profile across the
# transport, a data file refused by its name. Nothing is written.
#
# Needs the MCP endpoint, the gate's token and its project. Skips loudly without them.
# shellcheck source=scripts/internal/knowledge-files-leg.sh
source "$SCRIPT_DIR/knowledge-files-leg.sh"
if [ "${SMOKE_KNOWLEDGE_FILES_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  knowledge files leg (SMOKE_KNOWLEDGE_FILES_LEG=0)"
else
  knowledge_files_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zb. MCP: the client still cuts a description where the server expects, and keeps the schema whole ---"
#
# 16d holds the SERVER to CLIENT_DESCRIPTION_CAP; nothing held the number to the CLIENT. It is
# Claude Code's, measured on one version on 2026-09-23, and a release that cut shorter — or began
# cutting schema descriptions, where ADR-140 moved every parameter's documentation — would leave
# 16d and the unit gate green while models lost the tails again (ADR-148). This leg asks the
# client installed here: the real `claude -p`, one probe MCP tool longer than any cap, and a
# recording stand-in for the Messages API that reads what the client hands the model, on both
# roads a tool takes (directly, and deferred behind ToolSearch).
#
# Needs no stack, no credential and no network: the client runs in a HOME of its own against the
# local stand-in. Skips loudly without a `claude` binary.
# shellcheck source=scripts/internal/client-cap-leg.sh
source "$SCRIPT_DIR/client-cap-leg.sh"
if [ "${SMOKE_CLIENT_CAP_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  client cap leg (SMOKE_CLIENT_CAP_LEG=0)"
else
  client_cap_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zc. Review: the worker reports the model the endpoint NAMED, not the one it asked for ---"
#
# A review is signed by the model the project chose; on an installation whose CLI talks to its
# own gateway, the gateway may run another model under that id (ADR-166). The worker's report of
# who answered is what makes that visible, and 16y cannot test it: on Anthropic's API the
# endpoint names exactly the model asked for, so a reader of the request's echo passes there.
# This leg runs the worker's own runner and the real `claude` against the 16zb stand-in answering
# as another model, then as the same one. No stack, no credential, no network; skips loudly
# without a `claude` binary.
# shellcheck source=scripts/internal/answered-by-leg.sh
source "$SCRIPT_DIR/answered-by-leg.sh"
if [ "${SMOKE_ANSWERED_BY_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  answered-by leg (SMOKE_ANSWERED_BY_LEG=0)"
else
  answered_by_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16q. AI Chat: the assistant gets the Council tools on the registration the installer writes ---"
#
# 2026-09-13 every production AI Chat lost its Council tools for a day and a half while every
# test and every leg here was green: the hooks' installer had begun registering a stdio
# bridge, and the chat bridge rendered its per-session config from that registration without
# being able to read it. No leg had ever driven the chat's road. This one does, each hop real
# — installer, the bridge's writer, `claude`, a recording proxy — with the HTTP registration
# as its control in the same run.
#
# Skips loudly without `claude`, without a JWT secret, or with no mcp-server answering.
# shellcheck source=scripts/internal/chat-mcp-leg.sh
source "$SCRIPT_DIR/chat-mcp-leg.sh"
if [ "${SMOKE_CHAT_MCP_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  AI Chat MCP leg (SMOKE_CHAT_MCP_LEG=0)"
else
  chat_mcp_leg "$AUTH"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16w. AI Chat: a dead Claude sign-in fails the turn in seconds, once, and says why ---"
#
# 2026-09-18 every production AI Chat turn waited five minutes and then blamed the `claude`
# binary: the service user's sign-in had died, claude said so in half a second and waited on
# stdin, and the bridge held that answer for its whole idle window before replacing it with a
# generic "no output". No test had ever fed the bridge what claude prints with a dead sign-in.
# This leg runs one chat turn through the bridge's own turn handling with the real `claude`
# and a throwaway config holding production's credentials shape, beside a control turn on the
# machine's own sign-in.
#
# Skips loudly without `claude`.
# shellcheck source=scripts/internal/chat-signin-leg.sh
source "$SCRIPT_DIR/chat-signin-leg.sh"
if [ "${SMOKE_CHAT_SIGNIN_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  AI Chat sign-in leg (SMOKE_CHAT_SIGNIN_LEG=0)"
else
  chat_signin_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zm. AI Chat: a message sent while the answer runs is read in that turn, and stops nothing ---"
#
# Until 2026-11-10 a message that reached the bridge mid-turn STOPPED the running turn. Now it
# goes into it, as in a workspace task: this leg sends the second message the moment the first
# turn's tool starts, through the bridge's own socket handler and the real `claude`, and asks
# that the first answer survives and the second is read and answered.
#
# Skips loudly without `claude`, and warns when the model answered without a tool call.
# shellcheck source=scripts/internal/chat-midturn-leg.sh
source "$SCRIPT_DIR/chat-midturn-leg.sh"
if [ "${SMOKE_CHAT_MIDTURN_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  AI Chat mid-turn leg (SMOKE_CHAT_MIDTURN_LEG=0)"
else
  chat_midturn_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zi. AI Chat: the turn runs the PROJECT's model, and a stale choice is refused ---"
#
# Since ADR-207 the chat's model is a project setting, read before every turn from a list
# this host's `claude` configuration names. Before it one installation-wide variable
# (`AI_COUNCIL_BRIDGE_CLAUDE_MODEL`, default sonnet) was baked into every spawn, so a
# project choice had nowhere to live. This leg runs two real turns through the bridge's
# own turn handling with the real `claude`: one with a stored choice that is NOT the
# default, one with a value this installation does not offer.
#
# Skips loudly without `claude`, or when the host's configuration names no model.
# shellcheck source=scripts/internal/chat-model-leg.sh
source "$SCRIPT_DIR/chat-model-leg.sh"
if [ "${SMOKE_CHAT_MODEL_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  AI Chat model leg (SMOKE_CHAT_MODEL_LEG=0)"
else
  chat_model_leg
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16r. Reanalysis: a file a hook reports reaches the graph, and leaves it ---"
#
# On production every per-file reanalysis failed for days (52 of 52 on 2026-09-14) behind a 202:
# the worker's first query planned as an AllNodesScan and graph-service's plan guard refused it.
# No leg had ever edited a file and then looked for the edit in the graph. This one writes a
# module into the analysed fixture, asks for the reanalysis the hook asks for, and waits for its
# class to appear — then deletes the module and waits for the class to go.
# shellcheck source=scripts/internal/reanalyze-leg.sh
source "$SCRIPT_DIR/reanalyze-leg.sh"
if [ "${SMOKE_REANALYZE_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  reanalysis leg (SMOKE_REANALYZE_LEG=0)"
else
  reanalyze_leg "${PROJECT_ID:-}"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16x. Hook state: kept under the root it is given, and a Stop still asks for the batch ---"
#
# ADR-123 moved the hooks' per-project state — the changed-file list the reanalyze hook writes and
# the finish-analysis hook reads on Stop, the batch debounce, the name cache, the reanalyze dedup — from
# literal /tmp paths into the state root, and made every hook log follow AI_COUNCIL_HOOK_LOG_FILE.
# If writer and reader ever name the list differently, every Stop sends nothing and the hook logs
# exactly what an idle session logs. This leg drives the real hooks under a root of its own and
# reads the verdict from the stand's job list and from the directories themselves.
# shellcheck source=scripts/internal/hook-state-leg.sh
source "$SCRIPT_DIR/hook-state-leg.sh"
if [ "${SMOKE_HOOK_STATE_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  hook-state leg (SMOKE_HOOK_STATE_LEG=0)"
else
  hook_state_leg "${PROJECT_ID:-}"
fi

# ──────────────────────────────────────────
# 16za. Context delivery (ADR-149): a person sets a limit in their Profile, and the real prompt
# hook, run with that person's token, adds no more than that. The leg makes a member of its own —
# the smoke's admin is the account this machine's live sessions run their hooks as — and removes
# it at the end. The section header and the declared skip are the leg's own.
# shellcheck source=scripts/internal/context-delivery-leg.sh
source "$SCRIPT_DIR/context-delivery-leg.sh"
context_delivery_leg "${PROJECT_ID:-}"

# ──────────────────────────────────────────
echo ""
echo "--- 16t. Tracing: one request is one trace, across the services it crosses ---"
#
# Until 2026-09-15 no service had ever started tracing — the bootstrap had had no caller since the
# initial commit — and nothing noticed, because a service that does not trace answers every request
# exactly like one that does. Production's Jaeger held three spans after seven hours, and the first
# question that needed a trace (an 80 s semantic search) had none.
#
# The leg mints a trace id, sends it as `traceparent` with one semantic search, and asks Jaeger for
# that id: a span of it exists only if the gateway continued the header, and a second service's span
# only if the gRPC hop carried it on. Seen red on a stack built before the wiring (2026-09-15):
# `tracing[request-is-traced]`, search HTTP 200, Jaeger 404.
#
# Skips loudly when the gate targets a remote install and SMOKE_JAEGER_URL is unset.
# shellcheck source=scripts/internal/tracing-leg.sh
source "$SCRIPT_DIR/tracing-leg.sh"
if [ "${SMOKE_TRACING_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  tracing leg (SMOKE_TRACING_LEG=0)"
else
  tracing_leg "${PROJECT_ID:-}"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16h. Review: 'nobody looked' and 'we cannot tell' must not collapse ---"
# The one promise the review READ path makes, asserted on the live stack.
#
# Measured 2026-09-02, both halves, and this is why the assertion is shaped as a
# DIFFERENCE rather than as a value:
#
#     a branch the graph knows    200   coverage null   unavailable_reason ""
#     a branch it does not        200   coverage null   unavailable_reason "the graph knows no branch..."
#
# Both are 200 and both carry a null coverage. The ONLY thing separating "nobody
# has reviewed this line" from "we could not tell" is a non-empty reason — so an
# assertion on the status code, or on `coverage`, would report two OPPOSITE facts
# identically. That is the uppercase-check shape this gate's own history records,
# arriving on a new surface.
#
# The two failures carry DISTINCT labels on purpose: red from the known-branch
# half means review-service is not answering, red from the unknown-branch half
# means the two answers collapsed. One marker for both would leave a reader
# unable to tell a dead service from a lost distinction without reading code.
#
# NOT asserted here: `POST /review-run`. The convention wants a TERMINAL SUCCESS,
# and a judging run is a model pass per group on the host agent-job-worker: where it
# ends depends on what a model replies, which a release gate cannot hold still — so
# the line would go red on a model's wording rather than on the product, and the
# pressure would be to weaken it into "the route answered 200", which is the very
# check this section exists to replace. Whether the host worker takes jobs AT ALL is
# asserted on its own, in section 15d. (This comment used to give a different reason:
# a worker process older than the code, with no `run_review_group` registered. That
# was a deployment of its day; the worker registers the activity now.)
# `_rv_pick_known <listing>` — "repo branch" of the line this section asks about first. A
# non-base line whose overlay is BUILT when the listing has one, because that is the only line
# `review-branch` starts a run on, and the run arm below is otherwise never reached; the first
# line otherwise. Empty for a listing with no line.
_rv_pick_known() {
  printf '%s' "$1" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit
rows = [r for r in ((d.get('branches') if isinstance(d, dict) else d) or [])
        if r.get('repo_id') and r.get('name')]
built = [r for r in rows
         if not r.get('is_base') and (r.get('overlay') or {}).get('computed_from')]
for r in (built or rows)[:1]:
    print(r['repo_id'], r['name'])" 2>/dev/null || true
}

if [ -n "$PROJECT_ID" ]; then
  # The project whose LINES this section asks about. The smoke's own when it has any — a smoke
  # pointed at a git tree — and otherwise the one review-lines-leg.sh builds from the lines
  # fixture `scripts/run-tests.sh e2e` prepares. On the gate's own stand that is EVERY run: the
  # smoke's fixture is not a git tree on purpose, and until 2026-09-23 this section's line
  # assertions sat behind "this project has no branches" in 16 gate runs of 16.
  RV_PROJECT="$PROJECT_ID"
  RV_BODY=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/branches" 2>/dev/null || echo "")
  RV_LINES_TRIED=0
  # The switch is compared on THIS line: the leg gate reads a guard's switches off the `if` itself.
  if [ "${SMOKE_REVIEW_LINES_LEG:-1}" = "1" ] && [ -z "$(_rv_pick_known "$RV_BODY")" ] \
      && [ -n "${SMOKE_REVIEW_LINES_REPO_PATH:-}" ]; then
    RV_LINES_TRIED=1
    RV_PROJECT=""
    review_lines_leg
  fi
  RV_PICK=""
  [ -z "$RV_PROJECT" ] || RV_PICK=$(_rv_pick_known "$RV_BODY")
  RV_REPO=$(echo "$RV_PICK" | cut -d' ' -f1)
  RV_BRANCH=$(echo "$RV_PICK" | cut -d' ' -f2-)
  if [ -z "$RV_REPO" ] || [ -z "$RV_BRANCH" ]; then
    if [ "$RV_LINES_TRIED" = "0" ]; then
      # A DECLARED skip, and since 2026-09-23 its condition is the ENVIRONMENT or a switch,
      # never the fixture: the lines fixture exists wherever `run-tests.sh` could write the
      # install's /projects. When the lines project was tried, review-lines-leg.sh has already
      # said what failed (review-lines[analysed] or [lines-recorded]) — nothing more to add.
      if [ "${SMOKE_REVIEW_LINES_LEG:-1}" = "0" ]; then
        RV_NOT_BUILT="the project with lines is switched off (SMOKE_REVIEW_LINES_LEG=0)"
      else
        RV_NOT_BUILT="SMOKE_REVIEW_LINES_REPO_PATH (the git fixture scripts/run-tests.sh e2e prepares) is unset — this run had no host-side /projects to write"
      fi
      warn "review-state not exercised — this project has no branches" \
        "the two-absence distinction and the ADR-146 refusals were NOT checked: the smoke's fixture is not a git tree on purpose, and $RV_NOT_BUILT"
    fi
  else
    RV_KNOWN=$(smoke_curl -s \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/$RV_BRANCH/review-state" 2>/dev/null || echo "")
    RV_KNOWN_STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/$RV_BRANCH/review-state" 2>/dev/null || echo "000")
    assert_status "review-state[known-line]: the route answers" "200" "$RV_KNOWN_STATUS" "$RV_KNOWN"
    # `''` here is the WHOLE assertion: a line nobody reviewed must carry an EMPTY
    # reason. A non-empty one means the read failed, and the screen would then say
    # "cannot tell" about a line that is merely unreviewed.
    assert_json "review-state[known-line]: unreviewed carries NO reason" \
      "'empty' if (d.get('unavailable_reason') or '') == '' else 'nonempty'" "empty" "$RV_KNOWN"

    RV_GHOST=$(smoke_curl -s \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/smoke-no-such-branch/review-state" 2>/dev/null || echo "")
    RV_GHOST_STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/smoke-no-such-branch/review-state" 2>/dev/null || echo "000")
    assert_status "review-state[ghost-line]: the route answers" "200" "$RV_GHOST_STATUS" "$RV_GHOST"
    # The discriminating input. A build that answered "never reviewed" for a branch
    # the graph has never heard of would pass every assertion above it.
    assert_json "review-state[ghost-line]: an unknown line MUST carry a reason" \
      "'nonempty' if (d.get('unavailable_reason') or '').strip() else 'empty'" "nonempty" "$RV_GHOST"

    # --- STARTING a review of that line, `POST .../review-branch` -----------
    #
    # This road had no line here until 2026-09-11, and the defect that put one
    # here is worth stating because it was invisible to every unit test:
    #
    #   review-service handed back a RUN ID for a line whose overlay ends were
    #   not resolved; the measurement workflow's prologue refuses such an address
    #   as its first statement, so the run failed; and the MR sweep, which stamps
    #   a watermark on the strength of a run id, had already recorded the head as
    #   reviewed. A head recorded as reviewed is never retried, so the line was
    #   dropped silently and permanently. 24 of 74 branches on the development
    #   install carry an overlay base; the one with an open merge request did not.
    #
    # The unit tests could not see it because the fake standing in for the
    # workflow answered happily — it was written by the author who held the
    # belief. This is the layer where the real prologue is on the other end.
    #
    # The body is EMPTY (ADR-165): who reviews is the project's setting, read by
    # review-service at the start of every run. So on a line with an overlay this
    # starts a REAL review under the project's reviewer — until 2026-09-24 it named a
    # model the worker refused, and the run failed in seconds. Leg 16y reviews the
    # same line afterwards and waits for THIS run to end first (it is handed
    # RB_RUN_ID), because two runs on one line race for its stored review.
    #
    # And a body that DOES name a model is refused at the door, before any run: a
    # caller that named one and was answered by the project's reviewer would read
    # another reviewer's findings as its choice. One request, no run, no model time.
    RB_NAMED=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST \
      -H "Content-Type: application/json" -d '{"model":"claude-opus-5"}' \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/$RV_BRANCH/review-branch" 2>/dev/null || echo "000")
    assert_status "review-branch[the-caller-names-no-reviewer]: a body naming a model is refused before any run" \
      "422" "$RB_NAMED" "the road took a model from the caller; the reviewer is the project's setting (ADR-165)"
    RB_BODY=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
      -d '{}' \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/$RV_BRANCH/review-branch" 2>/dev/null || echo "")
    RB_STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST \
      -H "Content-Type: application/json" -d '{}' \
      "$BASE/api/v1/projects/$RV_PROJECT/repos/$RV_REPO/branches/$RV_BRANCH/review-branch" 2>/dev/null || echo "000")
    assert_status "review-branch[road-open]: the route answers" "200" "$RB_STATUS" "$RB_BODY"

    # The tri-state, asserted as an EXCLUSIVE OR rather than as either half. A
    # handle carrying both would send a caller to poll a run that does not exist;
    # one carrying neither is the anomaly `_no_run` names, and it is the branch a
    # two-fields-to-one-bool simplification deletes first.
    assert_json "review-branch[one-answer-not-two]: a handle carries a run id OR a cause, never both, never neither" \
      "'ok' if bool((d.get('run_id') or '').strip()) != bool((d.get('unavailable_reason') or '').strip()) else 'malformed'" \
      "ok" "$RB_BODY"

    RB_RUN_ID=$(printf '%s' "$RB_BODY" | python3 -c \
      'import json,sys; print((json.load(sys.stdin).get("run_id") or ""))' 2>/dev/null || echo "")
    if [ -n "$RB_RUN_ID" ]; then
      RB_RUN=""
      for _ in 1 2 3 4 5 6 7 8 9 10; do
        RB_RUN=$(smoke_curl -s \
          "$BASE/api/v1/projects/$RV_PROJECT/review-runs/$RB_RUN_ID" 2>/dev/null || echo "")
        RB_STATE=$(printf '%s' "$RB_RUN" | python3 -c \
          'import json,sys; print((json.load(sys.stdin).get("state") or ""))' 2>/dev/null || echo "")
        [ "$RB_STATE" != "RUNNING" ] && break
        sleep 1
      done
      # The defect's own signature. Whether the ends resolve is decidable from the
      # identity review-service already holds, so a run that starts and then dies
      # on its own address means the road dispatched into a refusal it could have
      # answered for free — and a watermark has been written for it.
      assert_json "review-branch[not-dispatched-into-a-refusal]: a run that STARTED must not die on the address it was started with" \
        "'dispatched-into-a-refusal' if ((d.get('state') or '') == 'FAILED' and 'both ends of the comparison' in (d.get('failure_reason') or '')) else 'ok'" \
        "ok" "$RB_RUN"
    else
      # NOT `warn`: other scenarios assert on the warning count, and this is not a
      # condition anybody repairs. Which arm runs is a property of the FIXTURE —
      # whether this branch has an overlay — never of the mechanism under test,
      # and the healthy answer on a branch nobody analysed is exactly this one.
      c yellow "  SKIP  review-branch[not-dispatched-into-a-refusal] — this line was refused before any run existed"
      c yellow "        which is the healthy arm for a branch with no overlay; the run arm is exercised on a branch that has one"
    fi

    # --- a refusal is a VALUE, and the first review of a new line ORDERS its analysis (ADR-146)
    #
    # `not_started` is what the MR sweep and the Review page branch on; the sentence is for a
    # person. So each input below is one whose value is known before the call:
    #
    #   a line the graph never saw          LINE_UNKNOWN
    #   the repository's base line          LINE_IS_BASE, and nothing ordered: no pass builds the
    #                                       base line's overlay, so "ordered" would be a promise
    #                                       nobody keeps (measured: the base was answered exactly
    #                                       that way until this section existed)
    #   a live line with no overlay yet     LINE_NOT_ANALYSED, and its analysis ORDERED — the first
    #                                       review of a new branch. The order is visible at this
    #                                       layer only in the sentence: the value is the same
    #                                       whether it landed or not, so the words are asserted
    #
    # The base and the fresh line are PICKED from the listing, never assumed, and the fresh one is
    # not the line the section above already asked about, so the two assertions share no input.
    # A listing without one is a declared SKIP of that half: whether a project has an unanalysed
    # branch is a property of the fixture, not of the mechanism.
    _rb_handle() { # repo branch -> the handle review-branch answers
      local encoded
      encoded=$(python3 -c 'import sys, urllib.parse; print("/".join(urllib.parse.quote(s, safe="") for s in sys.argv[1].split("/")))' "$2")
      smoke_curl -s -X POST -H "Content-Type: application/json" -d '{}' \
        "$BASE/api/v1/projects/$RV_PROJECT/repos/$1/branches/$encoded/review-branch" 2>/dev/null || echo ""
    }

    RF_GHOST=$(_rb_handle "$RV_REPO" "smoke-no-such-branch")
    assert_json "review-branch[refusal-is-typed]: a line the graph never saw is refused BY VALUE, as LINE_UNKNOWN" \
      "(d.get('run_id') or '') + ':' + (d.get('not_started') or '')" ":LINE_UNKNOWN" "$RF_GHOST"

    RF_PICKS=$(echo "$RV_BODY" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit
rows = d.get('branches') if isinstance(d, dict) else d
base = fresh = ''
for r in rows or []:
    if not (r.get('repo_id') and r.get('name')):
        continue
    if r.get('is_base'):
        base = base or (r['repo_id'] + ' ' + r['name'])
    elif ((r.get('status') or 'active') == 'active'
          and not (r.get('overlay') or {}).get('computed_from')
          and r['name'] != sys.argv[1]):
        fresh = fresh or (r['repo_id'] + ' ' + r['name'])
print(base)
print(fresh)" "$RV_BRANCH" 2>/dev/null || true)
    RF_BASE_PICK=$(printf '%s\n' "$RF_PICKS" | sed -n 1p)
    RF_FRESH_PICK=$(printf '%s\n' "$RF_PICKS" | sed -n 2p)

    if [ -n "$RF_BASE_PICK" ]; then
      RF_BASE=$(_rb_handle "${RF_BASE_PICK%% *}" "${RF_BASE_PICK#* }")
      assert_json "review-branch[base-line-refused]: the base line is refused as LINE_IS_BASE, not promised an analysis no pass runs" \
        "(d.get('run_id') or '') + ':' + (d.get('not_started') or '')" ":LINE_IS_BASE" "$RF_BASE"
    else
      c yellow "  SKIP  review-branch[base-line-refused] — the listing names no base line"
      c yellow "        a project whose analysis marked none; the refusal of the base was NOT checked"
    fi

    if [ -n "$RF_FRESH_PICK" ]; then
      RF_FRESH=$(_rb_handle "${RF_FRESH_PICK%% *}" "${RF_FRESH_PICK#* }")
      assert_json "review-branch[first-review-typed]: a live line with no overlay is refused as LINE_NOT_ANALYSED" \
        "(d.get('run_id') or '') + ':' + (d.get('not_started') or '')" ":LINE_NOT_ANALYSED" "$RF_FRESH"
      assert_json "review-branch[first-review-ordered]: that line's analysis is ORDERED, not merely refused" \
        "'ordered' if 'has been ordered' in (d.get('unavailable_reason') or '') else 'not-ordered'" \
        "ordered" "$RF_FRESH"
    else
      c yellow "  SKIP  review-branch[first-review-typed] — every live line in this listing already has an overlay"
      c yellow "        the first review of a new branch, and the order it places, were NOT checked"
    fi

    # --- a line pushed AFTER the analysis, and the pass that brings it (ADR-168) ---
    # Last in the section on purpose: the push and the passes change the project's listing,
    # and every assertion above picked its lines from the listing read before them.
    review_lines_branch_pass "$RV_REPO"
  fi

  # --- the supplied-diff road (source I4) ---------------------------------
  #
  # OUTSIDE the branch guard on purpose: this road has no line of development, so
  # a project with no branches exercises it exactly as one with branches does.
  #
  # The material is an EMPTY file list, and that is what makes the assertion
  # reachable rather than a compromise. A run judges by group, and a run with no
  # units builds no group — so no model is asked anything, and the road reaches a
  # terminal answer in milliseconds. What it must still declare is the thing this
  # road exists for: its coverage is not measurable, because the caller composed
  # the list.
  #
  # That is the discriminating input for the WHOLE chain, and each way of getting
  # it wrong lands on a different assertion:
  #
  #   origin never plumbed          -> verdict "covered",      reason ""
  #   reason carried, verdict not   -> verdict "covered",      reason non-empty
  #   verdict folded, reason lost   -> verdict "unmeasurable", reason ""
  #                                    (the hop that has eaten four fields here)
  #
  # NOT asserted HERE: a run that JUDGES units. Section 16y does, right below, on a
  # one-file diff that breaks a rule it plants — asserting only what the model's
  # wording cannot move (the run completes, no unit fails, a finding lands on the
  # planted line). The line road's `POST /review-run` stays out, for the reason above.
  # The road has TWO hops since 2026-09-10: the POST DISPATCHES and hands back a
  # handle, and the report is collected from `GET /review-runs/{run_id}`. Every
  # assertion below therefore reads `.result`, not the dispatch body — asserting
  # on the POST is precisely how this section broke silently when the road
  # changed shape, with no type checker to notice because this is shell.
  RV_DISPATCH=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    -d '{"files":[],"hunks":[]}' \
    "$BASE/api/v1/projects/$PROJECT_ID/review-supplied-diff" 2>/dev/null || echo "")
  RV_SUPPLIED_STATUS=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST \
    -H "Content-Type: application/json" \
    -d '{"files":[],"hunks":[]}' \
    "$BASE/api/v1/projects/$PROJECT_ID/review-supplied-diff" 2>/dev/null || echo "000")
  assert_status "review-supplied[road-open]: the route answers" "200" "$RV_SUPPLIED_STATUS" "$RV_DISPATCH"
  # An EMPTY run id is the product's way of saying it started nothing, and it is
  # the field a caller branches on. Asserted apart from the report so a dispatch
  # that never ran is attributable on its own marker instead of reddening all
  # seven assertions below with one cause.
  assert_json "review-supplied[dispatch-hands-back-a-run]: a dispatched run can be collected" \
    "'absent' if not (d.get('run_id') or '').strip() else 'present'" \
    "present" "$RV_DISPATCH"

  RV_RUN_ID=$(printf '%s' "$RV_DISPATCH" | python3 -c \
    'import json,sys; print((json.load(sys.stdin).get("run_id") or ""))' 2>/dev/null || echo "")
  # Bounded, and short on purpose: the material builds no unit, so the run has
  # nothing to be busy with and reaches a terminal state on the first read. The
  # loop exists so a slower stack does not turn a healthy run into a red gate;
  # it never turns a RUNNING answer into a pass, because the assertions below
  # read the result and a RUNNING run carries none.
  RV_SUPPLIED=""
  if [ -n "$RV_RUN_ID" ]; then
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      RV_SUPPLIED=$(smoke_curl -s \
        "$BASE/api/v1/projects/$PROJECT_ID/review-runs/$RV_RUN_ID" 2>/dev/null || echo "")
      RV_STATE=$(printf '%s' "$RV_SUPPLIED" | python3 -c \
        'import json,sys; print((json.load(sys.stdin).get("state") or ""))' 2>/dev/null || echo "")
      [ "$RV_STATE" != "RUNNING" ] && break
      sleep 1
    done
  fi
  # Every assertion from here reads the COLLECTED result.
  RV_SUPPLIED=$(printf '%s' "$RV_SUPPLIED" | python3 -c \
    'import json,sys; print(json.dumps((json.load(sys.stdin).get("result") or {})))' 2>/dev/null || echo "{}")
  assert_json "review-supplied[never-covered]: a caller-composed list is NEVER 'covered'" \
    "(d.get('coverage') or {}).get('verdict', 'no-coverage')" "unmeasurable" "$RV_SUPPLIED"
  assert_json "review-supplied[says-why]: the refusal to measure carries its reason" \
    "'nonempty' if ((d.get('coverage') or {}).get('unmeasurable_reason') or '').strip() else 'empty'" \
    "nonempty" "$RV_SUPPLIED"

  # --- the SECOND pass, on the same answer ---------------------------------
  #
  # Block B6 decides whether this run may go into somebody else's merge request
  # with nobody confirming each comment. A publisher reads exactly two things,
  # and both travel here — so all three ways of losing them are reachable on the
  # SAME empty-list call, with no model asked anything:
  #
  #   the object is dropped     -> the publisher gets nothing and cannot tell a
  #                                checked run from an unchecked one. This
  #                                gateway hop has eaten four fields already.
  #   the outcome says SKIPPED  -> no judge is configured. That was the state of
  #                                EVERY run in this product until 2026-09-02,
  #                                so it is the regression this asserts against.
  #   the count arrives ABSENT  -> "nobody looked". A `0` there means "checked,
  #                                nothing refuted", and that is the single
  #                                answer authorising an unconfirmed publish —
  #                                which is why absent and zero must not fold.
  #
  # Why `performed` is right on THIS input: a run with no findings has nothing to
  # re-check, so its pass is COMPLETE rather than skipped. No model can change
  # that answer, which is what makes it assertable here at all.
  assert_json "review-supplied[pass-declared]: the second-pass state crosses at all" \
    "'present' if isinstance(d.get('second_pass'), dict) else 'absent'" \
    "present" "$RV_SUPPLIED"
  assert_json "review-supplied[pass-performed]: a pass with nothing to check is not SKIPPED" \
    "(d.get('second_pass') or {}).get('outcome', 'no-pass')" "performed" "$RV_SUPPLIED"
  # `is None` deliberately, never a truthiness test: the correct value here is 0,
  # and a test that cannot tell 0 from absent is the fold this assertion exists
  # to forbid.
  assert_json "review-supplied[model-count-measured]: a performed pass reports a NUMBER, not absence" \
    "'absent' if (d.get('second_pass') or {}).get('dropped_by_model') is None else 'number'" \
    "number" "$RV_SUPPLIED"

  # --- what the run had RULES to judge against ------------------------------
  #
  # Coverage says how much of the change was looked at. It says nothing about
  # what it was looked at FOR, and the two come apart completely: a run against
  # an EMPTY rulebook prints coverage byte-identically to a run that checked
  # everything and found nothing — the strongest claim this service makes, over
  # a search that could not have found anything. Measured on this deployment:
  # every convention is `audience=authoring`, so every review run today is a run
  # against zero rules.
  #
  # The discriminating state is PRESENCE, not the values. Zeros here are honest
  # — an empty file list builds no unit, so there is nobody to look for rules
  # for — while `null` means "this run recorded no reach AT ALL", which is what
  # every stored run predating the field legitimately carries. Folding them
  # hands the reader "the project has no rules" where the truth is "we did not
  # measure", the inversion the whole type exists against. And this is the hop
  # that has eaten four fields on this gateway.
  assert_json "review-supplied[reach-recorded]: the run says what it had rules to judge against" \
    "'present' if isinstance((d.get('coverage') or {}).get('rule_reach'), dict) else 'absent'" \
    "present" "$RV_SUPPLIED"
  # The fourth number is ORTHOGONAL to the three buckets: units whose file has no
  # node on the base, so no entity-scope rule COULD bind to one. Absent here and
  # a reader cannot tell "no entity rule applied because the file is new" from
  # "the project has no rule for this" — and on this repository that is ~9.6% of
  # changed files (an estimate: the product of two measured shares, 29.4% new
  # files by 32.7% entity-only rules, under an assumption of independence).
  assert_json "review-supplied[reach-names-unreachable]: it counts what no entity rule could reach" \
    "'absent' if ((d.get('coverage') or {}).get('rule_reach') or {}).get('entity_rules_could_not_bind') is None else 'number'" \
    "number" "$RV_SUPPLIED"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zf. Knowledge review: three entries written, their code kept, a save raises no code task ---"
# KC-2.10, KC-2.19, KC-2.20. Only on the project this gate built: it writes entries and presses the
# branch button, and a repository the gate did not make is not its to write into. What is planted
# and what is judged: the leg file's header.
# shellcheck source=scripts/internal/knowledge-review-leg.sh
source "$SCRIPT_DIR/knowledge-review-leg.sh"
if [ -n "${REVIEW_LINES_PROJECT_ID:-}" ] && [ "${RV_PROJECT:-}" = "$REVIEW_LINES_PROJECT_ID" ]; then
  knowledge_review_plant "$REVIEW_LINES_PROJECT_ID" "${RV_REPO:-}"
else
  knowledge_review_plant "" ""
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16y. Review: a real reviewer finds the planted violation, a person marks it not an issue, and a finding nobody confirmed is judged again ---"
# The half 16h declares it cannot hold: a run that JUDGES. 16h keeps its empty file list, where
# no model is asked anything; this leg sends a real one-file diff that breaks a rule it plants,
# and asserts only what does not depend on the model's wording — the run completes, no unit
# fails, a finding lands on the planted line, the second pass runs. Keyed on 15d's answer, not
# on its own outcome: no host worker there means no reviewer here. Why each assertion is shaped
# the way it is: the leg file's header.
# shellcheck source=scripts/internal/review-reviewer-leg.sh
source "$SCRIPT_DIR/review-reviewer-leg.sh"
if [ "${SMOKE_REVIEWER_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  review-reviewer leg (SMOKE_REVIEWER_LEG=0)"
else
  # 16h's run on the lines project's active line, when it started one: the leg reviews that
  # line too and waits for this run to end before its own starts (ADR-165).
  review_reviewer_leg "${PROJECT_ID:-}" "${REVIEW_LINES_PROJECT_ID:-}" \
    "$([ -n "${REVIEW_LINES_PROJECT_ID:-}" ] && [ "${RV_PROJECT:-}" = "${REVIEW_LINES_PROJECT_ID:-}" ] && printf '%s' "${RB_RUN_ID:-}")"
fi

# ──────────────────────────────────────────
echo ""
# ──────────────────────────────────────────
echo "--- 16zd. What a review of a line COVERS: its own change, and a merged one's merge request ---"
#
# A review of a branch is its change from where it left its base, not from the base's tip — and
# for a branch merged by a merge commit, its change as it was in its merge request (ADR-169).
# Production reviewed PROJ-10387 from the tip of a develop that had moved 93 commits: 270 files
# for a branch of 24. The lines fixture carries both shapes; what is asserted, what is read off
# git by the leg itself, and how it was seen red: the leg file's header.
# shellcheck source=scripts/internal/review-lines-fixture.sh
source "$SCRIPT_DIR/review-lines-fixture.sh"
# shellcheck source=scripts/internal/review-range-leg.sh
source "$SCRIPT_DIR/review-range-leg.sh"
if [ "${SMOKE_REVIEW_RANGE_LEG:-1}" = "0" ]; then
  c yellow "  SKIP  review-range leg (SMOKE_REVIEW_RANGE_LEG=0)"
else
  review_range_leg
fi

# SMOKE_DROP_REVIEW_RECEIPT=1 in the child reproduces the lost receipt and reads back UNKNOWN.
review_restart_mode="${SMOKE_REVIEW_RESTART_LEG:-auto}"
if [ "$review_restart_mode" = "0" ]; then
  c yellow "  SKIP  review restart leg (SMOKE_REVIEW_RESTART_LEG=0)"
else
  mapfile -t REVIEW_RESTART_CONTAINERS < <(docker ps -q --filter "label=com.docker.compose.service=review-service")
  if [ "${#REVIEW_RESTART_CONTAINERS[@]}" = "1" ]; then
    if docker exec -i "${REVIEW_RESTART_CONTAINERS[0]}" python - < "$SCRIPT_DIR/review-run-restart-smoke.py"; then
      c green "  PASS  review restart: the interrupted attempt has a reason and a fresh retry completes"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  review restart: the interrupted attempt or its retry could not be collected"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - review restart: the interrupted attempt or its retry could not be collected"
    fi
  elif [ "$review_restart_mode" = "1" ]; then
    c red "  FAIL  review restart: expected one review-service container on the release stand"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - review restart: expected one review-service container on the release stand"
  else
    warn "review restart probe skipped" "Needs one local review-service container to exercise its journal."
  fi
fi

# ──────────────────────────────────────────
echo ""
# ──────────────────────────────────────────
echo "--- 16n. MR review: the switch a person flips must be READABLE BACK ---"
#
# Step 6's sweep reviews the merge requests of every project whose owner asked
# for it. This leg covers the half that needs no forge and no host worker: the
# switch itself, and the MOMENT it stamps.
#
# Why that half is worth a gate of its own. The sweep's whole population is
# `mr_watch_enabled_at IS NOT NULL`, and its window is that same value. So if
# this write silently stops landing, the sweep lists nothing, reviews nothing,
# reports nothing, and the person who turned it on in the UI sees it accepted —
# a feature that is on and does nothing, which is the exact failure the
# reachability convention exists to prevent. Nothing downstream would say so:
# an empty sweep and a broken switch print the same silence.
#
# WHAT THIS LEG DOES NOT COVER, and the skip is DECLARED rather than silent:
# that a review is actually dispatched for an open merge request. That needs a
# forge-backed repository with an MR open on it and a host worker to run the
# model; this fixture is a LOCAL project and the gate stand has no worker. The
# skip condition is a property of the FIXTURE, not of the sweep — which matters,
# because a skip whose condition tracked the mechanism would blind the
# instrument exactly where the defect lives.
if [ -n "${PROJECT_ID:-}" ]; then
  MRW_ON=$(smoke_curl -s -X PUT -H "Content-Type: application/json" \
    -d '{"enabled":true}' "$BASE/api/v1/projects/$PROJECT_ID/mr-watch" || echo '{}')

  # `is None` deliberately, never truthiness. A server answering
  # `enabled=true, enabled_at=null` passes any "did it say yes" check and hands
  # the sweep a window it cannot use: null is "nobody asked", so the project
  # would be watched and unswept forever. The stamp IS the feature.
  assert_json "mr-watch[switch-answers-yes]: turning it on comes back on" \
    "str(d.get('enabled'))" "True" "$MRW_ON"
  assert_json "mr-watch[switch-stamps]: the server names the moment watching began" \
    "'absent' if d.get('enabled_at') is None else 'stamped'" \
    "stamped" "$MRW_ON"

  # The gateway hop that has eaten five fields on this service. The sweep reads
  # its own copy from state-service, so losing it here costs no reviews — it
  # costs the PERSON the only way to see that watching is on.
  MRW_READ=$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID" || echo '{}')
  assert_json "mr-watch[window-reaches-the-reader]: the project says since when" \
    "'absent' if d.get('mr_watch_enabled_at') is None else 'present'" \
    "present" "$MRW_READ"

  # The switch is on — does the sweep LOOK, and does its look reach the review page? A switch
  # that is on and a sweep that does nothing read the same until ADR-147; the leg's header says
  # what each marker holds and how it was seen red.
  MRW_SINCE=$(echo "$MRW_ON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('enabled_at') or '')" 2>/dev/null || echo "")
  mr_sweep_leg "$PROJECT_ID" "$MRW_SINCE"

  # Off again — both because the run must not leave a watched project behind,
  # and because `enabled` is DERIVED from the stamp rather than echoed. A server
  # that flipped a boolean and kept the moment would answer `true` here.
  MRW_OFF=$(smoke_curl -s -X PUT -H "Content-Type: application/json" \
    -d '{"enabled":false}' "$BASE/api/v1/projects/$PROJECT_ID/mr-watch" || echo '{}')
  assert_json "mr-watch[switch-off-clears-the-window]: off leaves no moment behind" \
    "'still-watching' if (d.get('enabled') or d.get('enabled_at') is not None) else 'cleared'" \
    "cleared" "$MRW_OFF"

  c yellow "  SKIP  mr-review dispatch (no forge-backed MR and no host worker in this fixture)"
  c yellow "        the sweep's own decisions are pinned in tests/unit/test_orchestrator/"
  c yellow "        test_a_review_is_dispatched_before_it_is_recorded.py"
else
  c yellow "  SKIP  MR review switch (no project was created)"
fi

# ──────────────────────────────────────────
echo ""
echo "--- 16zg. Knowledge review: a new entry is compared with its neighbours, and the verdict reaches the reader ---"
# KC-2.10, KC-2.20, scenario S-1: after the quiet window a sweep raises the pair, the reviewer's verdict
# is applied, and the hook's road tells B and A only as what B replaced. S-4 with a checked entry
# (KC-2.27): main moves under U and is analysed again, U is checked there, and a line cut from the new
# main is reviewed and read as that review found it. It moves the fixture's main, so it runs last.
knowledge_review_leg

# ──────────────────────────────────────────
echo "--- 17. Cleanup: remove the projects this run created ---"
# Best-effort and last, so a failure here can never mask a real one above. Left
# undone, every run leaves two projects plus a full graph partition behind, and
# the install fills with smoke-test-N until somebody stops running the script.
# ``DELETE /projects/{id}`` is a Danger-Zone route: it requires a body whose
# ``confirm_name`` matches the project's name, so a curl-mistype cannot cascade
# a graph away. Sending it is the whole reason the two names are literals here.
#
# The deletion runs in the background (ADR-180): 202 is "asked", and the cleanup waits for the 404
# that says it is done. A deletion that was accepted and did not finish is a FAIL naming the step
# the product says it stopped at — the product promised it; a refused request stays a warning,
# as it always was, because nothing was started.
cleanup_project() {
  local pid="$1" name="$2"
  [ -n "$pid" ] || return 0
  local code
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    -H "Content-Type: application/json" \
    -d "{\"confirm_name\":\"$name\"}" "$BASE/api/v1/projects/$pid" || echo "ERR")
  # Asked and accepted, or already gone: the owner forgets it. A refusal keeps it owned, and the
  # shell's exit asks once more (smoke-projects.sh).
  smoke_project_deleted "$pid" "$code"
  case "$code" in
    202) ;;
    404)
      c green "  PASS  DELETE /projects/$pid ($name) — already gone"
      PASS=$((PASS + 1))
      return 0 ;;
    *)
      warn "could not delete smoke project $name (HTTP $code)" "remove it by hand so the next run starts clean"
      return 0 ;;
  esac
  if smoke_wait_purge "$pid" delete; then
    c green "  PASS  DELETE /projects/$pid ($name) — gone"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  deleting $name did not finish in ${SMOKE_PURGE_TIMEOUT}s — $SMOKE_PURGE_LAST"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - deleting $name ($pid) did not finish: $SMOKE_PURGE_LAST"
  fi
}
# What this run still owns, oldest first: the smoke's two, the project 16h builds from the lines
# fixture (review-lines-leg.sh) when it built one, and any a leg could not remove itself. Read off the
# owner, not listed here: until 2026-10-25 three calls named them, and a project made by any other
# road than a full run reaching this line stayed on the stand (smoke-projects.sh).
while IFS=$'\t' read -r owned_id owned_name; do
  cleanup_project "$owned_id" "$owned_name"
done < <(smoke_owned_projects)

# There is no DELETE for users, so the account this run created is DEACTIVATED
# instead. Leaving a live login behind on every smoke run is the kind of debris
# that becomes a security finding a year later.
if [ -n "${NEW_USER_ID:-}" ]; then
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X PATCH \
    -H "Content-Type: application/json" -d '{"is_active":false}' \
    "$BASE/api/v1/admin/users/$NEW_USER_ID" || echo "ERR")
  if [ "$code" = "200" ]; then
    c green "  PASS  deactivated the smoke user"
    PASS=$((PASS + 1))
  else
    warn "could not deactivate smoke user $NEW_USER_ID (HTTP $code)" "deactivate it by hand"
  fi
fi

# ──────────────────────────────────────────
echo ""
echo "--- 17b. Deleted tasks: the sweep that ends their workflows is armed ---"
# The workspace leg deleted its task above, and a deleted task's lifecycle workflow stays Running
# until the orphan sweep ends it. That sweep shipped switched off and ran on no install (ADR-145).
# shellcheck source=scripts/internal/lifecycle-backstop-leg.sh
source "$SCRIPT_DIR/lifecycle-backstop-leg.sh"
lifecycle_backstop_leg

# ──────────────────────────────────────────
echo ""
echo "--- 17c. Analysis of a forge project takes the branch it was asked for ---"
# The smoke's own project is local — a symlink — so the clone and the fetch that ADR-131 fixed
# never run for it. This leg analyses a forge project served by a scripted forge on this host,
# twice, with a tag named like the branch planted on a commit the branch never held.
# shellcheck source=scripts/internal/branch-analysis-leg.sh
source "$SCRIPT_DIR/branch-analysis-leg.sh"
branch_analysis_leg

# ──────────────────────────────────────────
echo ""
echo "--- 17d. Deleting and clearing a project finish, and keep what people wrote ---"
# Both run in the background since ADR-180. This leg analyses a project of its own, writes one
# knowledge entry, clears it (the entry must stay, what the analysis marked must go), then deletes
# it (404, nothing left under its id or its overlays, the entry in the archive).
# shellcheck source=scripts/internal/project-purge-leg.sh
source "$SCRIPT_DIR/project-purge-leg.sh"
project_purge_leg

# ──────────────────────────────────────────
echo ""
echo "--- 17g. GitHub issues reach the project they are bound to ---"
# ADR-173/174. A scripted GitHub on this host, a link to one of its issues, a binding with a
# month's horizon, and one sweep of that binding: which issues arrive, which stay out, and what
# closed the one that is closed. The leg opens ticketing-service's outbound guard to this host for
# its own minutes and puts it back — read the leg's first paragraph before running it on a stand.
# shellcheck source=scripts/internal/github-tickets-leg.sh
source "$SCRIPT_DIR/github-tickets-leg.sh"
github_tickets_leg

# ──────────────────────────────────────────
echo ""
echo "--- 17i. A GitHub App connects GitHub, and its repository becomes an analysed project ---"
# OC-4.1. GitHub is the forge of the open build, and this leg walks its forge road. A scripted
# GitHub App on this host — the admin saves it, the
# leg's user installs it, a project from the installation's repository is analysed; then a pasted
# link to a public repository outside the installation becomes a read-only project (ADR-172), and
# a workspace task on the installation's project pushes its branch and opens a pull request
# (OC-4.2, github-push-lib.sh: its own machine and fake agent, the insteadOf mine armed), and a review
# finding is published into that pull request, read back from its journal and refused twice; last, pull
# requests opened from forks walk the fork road (fork-mr-road.sh) on GitHub (github-fork-lib.sh). The leg swaps
# the stand's GitHub App for its own for its minutes and recreates forge-service, then puts both
# back — read the leg's first paragraph before running it on a stand.
# shellcheck source=scripts/internal/github-app-leg.sh
source "$SCRIPT_DIR/github-app-leg.sh"
github_app_leg

# ──────────────────────────────────────────
echo ""
echo "--- 17l. A developer VM installs the agent from the network when Council serves no archive ---"
# OC-7.3. The open build's ui serves the pieces a VM builds the agent's runtime from (manifest
# `from_network`) instead of the archive. The leg stages that origin from this tree, enrols a machine,
# and runs the Enrol VM one-liner on a clean Ubuntu with internet; the agent must come online. It
# needs the internet and takes minutes — read the leg's first paragraph before running it on a stand.
# shellcheck source=scripts/internal/agent-from-network-leg.sh
source "$SCRIPT_DIR/agent-from-network-leg.sh"
agent_from_network_leg

# ──────────────────────────────────────────
echo ""
echo "--- 17h. Legs this build adds ---"
# A build may bring smoke legs of its own for what it adds to the product. SMOKE_MORE_LEGS names
# their files; each is sourced here and run, and one that was named and could not run is a FAIL.
# Read the first paragraph of each named leg before running it on a stand.
# shellcheck source=scripts/internal/smoke-more-legs.sh
source "$SCRIPT_DIR/smoke-more-legs.sh"
smoke_more_legs

# ──────────────────────────────────────────
echo ""
echo "========================================"
echo "  Results: $PASS passed, $FAIL failed, $WARN warned"
echo "========================================"
if [ "$WARN" -gt 0 ]; then
  echo ""
  c yellow "Warnings (reported, not failed):"
  echo -e "$WARNINGS"
fi
if [ "$FAIL" -gt 0 ]; then
  echo ""
  c red "Failures:"
  echo -e "$ERRORS"
  exit 1
fi
}; exit
