#!/usr/bin/env bash
# shellcheck shell=bash
#
# Gate leg 17c — an analysis of a forge project takes exactly the branch it was asked for.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters, `c`, `warn`, `smoke_curl`, `$BASE`, `$AUTH` and the analysis timeouts read here.
#
# ## What this exists to catch
#
# ADR-131. The analysis fetched its branch and then checked out `FETCH_HEAD` — ONE file per clone,
# rewritten by every fetch. On production (big-crm, 2026-09-22) the branch mirror fetched into
# the same clone in the same second, the checkout took the first line of the MIRROR's list, and an
# eighteen-month-old branch was analysed as the default one and recorded COMPLETED.
#
# The smoke's own project could never show it: a LOCAL repository is materialised as a symlink, so
# no clone and no fetch run for it at all. This leg gives the gate the road that does run them — a
# GitHub project whose repository is a PUBLIC repository of the scripted GitHub on this host
# (`fake-github/fake_github.py --public-git-root`), reached from the orchestrator as
# host.docker.internal. The promise is the clone's, not the forge's: GitHub is simply the forge the
# open build carries (OC-4.2).
#
# ## The trap needs no race
#
# The repository carries a branch `main` AND a lightweight tag `main` on a commit the branch never
# held. `git fetch origin main` resolves the short name by git's own precedence, tag before branch,
# so the old code fetched the TAG and checked it out as the branch. A fresh `clone -b main` is not
# fooled, which is why the leg analyses TWICE: the first run clones, the branch moves, and the
# second run fetches into the existing clone — the road the defect lived on.
#
#   D    decoy.py  class SmokeTagDecoy    <- tag `main`, never on the branch
#   M1   base.py   class SmokeBranchBase  <- `main` for the first analysis (decoy.py removed)
#   M2   tip.py    class SmokeBranchTip   <- `main` for the second analysis
#
# ## What it asserts
#
#   branch-analysis[clone-took-the-branch]  the first analysis COMPLETED and recorded M1 as the
#                                           head it analysed (`repo_heads` of the job);
#   branch-analysis[took-the-branch]        the second recorded M2, and its graph holds
#                                           SmokeBranchTip;
#   branch-analysis[not-the-tag]            its graph does not hold SmokeTagDecoy — read beside a
#                                           control that the same search DOES find SmokeBranchBase,
#                                           or "not found" could be a search that sees nothing.
#
# The last two stand on a positive control: the orchestrator's own log line for the FETCH path,
# for this project, during the second analysis. A second analysis that re-cloned would take the
# branch on the old code too, so without that line the leg reports what it could not verify
# instead of passing on a road it never saw taken. A FAIL is reported regardless: a tag's commit
# in the graph is a broken promise whichever road put it there.
#
# ## Whose identity
#
# Its own user, minted and retired here, never the operator. Under the operator the orchestrator
# would ask for a clone token from the operator's real forge connections — the class of the
# push-leg incident of August 2026. This user has no GitHub App installation, so forge-service
# refuses the token without asking GitHub, and the clone runs anonymously, as it does for any
# public repository — which the scripted GitHub serves.
#
# ## Skips, declared and never silent
#
# Switched off (a SKIP line), no docker, no orchestrator container, an orchestrator that cannot resolve
# host.docker.internal, a fixture repository or forge that could not be made, a user or project
# that could not be created: the road was not driven, and the leg says so. None of these depends
# on how a checkout picks its commit, so a skip cannot hide the defect it exists to catch.
#
# How to see it red: an orchestrator built from a copy of the sources whose `_try_fetch_checkout`
# fetches `origin <branch>` and checks out FETCH_HEAD — the old code. Offline, against a stub API
# that analyses through the real forge:
# tests/unit/test_release_gate/test_the_branch_analysis_leg_sees_the_tag_taken.py.
#
# Returns 0 ALWAYS, like every other leg: this runs under the smoke's `set -euo pipefail`.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

