#!/usr/bin/env bash
# shellcheck shell=bash
#
# Gate leg 17i — a person connects GitHub to Council through a GitHub App of their own and gets an
# analysed project (OC-4.1): the road the open build of Council offers for a forge.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters, `c`, `warn`, `smoke_curl`, `$BASE`, `$AUTH`, `$SCRIPT_DIR` and the analysis timeouts.
#
# ## What it changes on the stand — first, because it is the one thing a reader must know
#
# * **The stand's GitHub App, for the leg's minutes.** The App ID and private key live in the
#   deployment's `system_config` (`forge.github.app_id`, `forge.github.app_private_key_pem`), one
#   App per Council. The leg saves the stand's pair first — read inside forge-service through
#   state-service's `GetSystemConfig`, kept in a file only its owner can read — writes an App of
#   its own through the admin API, and writes the saved pair back the same way before it leaves
#   (a key the stand did not have is deleted). `github-app[restored]` asserts that state-service
#   then answers exactly what it answered before. While the leg runs, the stand's real GitHub
#   projects cannot mint tokens. A gate killed in the middle leaves the leg's App in place: the
#   leg prints, before it writes anything, the file that holds the stand's pair.
# * **forge-service, for the same minutes** (stand-recreate-lib.sh): recreated with its outbound
#   guard opened to this host (`host.docker.internal`) and `AI_COUNCIL_GITHUB_API_BASE_URL` pointed
#   at the scripted GitHub; recreated back afterwards, and `github-app[closed-again]` asserts that —
#   judged by what the container holds. The App is written BEFORE each recreate: forge-service
#   keeps the App it minted tokens with for its whole life, so a fresh process is what makes the
#   written App the one in use. It recreates nothing when that would change more than those values
#   (a compose edit or a rebuilt image not deployed yet).
#
# ## What this exists to catch
#
# GitHub is the one forge of the open build (OC-D2), and until this leg no smoke leg walked its
# forge road at all. This drives it through the
# product — gateway, forge-service, state-service, the orchestrator's clone and the analysis —
# against a scripted GitHub that answers as GitHub does for an App (`fake-github/github_app.py`,
# checked against the code that reads it by
# tests/unit/test_release_gate/test_the_fake_github_app_answers_what_the_forge_reads.py).
#
# ## What it asserts
#
#   github-app[configured]    an App ID and private key saved through Settings' own API reach
#                             forge-service: its Test button answers ok — the scripted GitHub
#                             names the App only to a JWT signed with that key and naming that ID;
#   github-app[installed]     the leg's own user presses Install: the link forge-service built is the
#                             App's page as GitHub named it, the install page sends the person back
#                             to the Setup URL with the installation and the state, the callback's
#                             own verdict carries no forge_error, and the installation's repository
#                             is listed with the right to push — read through an installation token;
#   github-app[analysed]      a project made from that repository is analysed to COMPLETED at the head
#                             of its default branch with its class in the graph — the scripted git
#                             takes only `x-access-token` and a token the App minted;
#   github-app[restored]      after the leg, state-service holds the stand's App ID and key exactly as
#                             before (compared by fingerprint, never printed);
#   github-app[closed-again]  after the leg, forge-service holds the two values and the compose
#                             configuration it held before.
#
# And, while the App and its installation are in place, the road of a pasted link on GitHub (ADR-172)
# — a PUBLIC repository of another owner, outside the installation, which
# GitHub reads to any installation token (`--public-git-root` of the scripted GitHub):
#
#   github-by-link[resolved]        a DEEP link (a file on a branch) to that repository answers 200 with
#                                   the repository it names — its path, and the clone address GitHub
#                                   gives — not the installation's repository, not a path cut wrong;
#   github-by-link[read-only]       that answer does not say `writable: true`: the App is not installed
#                                   there, so the dialog marks the project read-only before it exists
#                                   (`false` and `null` both read as read-only for a link; a missing
#                                   field is a hop that dropped it);
#   github-by-link[writable]        a link to the installation's repository says `writable: true` — the
#                                   control that the field is GitHub's word, not a constant;
#   github-by-link[unknown-is-404]  a link to a repository GitHub does not show is 404 with
#                                   forge-service's sentence, not a server fault;
#   github-by-link[analysed]        a project made from the first answer is analysed to COMPLETED at the
#                                   commit the link names, its class in the graph — cloned without a
#                                   credential, as a push token for another owner's repository is 422.
#
# And, still while the installation is in place, a workspace task on the leg's project pushes its
# branch and opens a pull request, and a review finding is published into it (github-push-lib.sh):
# github-push[landed|narrowed|pull-request], github-publish[posted|journal|not-twice].
#
# And, last, once the installation's project is analysed, the fork road (ADR-181) on GitHub
# (github-fork-lib.sh): pull requests opened from three public forks, each from its `main`, are listed,
# mirrored and reviewed on their own lines `pull/<n>` — the markers fork-mr[…] of fork-mr-road.sh, the
# review half when section 15d found a host worker.

# A step is judged only on the one before it having held: otherwise it is "NOT verified", not a
# second red that would read like a second defect.
#
# ## Whose identity
#
# The App is the deployment's, so the operator writes it, as an administrator would. The
# installation and the project are per-user state: a user of the leg's own, minted and retired
# here. Its installation and project are taken back before it is retired.
#
# ## Skips, declared and never silent
#
# Switched off (a SKIP line); no docker; a forge-service or orchestrator container missing or unable
# to resolve host.docker.internal; a forge-service that recreating would change in more than those
# values; the stand's App that could not be read (then nothing is written: it could not be put
# back); a recreate that did not take; a fixture repository, a key pair, a scripted GitHub or a user
# that could not be made. None of these depends on how GitHub is read, so a skip cannot hide the
# defect the leg exists to catch.
#
# ## What it does not cover
#
# github.com itself and its install page, where a person picks the account and the repositories
# (OC-7 checks the road on a clean machine); a review finding published on a LINE of a pull request;
# the Settings card and the New Project dialog (their own tests); what GitHub puts in `permissions`
# for an installation token reading another owner's public repository (the scripted GitHub leaves it
# out, and both answers the product can give there read as read-only).
#
# How to see it red: offline, against a stub API that answers through the product's own code over
# the real scripted GitHub and a stub docker, each world broken in one place —
# tests/unit/test_release_gate/test_the_github_app_leg_sees_what_did_not_arrive.py.
#
# Returns 0 ALWAYS, like every other leg: this runs under the smoke's `set -euo pipefail`.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=scripts/internal/stand-recreate-lib.sh
source "$SCRIPT_DIR/stand-recreate-lib.sh"