BRANCH_ANALYSIS_FORGE_PORT="${BRANCH_ANALYSIS_FORGE_PORT:-8097}"
# The password of the user this leg mints for itself. It exists for the minutes between that
# user's creation and its deactivation, on an account that owns nothing but this run's project —
# the same honest shape as PUSH_LEG_PASSWORD, and named once for the same reason.
# Every project this leg creates is owned by the shell running it until its deletion is confirmed,
# and deleted on that shell's way out if it is still owned (smoke-projects.sh).
# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"

BRANCH_ANALYSIS_PASSWORD="smoke-branch-analysis-pw"
_BA_DECOY="SmokeTagDecoy"
_BA_BASE="SmokeBranchBase"
_BA_TIP="SmokeBranchTip"
# The orchestrator's own line for the fetch road (clone_repo._try_fetch_checkout). Its offline
# gate reads the producer to keep the two spelled alike.
_BA_FETCH_LINE="clone_or_pull_repo: fetching branch=main"

# git with no ambient configuration: the fixture must not depend on the operator's gitconfig.
_ba_git() {
  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null \
    GIT_AUTHOR_NAME=smoke GIT_AUTHOR_EMAIL=smoke@ai-council.local \
    GIT_COMMITTER_NAME=smoke GIT_COMMITTER_EMAIL=smoke@ai-council.local \
    git "$@"
}

# `_ba_commit <work> <file> <class> <message>` — add one class, commit everything; prints the sha.
_ba_commit() {
  local work="$1" file="$2" class="$3" message="$4"
  printf 'class %s:\n    """%s"""\n' "$class" "$message" >"$work/$file" || return 1
  _ba_git -C "$work" add -A || return 1
  _ba_git -C "$work" commit -q -m "$message" || return 1
  _ba_git -C "$work" rev-parse HEAD
}

# `_ba_verdict_line <job json>` — "STATUS<TAB>head<TAB>error" off one analysis job.
_ba_verdict_line() {
  python3 -c '
import json, sys
try:
    job = json.load(sys.stdin)
except ValueError:
    job = {}
heads = job.get("repo_heads") or {}
head = next(iter(heads.values())) if len(heads) == 1 else ("-" if not heads else "several:" + ",".join(heads))
error = (job.get("error_message") or "").replace("\t", " ").replace("\n", " ")
print("\t".join([str(job.get("status") or "?"), head, error[:300]]))
' 2>/dev/null || printf '?\t-\tunreadable job record\n'
}

branch_analysis_leg() {
  # Initialised, not merely declared: this runs under `set -u`, and the cleanup reads them all.
  local orch="" work="" git_root="" bare="" run_tag="" forge_pid="" forge_log=""
  local sha_decoy="" sha_m1="" sha_m2="" canonical_url="" project_name="" project_id=""
  local leg_email="" leg_user_id="" leg_create="" leg_code="" leg_token="" LEG_AUTH=""
  local create_raw="" create_code="" first="" second="" status="" head="" error="" since=""
  local fetched="" tip="" decoy="" base=""

  # --- the leg user's own calls ------------------------------------------------------------
  # Prints the body, then the HTTP code on the last line. Logs in once more on a 401: the token
  # lives ten minutes, and two analyses on a loaded stand can take longer.
  _ba_login() {
    leg_token=$(curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/auth/login" \
      -d "{\"email\":\"$leg_email\",\"password\":\"$BRANCH_ANALYSIS_PASSWORD\"}" \
      | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null \
      || echo "")
    LEG_AUTH="Authorization: Bearer $leg_token"
    [ -n "$leg_token" ]
  }
  _ba_api() {
    local method="$1" path="$2" body="${3:-}" out=""
    local -a args=(-s -w "\n%{http_code}" -X "$method" -H "$LEG_AUTH")
    if [ -n "$body" ]; then args+=(-H "Content-Type: application/json" -d "$body"); fi
    out=$(curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000')
    if [ "${out##*$'\n'}" = "401" ] && _ba_login; then
      args=(-s -w "\n%{http_code}" -X "$method" -H "$LEG_AUTH")
      if [ -n "$body" ]; then args+=(-H "Content-Type: application/json" -d "$body"); fi
      out=$(curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000')
    fi
    printf '%s\n' "$out"
  }
  # Start one analysis of the leg's project and wait for its terminal state.
  _ba_analyse() {
    local out="" job="" deadline=""
    out=$(_ba_api POST /api/v1/analysis "{\"project_id\":\"$project_id\"}")
    job=$(python3 -c "import sys,json; print(json.load(sys.stdin).get('job_id',''))" \
      <<<"${out%$'\n'*}" 2>/dev/null || echo "")
    if [ -z "$job" ]; then
      printf 'NOT STARTED\t-\tPOST /analysis answered HTTP %s: %s\n' "${out##*$'\n'}" "${out:0:200}"
      return 0
    fi
    deadline=$(( $(date +%s) + ${SMOKE_ANALYSIS_TIMEOUT:-900} ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
      out=$(_ba_api GET "/api/v1/analysis/$job")
      out=$(_ba_verdict_line <<<"${out%$'\n'*}")
      case "${out%%$'\t'*}" in
        COMPLETED|FAILED|CANCELLED) printf '%s\n' "$out"; return 0 ;;
      esac
      sleep "${SMOKE_POLL_INTERVAL:-5}"
    done
    printf 'TIMED OUT\t-\tno terminal state within %ss\n' "${SMOKE_ANALYSIS_TIMEOUT:-900}"
  }
  # yes / no / unreadable — whether the project's graph holds a Class with exactly this name.
  _ba_has_class() {
    local out=""
    out=$(_ba_api GET "/api/v1/projects/$project_id/search?q=$1&label=Class&limit=20")
    if [ "${out##*$'\n'}" != "200" ]; then echo "unreadable (HTTP ${out##*$'\n'})"; return 0; fi
    python3 -c '
import json, sys
try:
    results = json.loads(sys.stdin.read()).get("results") or []
except ValueError:
    print("unreadable"); raise SystemExit(0)
print("yes" if any(r.get("name") == sys.argv[1] for r in results if isinstance(r, dict)) else "no")
' "$1" <<<"${out%$'\n'*}" 2>/dev/null || echo "unreadable"
  }
  # yes / no / unreadable — whether the orchestrator logged the FETCH road for this project.
  _ba_fetched_into_the_clone() {
    local logs="" line=""
    if ! logs=$(docker logs --since "$since" "$orch" 2>&1); then echo "unreadable"; return 0; fi
    # Matched in-process: a `grep -q` behind a pipe can read a match as a miss under pipefail.
    while IFS= read -r line; do
      case "$line" in *"$_BA_FETCH_LINE"*"/$project_id/"*) echo "yes"; return 0 ;; esac
    done <<<"$logs"
    echo "no"
  }
  _ba_drop() {
    if [ -n "$forge_pid" ]; then
      kill "$forge_pid" 2>/dev/null || true
      wait "$forge_pid" 2>/dev/null || true
    fi
    if [ -n "$project_id" ]; then
      local gone=""
      gone=$(_ba_api DELETE "/api/v1/projects/$project_id" "{\"confirm_name\":\"$project_name\"}")
      smoke_project_deleted "$project_id" "${gone##*$'\n'}"
    fi
    # Deactivation, not deletion (DELETE /admin/users is 405), and its status is READ: a failed
    # one leaves an active admin account whose password is a literal in this file.
    if [ -n "$leg_user_id" ]; then
      local retire=""
      retire=$(smoke_curl -s -o /dev/null -w '%{http_code}' -X PATCH \
        -H "Content-Type: application/json" -d '{"is_active":false}' \
        "$BASE/api/v1/admin/users/$leg_user_id" || echo "000")
      case "$retire" in
        2??) : ;;
        *) warn "the branch-analysis leg's own user was NOT deactivated (HTTP $retire)" \
             "an ACTIVE admin account is left: $leg_email (id $leg_user_id); deactivate it by hand" ;;
      esac
    fi
    if [ -n "$work" ]; then rm -rf "$work"; fi
    if [ -n "$forge_log" ]; then rm -f "$forge_log"; fi
    return 0
  }

  # ---- 0. switched off --------------------------------------------------------------------
  # A declared SKIP, not a WARN, like the hooks-install leg: the switch is somebody's deliberate
  # choice, and the whole-smoke offline fixture that switches this leg off counts warnings exactly.
  if [ "${SMOKE_BRANCH_ANALYSIS_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  branch-analysis leg (SMOKE_BRANCH_ANALYSIS_LEG=0) — that an analysis of a forge project takes the branch it was asked for is NOT verified on this run"
    return 0
  fi

  # ---- 1. the orchestrator can reach this host --------------------------------------------
  if ! command -v docker >/dev/null 2>&1; then
    warn "branch-analysis NOT checked: no docker on this host" \
      "the orchestrator's reach to host.docker.internal and its log could not be read"
    return 0
  fi
  local -a orchs=()
  mapfile -t orchs < <(docker ps -q --filter "label=com.docker.compose.service=orchestrator" 2>/dev/null || true)
  orch="${orchs[0]:-}"
  if [ -z "$orch" ]; then
    warn "branch-analysis NOT checked: no orchestrator container of this stack" \
      "nothing here could clone the scripted forge"
    return 0
  fi
  if ! docker exec "$orch" getent hosts host.docker.internal >/dev/null 2>&1; then
    warn "branch-analysis NOT checked: the orchestrator cannot resolve host.docker.internal" \
      "compose declares it (extra_hosts host-gateway); a container created without it, or a \
daemon writing 'invalid IP' for host-gateway, leaves the scripted forge unreachable — the clone \
and the fetch were not exercised"
    return 0
  fi

  # ---- 2. the repository: a tag named like the branch -------------------------------------
  run_tag=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')
  work=$(mktemp -d)
  git_root="$work/forge"
  bare="$git_root/smoke/branch-analysis-$run_tag.git"
  if ! { mkdir -p "$git_root/smoke" "$work/tree" \
      && _ba_git init -q --bare --initial-branch=main "$bare" \
      && _ba_git init -q --initial-branch=main "$work/tree"; }; then
    warn "branch-analysis NOT checked: the fixture repository could not be made" "git init failed"
    _ba_drop; return 0
  fi
  # D carries only the decoy; M1 removes it and adds the base; M2 keeps the base and adds the tip,
  # so the base's class is in the graph of BOTH analyses — the control the last marker reads.
  sha_decoy=$(_ba_commit "$work/tree" decoy.py "$_BA_DECOY" "only the tag names this commit" || echo "")
  rm -f "$work/tree/decoy.py"
  sha_m1=$(_ba_commit "$work/tree" base.py "$_BA_BASE" "the branch before the second analysis" || echo "")
  sha_m2=$(_ba_commit "$work/tree" tip.py "$_BA_TIP" "the branch tip of the second analysis" || echo "")
  if [ -z "$sha_decoy" ] || [ -z "$sha_m1" ] || [ -z "$sha_m2" ] \
      || ! _ba_git -C "$work/tree" push -q "$bare" "$sha_m1:refs/heads/main" "$sha_decoy:refs/tags/main"; then
    warn "branch-analysis NOT checked: the fixture repository could not be made" "a commit or push failed"
    _ba_drop; return 0
  fi

  # ---- 3. the scripted GitHub serving it as a public repository -------------------------------
  # Its issues half needs a repository and a token, and this leg reads neither; git_http, which
  # hands a request to git http-backend, sits beside the other scripted forges.
  forge_log=$(mktemp)
  PYTHONPATH="$SCRIPT_DIR/fake-forge" python3 "$SCRIPT_DIR/fake-github/fake_github.py" \
    --port "$BRANCH_ANALYSIS_FORGE_PORT" --repo "smoke/issues-$run_tag" --token "unused-$run_tag" \
    --public-git-root "$git_root" >"$forge_log" 2>&1 &
  forge_pid=$!
  for _ in $(seq 1 20); do
    case "$(cat "$forge_log")" in *"listening on"*) break ;; esac
    sleep 0.5
  done
  case "$(cat "$forge_log")" in
    *"listening on"*) : ;;
    *) warn "branch-analysis NOT checked: the scripted GitHub never started" "$(tail -n 1 "$forge_log")"
       _ba_drop; return 0 ;;
  esac

  # ---- 4. an identity of this leg's own -------------------------------------------------------
  leg_email="branch-analysis-$run_tag@ai-council.local"
  leg_create=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
    "$BASE/api/v1/admin/users" \
    -d "{\"email\":\"$leg_email\",\"name\":\"Branch Analysis Leg\",\"password\":\"$BRANCH_ANALYSIS_PASSWORD\",\"role\":\"admin\"}" \
    || echo "")
  leg_code="${leg_create##*$'\n'}"
  case "$leg_code" in
    2??) leg_user_id=$(python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" \
           <<<"${leg_create%$'\n'*}" 2>/dev/null || echo "") ;;
  esac
  if [ -z "$leg_user_id" ]; then
    warn "branch-analysis NOT checked: could not create the leg's own user (HTTP ${leg_code:-?})" \
      "it will not run under the operator's account instead"
    _ba_drop; return 0
  fi
  if ! _ba_login; then
    warn "branch-analysis NOT checked: the leg's own user could not log in ($leg_email)" \
      "it will not run under the operator's account instead"
    _ba_drop; return 0
  fi

  # ---- 5. a GitHub project on that repository -------------------------------------------------
  # A unique canonical_url per run: `repositories.canonical_url` is unique install-wide, and a
  # constant one would make this leg hostage to any earlier run whose cleanup did not finish.
  project_name="smoke-branch-analysis-$run_tag"
  canonical_url="http://host.docker.internal:$BRANCH_ANALYSIS_FORGE_PORT/smoke/branch-analysis-$run_tag.git"
  create_raw=$(_ba_api POST /api/v1/projects \
    "{\"name\":\"$project_name\",\"provider\":\"github\",\"provider_project_id\":\"smoke/branch-analysis-$run_tag\",\"canonical_url\":\"$canonical_url\",\"default_branch\":\"main\",\"language\":\"python\"}")
  create_code="${create_raw##*$'\n'}"
  case "$create_code" in
    2??) project_id=$(python3 -c "import sys,json; print(json.load(sys.stdin).get('id',''))" \
           <<<"${create_raw%$'\n'*}" 2>/dev/null || echo "") ;;
  esac
  if [ -z "$project_id" ]; then
    warn "branch-analysis NOT checked: could not create the forge project (HTTP ${create_code:-?})" \
      "$(printf '%s' "${create_raw%$'\n'*}" | head -c 300)"
    _ba_drop; return 0
  fi
  smoke_own_project "$project_id" "$project_name"

  # ---- 6. the first analysis clones -----------------------------------------------------------
  first=$(_ba_analyse)
  IFS=$'\t' read -r status head error <<<"$first"
  if [ "$status" = "COMPLETED" ] && [ "$head" = "$sha_m1" ]; then
    c green "  PASS  branch-analysis[clone-took-the-branch] — a fresh clone analysed main at ${sha_m1:0:12}, not the tag"
    PASS=$((PASS + 1))
  else
    local why="ended $status"
    if [ "$status" = "COMPLETED" ]; then
      why="recorded head ${head:0:12} where main was ${sha_m1:0:12}"
      [ "$head" = "$sha_decoy" ] && why="$why — the commit the tag \`main\` names"
    fi
    c red "  FAIL  branch-analysis[clone-took-the-branch] — the first analysis of a forge project $why${error:+: $error}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - branch-analysis[clone-took-the-branch]: $why${error:+: $error}"
    if [ "$status" != "COMPLETED" ]; then
      warn "branch-analysis[took-the-branch] and [not-the-tag] NOT verified" \
        "without a first analysis there is no clone for the second one to fetch into"
      _ba_drop; return 0
    fi
  fi

  # ---- 7. the branch moves; the tag stays on the decoy ----------------------------------------
  if ! _ba_git -C "$work/tree" push -q "$bare" "$sha_m2:refs/heads/main"; then
    warn "branch-analysis[took-the-branch] and [not-the-tag] NOT verified" \
      "the fixture's branch could not be moved to its tip"
    _ba_drop; return 0
  fi

  # ---- 8. the second analysis fetches into the existing clone ---------------------------------
  since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  second=$(_ba_analyse)
  IFS=$'\t' read -r status head error <<<"$second"
  if [ "$status" != "COMPLETED" ]; then
    c red "  FAIL  branch-analysis[took-the-branch] — the second analysis ended $status${error:+: $error}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - branch-analysis[took-the-branch]: the second analysis ended $status"
    warn "branch-analysis[not-the-tag] NOT verified" "the second analysis did not complete"
    _ba_drop; return 0
  fi
  fetched=$(_ba_fetched_into_the_clone)
  tip=$(_ba_has_class "$_BA_TIP")
  decoy=$(_ba_has_class "$_BA_DECOY")
  base=$(_ba_has_class "$_BA_BASE")
  local unearned="the orchestrator log shows no fetch into the existing clone for this project \
($fetched) — a second analysis that re-cloned takes the branch on the OLD code too, so this road \
was NOT verified on this run"

  # took-the-branch
  if [ "$head" != "$sha_m2" ]; then
    local where="recorded head ${head:0:12} where main was ${sha_m2:0:12}"
    if [ "$head" = "$sha_decoy" ]; then where="$where — it checked out the tag \`main\`, not the branch"
    elif [ "$head" = "$sha_m1" ]; then where="$where — the previous head: the fetch did not move it"; fi
    c red "  FAIL  branch-analysis[took-the-branch] — $where"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - branch-analysis[took-the-branch]: $where"
  elif [ "$tip" != "yes" ]; then
    c red "  FAIL  branch-analysis[took-the-branch] — recorded main's tip, but its graph has no $_BA_TIP (search: $tip)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - branch-analysis[took-the-branch]: the graph lacks the tip's class ($tip)"
  elif [ "$fetched" != "yes" ]; then
    warn "branch-analysis[took-the-branch] NOT verified" "$unearned"
  else
    c green "  PASS  branch-analysis[took-the-branch] — the fetch into the clone analysed main's tip ${sha_m2:0:12}"
    PASS=$((PASS + 1))
  fi

  # not-the-tag
  if [ "$decoy" = "yes" ]; then
    c red "  FAIL  branch-analysis[not-the-tag] — the graph holds $_BA_DECOY, a class only the tag \`main\`'s commit has"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - branch-analysis[not-the-tag]: the graph holds the tag's class $_BA_DECOY"
  elif [ "$base" != "yes" ] || [ "$decoy" != "no" ]; then
    warn "branch-analysis[not-the-tag] NOT verified" \
      "the control failed: $_BA_BASE found=$base, $_BA_DECOY found=$decoy — 'not found' cannot be read as an answer"
  elif [ "$fetched" != "yes" ]; then
    warn "branch-analysis[not-the-tag] NOT verified" "$unearned"
  else
    c green "  PASS  branch-analysis[not-the-tag] — the graph has $_BA_BASE and not the tag's $_BA_DECOY"
    PASS=$((PASS + 1))
  fi

  _ba_drop
  return 0
}