# Every project this leg creates is owned by the shell running it until its deletion is confirmed,
# and deleted on that shell's way out if it is still owned (smoke-projects.sh).
# shellcheck source=scripts/internal/smoke-projects.sh
source "$SCRIPT_DIR/smoke-projects.sh"

# The push of a workspace task and its pull request, run while the App and its installation are in place.
# shellcheck source=scripts/internal/github-push-lib.sh
source "$SCRIPT_DIR/github-push-lib.sh"

# The road of a pull request opened from a fork, run once the installation's project is analysed.
# shellcheck source=scripts/internal/github-fork-lib.sh
source "$SCRIPT_DIR/github-fork-lib.sh"

GITHUB_APP_LEG_FORGE_PORT="${GITHUB_APP_LEG_FORGE_PORT:-8095}"
GITHUB_APP_LEG_FAKE="${BASH_SOURCE[0]%/*}/fake-github/fake_github.py"
# The password of the user this leg mints for itself, for the minutes between its creation and its
# deactivation — the same honest shape as PUSH_LEG_PASSWORD.
GITHUB_APP_LEG_PASSWORD="smoke-github-app-pw"
_GA_HOST="host.docker.internal"
_GA_SERVING="gRPC server started"
_GA_VARS=(AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL AI_COUNCIL_GITHUB_API_BASE_URL)
_GA_KEYS=(forge.github.app_id forge.github.app_private_key_pem)
_GA_OWNER="smoke"
_GA_CLASS="SmokeGitHubApp"
_GA_EARLIER_CLASS="SmokeGitHubAppEarlier"
# The public repository a pasted link names: another owner, outside the installation.
_GA_LINK_OWNER="upstream"
_GA_LINK_CLASS="SmokeGitHubLinked"
_GA_LINK_EARLIER_CLASS="SmokeGitHubLinkedEarlier"
# forge-service's words for a repository the forge does not show (servicer._get_named_repo). The
# leg's offline gate reads the producer to keep the two spelled alike.
_GA_NOT_FOUND_WORDS="shows no repository"
_GA_SEP=$'\x1f'
# Read inside forge-service, the service that reads these keys: state-service's internal answer,
# the one place the stored key can be read back (the gateway never returns a secret). One JSON
# object, a key the stand does not have as null.
_GA_SNAPSHOT_PY='
import asyncio, json, os
from ai_council_proto.ai_council.state.v1 import GetSystemConfigRequest, StateServiceStub
from ai_council_shared.grpc_client import create_stub

async def main():
    address = os.environ["AI_COUNCIL_STATE_SERVICE_HOST"] + ":" + os.environ["AI_COUNCIL_STATE_SERVICE_PORT"]
    stub, channel = create_stub(StateServiceStub, address)
    try:
        held = {}
        for key in ("forge.github.app_id", "forge.github.app_private_key_pem"):
            answer = await stub.get_system_config(GetSystemConfigRequest(key=key))
            held[key] = answer.value if answer.found else None
        print(json.dumps(held))
    finally:
        channel.close()

asyncio.run(main())
'

_ga_git() {
  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null \
    GIT_AUTHOR_NAME=smoke GIT_AUTHOR_EMAIL=smoke@ai-council.local \
    GIT_COMMITTER_NAME=smoke GIT_COMMITTER_EMAIL=smoke@ai-council.local \
    git "$@"
}

# `_ga_commit <tree> <file> <class> <message>` — one class in one file, committed; prints the sha.
_ga_commit() {
  printf 'class %s:\n    """%s"""\n' "$3" "$4" >"$1/$2" || return 1
  _ga_git -C "$1" add -A || return 1
  _ga_git -C "$1" commit -q -m "$4" || return 1
  _ga_git -C "$1" rev-parse HEAD
}

# `_ga_field <expr> [arg]` — a Python expression over the JSON on stdin (bound as `d`, and `arg`);
# its value, or nothing when the document does not parse or the expression fails.
_ga_field() {
  python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
arg = sys.argv[2] if len(sys.argv) > 2 else ""
try:
    value = eval(sys.argv[1], {"d": d, "arg": arg})
except Exception:
    sys.exit(0)
print("" if value is None else value)
' "$@" 2>/dev/null || true
}

# `_ga_query <url> <name>` — one query parameter of a URL, or nothing.
_ga_query() {
  python3 -c '
import sys
from urllib.parse import parse_qs, urlparse
print(parse_qs(urlparse(sys.argv[1]).query).get(sys.argv[2], [""])[0])' "$1" "$2" 2>/dev/null || true
}

# `_ga_held <snapshot file>` — "complete SEP app id SEP key fingerprint" of a snapshot: "complete" is
# "yes" when it names both keys; the App ID as stored ("<none>" for none); the first 12 characters of
# the key's sha256 ("<none>"). The key itself is never printed.
_ga_held() {
  python3 -c '
import hashlib, json, sys
try:
    held = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    held = None
keys = ("forge.github.app_id", "forge.github.app_private_key_pem")
if not isinstance(held, dict) or any(k not in held for k in keys):
    print("no\x1f\x1f"); raise SystemExit
pem = held[keys[1]]
print("\x1f".join(["yes", held[keys[0]] or "<none>",
                   "<none>" if pem is None else hashlib.sha256(pem.encode()).hexdigest()[:12]]))
' "$1" 2>/dev/null || printf 'no%s%s\n' "$_GA_SEP" "$_GA_SEP"
}

# `_ga_named <held>` — a `_ga_held` answer in words: "App ID <id>, key <fingerprint>".
_ga_named() {
  local id="" key=""
  IFS="$_GA_SEP" read -r _ id key <<<"$1"
  printf 'App ID %s, key %s' "${id:-<unread>}" "${key:-<unread>}"
}

_ga_pass() {
  c green "  PASS  $1 — $2"
  PASS=$((PASS + 1))
}

_ga_fail() {
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

# `_ga_verdict_line` — "STATUS SEP head SEP error" off one analysis job on stdin.
_ga_verdict_line() {
  python3 -c '
import json, sys
try:
    job = json.load(sys.stdin)
except ValueError:
    job = {}
heads = job.get("repo_heads") or {}
head = next(iter(heads.values())) if len(heads) == 1 else ("-" if not heads else "several:" + ",".join(heads))
error = (job.get("error_message") or "").replace("\n", " ")
print("\x1f".join([str(job.get("status") or "?"), head, error[:300]]))
' 2>/dev/null || printf '?%s-%sunreadable job record\n' "$_GA_SEP" "$_GA_SEP"
}

# `_ga_repo_line` — "full_name SEP canonical_url SEP provider_repo_id SEP default_branch SEP writable"
# off a resolve answer on stdin; writable is true / false / null / missing.
_ga_repo_line() {
  python3 -c '
import json, sys
try:
    body = json.load(sys.stdin)
except ValueError:
    body = {}
repo = body.get("repo") if isinstance(body, dict) else None
repo = repo if isinstance(repo, dict) else {}
writable = json.dumps(repo["writable"]) if "writable" in repo else "missing"
print("\x1f".join([str(repo.get(key) or "") for key in
                   ("full_name", "canonical_url", "provider_repo_id", "default_branch")] + [writable]))
' 2>/dev/null || printf '%s\n' "${_GA_SEP}${_GA_SEP}${_GA_SEP}${_GA_SEP}unreadable"
}

# `_ga_by_link_unverified <why>` — every github-by-link marker said to be NOT verified, and why.
_ga_by_link_unverified() {
  local marker=""
  for marker in resolved read-only writable unknown-is-404 analysed; do
    warn "github-by-link[$marker] NOT verified" "$1"
  done
}

# `_ga_by_link` — the road of a pasted link on GitHub (ADR-172), under the leg's own user and its
# installation. Runs inside github_app_leg and reads its variables: fake_url, repo, link_repo,
# link_tip, link_earlier, link_project; owns link_project for _ga_drop.
_ga_by_link() {
  local link="" answer="" code="" body="" detail="" full_name="" canonical_url="" provider_repo_id=""
  local default_branch="" writable="" resolved="" status="" head="" error="" why="" has_class="" seen=""
  if [ -z "$link_tip" ]; then
    _ga_by_link_unverified "the public repository a link names could not be made"
    return 0
  fi
  # ---- a deep link to a public repository outside the installation -----------------------------
  link="$fake_url/$link_repo/blob/main/lib.py"
  answer=$(_ga_api GET "/api/v1/auth/forge/github/repos/resolve?url=$(_ga_urlencode "$link")")
  code="${answer##*$'\n'}" body="${answer%$'\n'*}"
  IFS="$_GA_SEP" read -r full_name canonical_url provider_repo_id default_branch writable \
    <<<"$(_ga_repo_line <<<"$body")"
  if [ "$code" != "200" ]; then
    detail=$(_ga_field 'd.get("detail")' <<<"$body")
    _ga_fail "github-by-link[resolved]" "the link $link answered HTTP $code: ${detail:-${body:0:200}}"
  elif [ "$full_name" != "$link_repo" ]; then
    _ga_fail "github-by-link[resolved]" "the link $link resolved to ${full_name:-<no name>}, not to $link_repo — the repository it names"
  elif [ "$canonical_url" != "$fake_url/$link_repo.git" ]; then
    _ga_fail "github-by-link[resolved]" "$link_repo resolved with the clone address ${canonical_url:-<none>}, not GitHub's own $fake_url/$link_repo.git"
  else
    resolved=1
    _ga_pass "github-by-link[resolved]" "a link to a file on main of a public repository outside the installation resolved to $link_repo, cloned from GitHub's own address"
  fi
  # Judged only on the answer for the right repository — another one's field says nothing here.
  if [ "$resolved" != "1" ]; then
    warn "github-by-link[read-only] NOT verified" "the link did not resolve to its repository"
  else
    case "$writable" in
      false|null) _ga_pass "github-by-link[read-only]" "the answer does not claim a push to a repository the App is not installed on (writable: $writable) — the dialog marks the project read-only" ;;
      true) _ga_fail "github-by-link[read-only]" "the answer says writable: true for a repository outside the installation — the dialog would promise pushes the App cannot make" ;;
      *) _ga_fail "github-by-link[read-only]" "the answer carries writable: $writable — a hop dropped the field the dialog reads" ;;
    esac
  fi
  # ---- a link to the installation's own repository: the right to push, as GitHub said it -------
  answer=$(_ga_api GET "/api/v1/auth/forge/github/repos/resolve?url=$(_ga_urlencode "$fake_url/$repo/tree/main")")
  IFS="$_GA_SEP" read -r _ _ _ _ writable <<<"$(_ga_repo_line <<<"${answer%$'\n'*}")"
  if [ "${answer##*$'\n'}" = "200" ] && [ "$writable" = "true" ]; then
    _ga_pass "github-by-link[writable]" "a link to the installation's repository $repo answers writable: true — the field is GitHub's word, not a constant"
  else
    _ga_fail "github-by-link[writable]" "a link to the installation's repository $repo answered HTTP ${answer##*$'\n'} with writable: ${writable:-<none>}, not true"
  fi
  # ---- a link to a repository GitHub does not show -------------------------------------------
  answer=$(_ga_api GET "/api/v1/auth/forge/github/repos/resolve?url=$(_ga_urlencode "$fake_url/$link_repo-missing")")
  code="${answer##*$'\n'}"
  detail=$(_ga_field 'd.get("detail")' <<<"${answer%$'\n'*}")
  case "$code:$detail" in
    "404:"*"$_GA_NOT_FOUND_WORDS"*"$link_repo-missing"*)
      _ga_pass "github-by-link[unknown-is-404]" "a link to a repository GitHub does not show is 404 with forge-service's sentence" ;;
    404:*)
      _ga_fail "github-by-link[unknown-is-404]" "a link to a repository GitHub does not show answered 404 without forge-service's sentence: ${detail:-<no detail>}" ;;
    *)
      _ga_fail "github-by-link[unknown-is-404]" "a link to a repository GitHub does not show answered HTTP $code (${detail:-no detail}) — it is the caller's to fix, 404 with a sentence" ;;
  esac
  # ---- a project made from the answer, as the dashboard makes it, analysed at the link's commit --
  if [ "$resolved" != "1" ]; then
    warn "github-by-link[analysed] NOT verified" "the link did not resolve to its repository, so there is no answer to make a project from"
    return 0
  fi
  answer=$(_ga_api POST /api/v1/projects "$(python3 -c '
import json, sys
name, url, repo_id, branch = sys.argv[1:5]
print(json.dumps({"name": name, "repository_url": url, "canonical_url": url, "provider": "github",
                  "provider_project_id": repo_id, "default_branch": branch}))
' "$full_name" "$canonical_url" "$provider_repo_id" "$default_branch")")
  case "${answer##*$'\n'}" in
    2??) link_project=("$(_ga_field 'd.get("id")' <<<"${answer%$'\n'*}")" "$full_name") ;;
  esac
  smoke_own_project "${link_project[0]}" "${link_project[1]}"
  if [ -z "${link_project[0]}" ]; then
    _ga_fail "github-by-link[analysed]" "a project could not be created from the answer (HTTP ${answer##*$'\n'}): ${answer:0:200}"
    return 0
  fi
  IFS="$_GA_SEP" read -r status head error <<<"$(_ga_analyse "${link_project[0]}")"
  seen=$(grep -c "git .*$link_repo" "$fake_log" || true)
  if [ "$status" != "COMPLETED" ]; then
    _ga_fail "github-by-link[analysed]" "the analysis of the project made from the link ended $status${error:+: $error}; scripted git: $(grep "git .*$link_repo" "$fake_log" | tail -n 1)"
  elif [ "$head" != "$link_tip" ]; then
    why="the analysis recorded ${head:0:12}, not the commit the link names (${link_tip:0:12} on main)"
    if [ "$head" = "$link_earlier" ]; then why="$why — it took the commit before it"; fi
    _ga_fail "github-by-link[analysed]" "$why"
  else
    has_class=$(_ga_has_class "${link_project[0]}" "$_GA_LINK_CLASS")
    if [ "$has_class" = "yes" ]; then
      _ga_pass "github-by-link[analysed]" "the project made from the link analysed main at ${link_tip:0:12} ($seen git request(s) for $link_repo), and its graph has $_GA_LINK_CLASS"
    else
      _ga_fail "github-by-link[analysed]" "the analysis recorded the link's commit, but its graph has no $_GA_LINK_CLASS (search: $has_class)"
    fi
  fi
  return 0
}

_ga_urlencode() {
  python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"
}

github_app_leg() {
  # Initialised, not merely declared: this runs under `set -u`, and the cleanup reads them all.
  local work="" root="" run_tag="" fake_pid="" fake_log="" fake_url="" slug="" app_id="" installation=""
  local repo="" tip="" earlier="" snap="" after="" before_held="" after_held="" written="" keep_work=""
  local leg_email="" leg_user_id="" leg_token="" LEG_AUTH="" out="" code="" body=""
  local authorize_url="" hop="" location="" callback="" forge_error="" state="" called_back=""
  local canonical_url="" provider_repo_id="" default_branch="" writable="" status="" head="" error=""
  local has_class="" why="" fs_cid="" orch_cid="" svc="" cid="" i="" opened_allow="" seen=""
  local configured="" installed="" analysed="" link_repo="" link_tip="" link_earlier=""
  local -a cids=() project=("" "") link_project=("" "")

  # --- the leg user's own calls -------------------------------------------------------------
  _ga_login() {
    leg_token=$(curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/auth/login" \
      -d "{\"email\":\"$leg_email\",\"password\":\"$GITHUB_APP_LEG_PASSWORD\"}" \
      | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null \
      || echo "")
    LEG_AUTH="Authorization: Bearer $leg_token"
    [ -n "$leg_token" ]
  }
  # Prints the body, then the HTTP code on the last line; logs in once more on a 401.
  _ga_api() {
    local method="$1" path="$2" payload="${3:-}" answer=""
    local -a args=(-s --max-time 120 -w "\n%{http_code}" -X "$method" -H "$LEG_AUTH")
    if [ -n "$payload" ]; then args+=(-H "Content-Type: application/json" -d "$payload"); fi
    answer=$(curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000')
    if [ "${answer##*$'\n'}" = "401" ] && _ga_login; then
      args=(-s --max-time 120 -w "\n%{http_code}" -X "$method" -H "$LEG_AUTH")
      if [ -n "$payload" ]; then args+=(-H "Content-Type: application/json" -d "$payload"); fi
      answer=$(curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000')
    fi
    printf '%s\n' "$answer"
  }
  # The operator's call — the App belongs to the deployment: body, then the HTTP code.
  _ga_admin() {
    local method="$1" path="$2" payload="${3:-}"
    local -a args=(-s --max-time 120 -w "\n%{http_code}" -X "$method")
    if [ -n "$payload" ]; then args+=(-H "Content-Type: application/json" -d "$payload"); fi
    smoke_curl "${args[@]}" "$BASE$path" 2>/dev/null || printf '\n000'
  }
  # `_ga_put_key <key> <file>` — PUT one system_config value read from a file; prints the HTTP code.
  _ga_put_key() {
    local payload="" answer=""
    payload=$(python3 -c 'import json, sys; print(json.dumps({"value": open(sys.argv[1]).read()}))' "$2") || { echo "000"; return 0; }
    answer=$(_ga_admin PUT "/api/v1/admin/system-config/$1" "$payload")
    printf '%s\n' "${answer##*$'\n'}"
  }
  # `_ga_snapshot <file>` — the App state-service holds now, read inside forge-service, into a file
  # only its owner can read. Returns 1 when it could not be read whole.
  _ga_snapshot() {
    local held="" now_cid=""
    now_cid=$(_sr_container "$SR_COMPOSE_PROJECT")
    [ -n "$now_cid" ] || return 1
    ( umask 077; docker exec "$now_cid" python -c "$_GA_SNAPSHOT_PY" >"$1" 2>/dev/null ) || return 1
    held=$(_ga_held "$1")
    [ "${held%%"$_GA_SEP"*}" = "yes" ]
  }
  # `_ga_put_back` — the stand's App, written back as the snapshot holds it: a key it held is PUT,
  # a key it did not have is DELETEd. Prints what refused, or nothing.
  _ga_put_back() {
    local key="" value_file="$work/put-back.value" answer="" refused=""
    for key in "${_GA_KEYS[@]}"; do
      if ( umask 077; python3 -c '
import json, sys
held = json.load(open(sys.argv[1]))[sys.argv[2]]
if held is None:
    raise SystemExit(3)
open(sys.argv[3], "w").write(held)' "$snap" "$key" "$value_file" 2>/dev/null ); then
        answer=$(_ga_put_key "$key" "$value_file")
      else
        answer=$(_ga_admin DELETE "/api/v1/admin/system-config/$key")
        answer="${answer##*$'\n'}"
      fi
      rm -f "$value_file"
      case "$answer" in 2??) : ;; *) refused="${refused}${refused:+, }$key (HTTP $answer)" ;; esac
    done
    printf '%s' "$refused"
  }
  # `_ga_analyse <project id>` — one analysis to its terminal state: "STATUS SEP head SEP error".
  _ga_analyse() {
    local answer="" job="" deadline=""
    answer=$(_ga_api POST /api/v1/analysis "{\"project_id\":\"$1\"}")
    job=$(_ga_field 'd.get("job_id")' <<<"${answer%$'\n'*}")
    if [ -z "$job" ]; then
      printf 'NOT STARTED%s-%sPOST /analysis answered HTTP %s: %s\n' "$_GA_SEP" "$_GA_SEP" \
        "${answer##*$'\n'}" "${answer:0:200}"
      return 0
    fi
    deadline=$(( $(date +%s) + ${SMOKE_ANALYSIS_TIMEOUT:-900} ))
    while [ "$(date +%s)" -lt "$deadline" ]; do
      answer=$(_ga_api GET "/api/v1/analysis/$job")
      answer=$(_ga_verdict_line <<<"${answer%$'\n'*}")
      case "${answer%%"$_GA_SEP"*}" in
        COMPLETED|FAILED|CANCELLED) printf '%s\n' "$answer"; return 0 ;;
      esac
      sleep "${SMOKE_POLL_INTERVAL:-5}"
    done
    printf 'TIMED OUT%s-%sno terminal state within %ss\n' "$_GA_SEP" "$_GA_SEP" "${SMOKE_ANALYSIS_TIMEOUT:-900}"
  }
  # `_ga_has_class <project id> <class>` — yes / no / unreadable.
  _ga_has_class() {
    local answer=""
    answer=$(_ga_api GET "/api/v1/projects/$1/search?q=$2&label=Class&limit=20")
    if [ "${answer##*$'\n'}" != "200" ]; then echo "unreadable (HTTP ${answer##*$'\n'})"; return 0; fi
    _ga_field '"yes" if any(r.get("name") == arg for r in (d.get("results") or []) if isinstance(r, dict)) else "no"' \
      "$2" <<<"${answer%$'\n'*}"
  }
  # `_ga_judge_restored` — the App state-service holds after the put-back, against the saved one.
  _ga_judge_restored() {
    local refused=""
    refused=$(_ga_put_back)
    after="$work/after.json"
    if [ -n "$refused" ]; then
      keep_work=1
      _ga_fail "github-app[restored]" "the stand's GitHub App was NOT written back — refused: $refused. Its App ID and key are kept in $snap (readable only by its owner): put them back under Settings → Git Forges → GitHub, then remove the file"
    elif ! _ga_snapshot "$after"; then
      keep_work=1
      _ga_fail "github-app[restored]" "the App state-service holds after the leg could not be read back, so nobody knows it is the stand's — the stand's App ID and key are kept in $snap: compare under Settings → Git Forges → GitHub, then remove the file"
    else
      after_held=$(_ga_held "$after")
      if [ "$after_held" = "$before_held" ]; then
        _ga_pass "github-app[restored]" "state-service holds the stand's GitHub App again: $(_ga_named "$before_held") (fingerprint)"
      else
        keep_work=1
        _ga_fail "github-app[restored]" "state-service holds $(_ga_named "$after_held") (fingerprint), the stand held $(_ga_named "$before_held") — the stand's pair is kept in $snap: put it back under Settings → Git Forges → GitHub, then remove the file"
      fi
    fi
  }
  _ga_drop() {
    local retire="" gone=""
    if [ -n "${project[0]}" ]; then
      gone=$(_ga_api DELETE "/api/v1/projects/${project[0]}" "{\"confirm_name\":\"${project[1]}\"}")
      smoke_project_deleted "${project[0]}" "${gone##*$'\n'}"
    fi
    if [ -n "${link_project[0]}" ]; then
      gone=$(_ga_api DELETE "/api/v1/projects/${link_project[0]}" "{\"confirm_name\":\"${link_project[1]}\"}")
      smoke_project_deleted "${link_project[0]}" "${gone##*$'\n'}"
    fi
    # Only what this run wrote: a cleanup that deletes what it did not write is the defect the push
    # leg was rebuilt out of.
    if [ -n "$called_back" ]; then
      _ga_api POST "/api/v1/auth/forge/github/disconnect?installation_id=$installation" >/dev/null
    fi
    # The App before forge-service: the recreate back must start a process that reads the stand's.
    if [ -n "$written" ]; then _ga_judge_restored; fi
    _sr_close
    case "$SR_CLOSED" in
      pass) _ga_pass "github-app[closed-again]" "$SR_WHY" ;;
      fail) _ga_fail "github-app[closed-again]" "$SR_WHY" ;;
    esac
    if [ -n "$fake_pid" ]; then
      kill "$fake_pid" 2>/dev/null || true
      wait "$fake_pid" 2>/dev/null || true
    fi
    if [ -n "$leg_user_id" ]; then
      retire=$(smoke_curl -s -o /dev/null -w '%{http_code}' -X PATCH \
        -H "Content-Type: application/json" -d '{"is_active":false}' \
        "$BASE/api/v1/admin/users/$leg_user_id" || echo "000")
      case "$retire" in
        2??) : ;;
        *) warn "the GitHub App leg's own user was NOT deactivated (HTTP $retire)" \
             "an ACTIVE admin account is left: $leg_email (id $leg_user_id); deactivate it by hand" ;;
      esac
    fi
    if [ -n "$work" ] && [ -z "$keep_work" ]; then rm -rf "$work"; fi
    return 0
  }

  # ---- 0. switched off ------------------------------------------------------------------------
  if [ "${SMOKE_GITHUB_APP_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  GitHub App leg (SMOKE_GITHUB_APP_LEG=0) — that a person connects GitHub with an App of their own and gets an analysed project is NOT verified on this run"
    return 0
  fi

  # ---- 1. the containers on the road, and forge-service as compose made it ---------------------
  if ! command -v docker >/dev/null 2>&1; then
    warn "github-app NOT checked: no docker on this host" \
      "forge-service must be recreated to reach the scripted GitHub, and the orchestrator clones from it"
    return 0
  fi
  for svc in forge-service orchestrator; do
    mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=$svc" 2>/dev/null || true)
    cid="${cids[0]:-}"
    if [ -z "$cid" ]; then
      warn "github-app NOT checked: no $svc container of this stack" \
        "forge-service speaks to the scripted GitHub, the orchestrator clones from it"
      return 0
    fi
    if ! docker exec "$cid" getent hosts "$_GA_HOST" >/dev/null 2>&1; then
      warn "github-app NOT checked: $svc cannot resolve $_GA_HOST" \
        "compose declares it (extra_hosts host-gateway); a container created without it leaves the scripted GitHub unreachable — the road was not driven"
      return 0
    fi
    case "$svc" in
      forge-service) fs_cid="$cid" ;;
      orchestrator) orch_cid="$cid" ;;
    esac
  done
  _sr_begin forge-service "$_GA_SERVING" "${GITHUB_APP_LEG_START_TIMEOUT:-120}" "${_GA_VARS[@]}"
  _sr_identity "$fs_cid"
  if [ "$SR_GO" != "1" ] || [ -z "$orch_cid" ]; then
    warn "github-app NOT checked: $SR_WHY" "$SR_DETAIL"
    return 0
  fi

  # ---- 2. the stand's App, saved before anything is written -------------------------------------
  run_tag=$(head -c 5 /dev/urandom | od -An -tx1 | tr -d ' \n')
  work=$(mktemp -d)
  snap="$work/stand-app.json"
  if ! _ga_snapshot "$snap"; then
    warn "github-app NOT checked: the stand's GitHub App could not be read inside forge-service" \
      "without it the leg could not put the stand's App back, so it writes nothing"
    _ga_drop; return 0
  fi
  before_held=$(_ga_held "$snap")
  echo "  the stand's GitHub App ($(_ga_named "$before_held")) is kept in $snap until the leg puts it back"

  # ---- 3. the repository, the App's key pair, and the scripted GitHub serving them -----------------
  root="$work/git"
  repo="$_GA_OWNER/widgets-$run_tag"
  slug="smoke-council-$run_tag"
  app_id="$(( 0x${run_tag:0:6} % 900000 + 100000 ))"
  installation="$(( 0x${run_tag:4:6} % 90000000 + 10000000 ))"
  if ! { mkdir -p "$root/$_GA_OWNER" "$work/tree" \
      && _ga_git init -q --initial-branch=main "$work/tree" \
      && _ga_git init -q --bare --initial-branch=main "$root/$repo.git"; }; then
    warn "github-app NOT checked: the fixture repository could not be made" "git init failed"
    _ga_drop; return 0
  fi
  earlier=$(_ga_commit "$work/tree" earlier.py "$_GA_EARLIER_CLASS" "a commit before the head" || echo "")
  rm -f "$work/tree/earlier.py"
  tip=$(_ga_commit "$work/tree" app.py "$_GA_CLASS" "the head of main" || echo "")
  if [ -z "$earlier" ] || [ -z "$tip" ] || ! _ga_git -C "$work/tree" push -q "$root/$repo.git" "$tip:refs/heads/main"; then
    warn "github-app NOT checked: the fixture repository could not be made" "a commit or a push failed"
    _ga_drop; return 0
  fi
  # The public repository a link names. Not made is not a skip of the leg: only its github-by-link
  # markers go unverified, and say so.
  link_repo="$_GA_LINK_OWNER/library-$run_tag"
  if mkdir -p "$work/public/$_GA_LINK_OWNER" "$work/link-tree" \
      && _ga_git init -q --initial-branch=main "$work/link-tree" \
      && _ga_git init -q --bare --initial-branch=main "$work/public/$link_repo.git"; then
    link_earlier=$(_ga_commit "$work/link-tree" earlier.py "$_GA_LINK_EARLIER_CLASS" "a commit before the link's" || echo "")
    rm -f "$work/link-tree/earlier.py"
    link_tip=$(_ga_commit "$work/link-tree" lib.py "$_GA_LINK_CLASS" "the commit the link names" || echo "")
    if [ -z "$link_earlier" ] || ! _ga_git -C "$work/link-tree" push -q "$work/public/$link_repo.git" "$link_tip:refs/heads/main"; then
      link_tip=""
    fi
  fi
  if ! ( umask 077; openssl genrsa -out "$work/app.pem" 2048 >/dev/null 2>&1 \
      && openssl rsa -in "$work/app.pem" -pubout -out "$work/app.pub.pem" >/dev/null 2>&1 ); then
    warn "github-app NOT checked: the App's key pair could not be made" "openssl genrsa failed"
    _ga_drop; return 0
  fi
  fake_log="$work/fake.log"
  PYTHONPATH="$SCRIPT_DIR/fake-forge${PYTHONPATH:+:$PYTHONPATH}" python3 "$GITHUB_APP_LEG_FAKE" \
    --port "$GITHUB_APP_LEG_FORGE_PORT" --repo "$repo" --token "github_pat_smoke_unused_$run_tag" \
    --app-id "$app_id" --app-public-key "$work/app.pub.pem" --app-slug "$slug" \
    --installation-id "$installation" --setup-url "$BASE/api/v1/auth/forge/github/callback" \
    --git-root "$root" --public-git-root "$work/public" >"$fake_log" 2>&1 &
  fake_pid=$!
  for i in $(seq 1 20); do
    case "$(cat "$fake_log")" in *"listening on"*) break ;; esac
    sleep 0.5
  done
  case "$(cat "$fake_log")" in
    *"listening on"*) : ;;
    *) warn "github-app NOT checked: the scripted GitHub never started" "$(tail -n 1 "$fake_log")"
       _ga_drop; return 0 ;;
  esac
  fake_url="http://$_GA_HOST:$GITHUB_APP_LEG_FORGE_PORT"

  # ---- 4. the leg's App written, then forge-service opened to it and pointed at it -----------------
  # Marked before the calls: a write that failed halfway is put back too.
  written=1
  printf '%s' "$app_id" >"$work/app.id"
  code=$(_ga_put_key forge.github.app_id "$work/app.id")
  out=$(_ga_put_key forge.github.app_private_key_pem "$work/app.pem")
  if [ "${code:0:1}" != "2" ] || [ "${out:0:1}" != "2" ]; then
    _ga_fail "github-app[configured]" "Settings' API did not save the App (App ID: HTTP $code, private key: HTTP $out)"
    warn "github-app[installed] NOT verified" "no App was saved"
    warn "github-app[analysed] NOT verified" "no App was saved"
    _ga_drop; return 0
  fi
  case ",${SR_PRIOR[0]}," in
    ",,") opened_allow="$_GA_HOST" ;;
    *) opened_allow="${SR_PRIOR[0]},$_GA_HOST" ;;
  esac
  _sr_open "$opened_allow" "$fake_url"
  if [ "$SR_GO" != "1" ]; then
    warn "github-app NOT checked: $SR_WHY" "${SR_DETAIL:-the scripted GitHub is unreachable to forge-service} — the road was not driven"
    _ga_drop; return 0
  fi

  # ---- 5. configured: the Test button, as the admin presses it -------------------------------------
  out=$(_ga_admin POST /api/v1/admin/forge-providers/github/test)
  code="${out##*$'\n'}" body="${out%$'\n'*}"
  if [ "$code" = "200" ] && [ "$(_ga_field '"yes" if d.get("ok") is True else "no"' <<<"$body")" = "yes" ]; then
    configured=1
    _ga_pass "github-app[configured]" "the App ID and private key saved through Settings reached forge-service: the scripted GitHub named App $app_id to a JWT signed with that key"
  else
    _ga_fail "github-app[configured]" "Test answered HTTP $code: $(_ga_field 'd.get("error_message") or d.get("detail")' <<<"$body"); scripted GitHub: $(grep -E ' /app ' "$fake_log" | tail -n 1)"
  fi

  # ---- 6. an identity of this leg's own --------------------------------------------------------------
  leg_email="github-app-leg-$run_tag@ai-council.local"
  out=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" "$BASE/api/v1/admin/users" \
    -d "{\"email\":\"$leg_email\",\"name\":\"GitHub App Leg\",\"password\":\"$GITHUB_APP_LEG_PASSWORD\",\"role\":\"admin\"}" \
    || echo "")
  case "${out##*$'\n'}" in
    2??) leg_user_id=$(_ga_field 'd.get("id")' <<<"${out%$'\n'*}") ;;
  esac
  if [ -z "$leg_user_id" ] || ! _ga_login; then
    warn "github-app NOT checked: could not create or log in the leg's own user (HTTP ${out##*$'\n'})" \
      "it will not install the App under the operator's account instead"
    _ga_drop; return 0
  fi

  # ---- 7. installed: Install, GitHub's page, the Setup URL, the callback, the repository listed -------
  if [ "$configured" != "1" ]; then
    warn "github-app[installed] NOT verified" "the App did not reach forge-service, so there is no App page to install from"
    warn "github-app[analysed] NOT verified" "the App did not reach forge-service"
    _ga_by_link_unverified "the App did not reach forge-service"
    _gp_unverified "the App did not reach forge-service"
    _gf_unverified "the App did not reach forge-service"
    _ga_drop; return 0
  fi
  out=$(_ga_api GET /api/v1/auth/forge/github/start)
  authorize_url=$(_ga_field 'd.get("authorize_url")' <<<"${out%$'\n'*}")
  # The browser's hop: GitHub's install page answers with the Setup URL, on the gate's own host.
  hop=$(curl -s --max-time 30 -o /dev/null -w '%{http_code} %{redirect_url}' \
    --connect-to "$_GA_HOST:$GITHUB_APP_LEG_FORGE_PORT:127.0.0.1:$GITHUB_APP_LEG_FORGE_PORT" \
    "$authorize_url" 2>/dev/null || echo "000 ")
  location="${hop#* }"
  state=$(_ga_query "$location" state)
  if [ "${hop%% *}" != "302" ] || [ -z "$state" ] || [ "$(_ga_query "$location" installation_id)" != "$installation" ]; then
    _ga_fail "github-app[installed]" "Install led to ${authorize_url:-<no link>} (HTTP ${out##*$'\n'}), which GitHub's install page answered HTTP ${hop%% *} -> ${location:-<nowhere>} — not the App's page $fake_url/apps/$slug with the state forge-service stored"
  else
    called_back=1
    callback=$(curl -s --max-time 120 -o /dev/null -w '%{http_code} %{redirect_url}' "$location" || echo "000 ")
    forge_error=$(_ga_query "${callback#* }" forge_error)
    out=$(_ga_api GET "/api/v1/auth/forge/github/repos?installation_id=$installation")
    code="${out##*$'\n'}" body="${out%$'\n'*}"
    canonical_url=$(_ga_field 'next((r.get("canonical_url") for r in d.get("repos") or [] if r.get("full_name") == arg), "")' "$repo" <<<"$body")
    provider_repo_id=$(_ga_field 'next((r.get("provider_repo_id") for r in d.get("repos") or [] if r.get("full_name") == arg), "")' "$repo" <<<"$body")
    default_branch=$(_ga_field 'next((r.get("default_branch") for r in d.get("repos") or [] if r.get("full_name") == arg), "")' "$repo" <<<"$body")
    writable=$(_ga_field 'next((str(r.get("writable")) for r in d.get("repos") or [] if r.get("full_name") == arg), "")' "$repo" <<<"$body")
    if [ "${callback%% *}" != "302" ] || [ -n "$forge_error" ]; then
      _ga_fail "github-app[installed]" "the Setup URL's callback answered HTTP ${callback%% *}, forge_error=${forge_error:-none}; scripted GitHub: $(grep -E 'access_tokens|UNSCRIPTED' "$fake_log" | tail -n 1)"
    elif [ "$code" != "200" ] || [ -z "$canonical_url" ]; then
      _ga_fail "github-app[installed]" "the installation's repositories (HTTP $code) do not name $repo: ${body:0:300}"
    elif [ "$writable" != "True" ]; then
      _ga_fail "github-app[installed]" "$repo is listed with writable=${writable:-<unset>}, not true — the App holds Contents write on it"
    else
      installed=1
      _ga_pass "github-app[installed]" "Install went to the App's page as GitHub named it, came back through the Setup URL with installation $installation, and the installation lists $repo with the right to push"
    fi
  fi

  # ---- 8. analysed: the project made from the installation's repository -----------------------------
  if [ "$installed" != "1" ]; then
    warn "github-app[analysed] NOT verified" "the App was not installed, so there is no repository to make a project of"
    _ga_by_link_unverified "the App was not installed: GitHub reads a linked repository through an installation"
    _gp_unverified "the App was not installed: a push token comes from an installation"
    _gf_unverified "the App was not installed: a pull request is listed under an installation"
    _ga_drop; return 0
  fi
  out=$(_ga_api POST /api/v1/projects "$(python3 -c '
import json, sys
name, url, repo_id, branch = sys.argv[1:5]
print(json.dumps({"name": name, "repository_url": url, "canonical_url": url, "provider": "github",
                  "provider_project_id": repo_id, "default_branch": branch}))
' "$repo" "$canonical_url" "$provider_repo_id" "$default_branch")")
  case "${out##*$'\n'}" in
    2??) project=("$(_ga_field 'd.get("id")' <<<"${out%$'\n'*}")" "$repo") ;;
  esac
  # Owned here, not inside the `$(…)` that created it: a subshell would own it and forget it.
  smoke_own_project "${project[0]}" "${project[1]}"
  if [ -z "${project[0]}" ]; then
    _ga_fail "github-app[analysed]" "a project could not be created from $repo (HTTP ${out##*$'\n'}): ${out:0:200}"
  else
    _ga_judge_analysed
  fi

  # ---- 9. a pasted link, while the installation is in place ---------------------------------------
  _ga_by_link
  # ---- 10. a workspace task pushes and opens a pull request, while the installation is in place ------
  _ga_push
  # ---- 11. pull requests opened from forks, on their own lines -----------------------------------
  _ga_fork
  _ga_drop
  return 0
}

# `_ga_judge_analysed` — github-app[analysed] on the project made from the installation's repository;
# sets `analysed=1` on a PASS. Runs inside github_app_leg and reads its variables.
_ga_judge_analysed() {
  local status="" head="" error="" why="" has_class="" seen=""
  IFS="$_GA_SEP" read -r status head error <<<"$(_ga_analyse "${project[0]}")"
  seen=$(grep -c "git .*$repo" "$fake_log" || true)
  if [ "$status" != "COMPLETED" ]; then
    _ga_fail "github-app[analysed]" "the analysis of $repo ended $status${error:+: $error}; scripted git: $(grep "git .*$repo" "$fake_log" | tail -n 1)"
  elif [ "$head" != "$tip" ]; then
    why="the analysis recorded ${head:0:12}, not the head of main (${tip:0:12})"
    if [ "$head" = "$earlier" ]; then why="$why — it took the commit before it"; fi
    _ga_fail "github-app[analysed]" "$why"
  else
    has_class=$(_ga_has_class "${project[0]}" "$_GA_CLASS")
    if [ "$has_class" = "yes" ]; then
      analysed=1
      _ga_pass "github-app[analysed]" "$repo analysed at ${tip:0:12} through a token the App minted ($seen git request(s)), and its graph has $_GA_CLASS"
    else
      _ga_fail "github-app[analysed]" "the analysis recorded the head of main, but its graph has no $_GA_CLASS (search: $has_class)"
    fi
  fi
}
