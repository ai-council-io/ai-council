# shellcheck shell=bash
#
# Gate leg 17i, its fork half (OC-4.2): the fork road (ADR-181) on GitHub — a pull request opened
# from a FORK is listed, mirrored and reviewed on its own line `pull/<n>`, whose head lives only on
# `refs/pull/<n>/head` of the target repository. The road itself, its markers `fork-mr[…]` and what each
# asserts are fork-mr-road.sh's; this file is GitHub's half of it: the forks, the pull requests opened
# from them, and the variables the road reads.
#
# NOT an entry point. Sourced by github-app-leg.sh; `_ga_fork` runs inside `github_app_leg` while the
# leg's App and its installation are in place, after the project on the installation's repository was
# analysed, and reads its variables (repo, root, work, run_tag, earlier, tip, app_id, installation,
# project, leg_user_id, analysed) and helpers (_ga_api, _ga_git, _ga_commit, _ga_field).
#
# The picture is the fork road's: `earlier` is where the forks were cut,
# `tip` is `main`, which moved on without them. Each fork is a public repository of another owner,
# named like the base as GitHub names a fork, and carries one file over `earlier` on its `main`:
#
#   fork-one/<name>    fork.py    the pull request the road follows from the start
#   fork-two/<name>    fresh.py   opened only after the first pass, and asked about
#   fork-three/<name>  idle.py    opened with it, and asked about by nobody
#
# Three pull requests from the `main` of three forks: Council once took a pull request's code to be the
# target's branch named like its source branch, and two opened from a fork's `main` became one card.
# Each is opened as GitHub opens it for the fork's author — `POST /repos/{base}/pulls` with
# `head: "<owner>:main"` — under an installation token this leg mints with the App's key; the scripted
# GitHub is never restarted, as its memory holds the App's tokens and the push half's pull request.
#
# What it does not cover: a fork deleted after its pull request was opened (`head.repo: null`, held by
# the adapter's unit tests); a push to a fork after its pull request was opened; github.com itself.
#
# Switch: SMOKE_FORK_MR_LEG=0 — one switch for this promise on every forge a build walks it on.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through
# shellcheck disable=SC2154  # github_app_leg's locals, named above

# The road both forges drive (fork-mr-road.sh).
# shellcheck source=scripts/internal/fork-mr-road.sh
source "${BASH_SOURCE[0]%/*}/fork-mr-road.sh"

_GF_OWNERS=(fork-one fork-two fork-three)
# A line no pull request was opened on: the control that the road can see LINE_UNKNOWN at all.
_GF_GHOST="pull/999"
_GF_MARKERS=(listed-on-its-line mirrored-on-its-line review-knows-the-line unread-is-not-reviewed
  request-outlives-the-page opened-since-built-in-one-pass requested-review-starts-by-itself
  reviewed-on-the-fork-head)

# `_gf_switched_off` — 0, with its SKIP line, when the promise is switched off for this run.
_gf_switched_off() {
  [ "${SMOKE_FORK_MR_LEG:-1}" = "0" ] || return 1
  c yellow "  SKIP  fork-mr on GitHub (SMOKE_FORK_MR_LEG=0) — that a pull request opened from a fork is reviewed on its own line is NOT verified on GitHub on this run"
}

# `_gf_unverified <why>` — every fork-mr marker of the GitHub road said to be NOT verified, and why.
_gf_unverified() {
  local marker=""
  if _gf_switched_off; then return 0; fi
  for marker in "${_GF_MARKERS[@]}"; do
    warn "fork-mr[$marker] NOT verified on GitHub" "$1"
  done
}

# `_gf_jwt` — a JWT of the leg's App (RS256, signed with its key by openssl), as GitHub asks of an App.
_gf_jwt() {
  python3 -c '
import base64, json, subprocess, sys, time

def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

now = int(time.time())
signed = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()) + "." + \
    b64(json.dumps({"iat": now - 30, "exp": now + 300, "iss": sys.argv[1]}).encode())
signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", sys.argv[2]],
                           input=signed.encode(), capture_output=True, check=True).stdout
print(signed + "." + b64(signature))' "$app_id" "$work/app.pem" 2>/dev/null || true
}

# `_gf_token` — an installation token of the leg's installation, minted on the scripted GitHub; "" when
# none was given.
_gf_token() {
  local jwt="" answer=""
  jwt=$(_gf_jwt)
  [ -n "$jwt" ] || return 0
  answer=$(curl -s --max-time 30 -X POST -H "Authorization: Bearer $jwt" -H "Content-Type: application/json" \
    -d '{}' "http://127.0.0.1:$GITHUB_APP_LEG_FORGE_PORT/app/installations/$installation/access_tokens" \
    2>/dev/null || true)
  _ga_field 'd.get("token")' <<<"$answer"
}

# `_gf_open <fork owner>` — opens the pull request of that fork's `main` into `main` of the leg's
# repository, as GitHub opens it for the fork's author. Prints "ok<TAB>number" or "fail<TAB>why".
_gf_open() {
  local token="" payload="" answer="" code="" number=""
  token=$(_gf_token)
  if [ -z "$token" ]; then
    printf 'fail\tthe scripted GitHub minted no installation token for the App\n'
    return 0
  fi
  payload=$(python3 -c '
import json, sys
print(json.dumps({"title": "Smoke: a change from " + sys.argv[1], "head": sys.argv[1] + ":main",
                  "base": "main", "body": "Opened from a fork by gate leg 17i."}))' "$1")
  answer=$(curl -s --max-time 60 -w '\n%{http_code}' -X POST -H "Authorization: token $token" \
    -H "Content-Type: application/json" -d "$payload" \
    "http://127.0.0.1:$GITHUB_APP_LEG_FORGE_PORT/repos/$repo/pulls" 2>/dev/null || printf '\n000')
  code="${answer##*$'\n'}"
  number=$(_ga_field 'd.get("number")' <<<"${answer%$'\n'*}")
  if [ "$code" = "201" ] && [ -n "$number" ]; then
    printf 'ok\t%s\n' "$number"
  else
    printf 'fail\tPOST /repos/%s/pulls from %s:main answered HTTP %s: %s\n' "$repo" "$1" "$code" \
      "$(printf '%s' "${answer%$'\n'*}" | head -c 200 | tr '\n\t' '  ')"
  fi
}

# `_gf_fork <owner> <file> <class> <message>` — the public fork `<owner>/<name of the base>`, its `main`
# one commit over `earlier`; prints that commit, nothing when it could not be made.
_gf_fork() {
  local bare="$work/public/$1/${repo#*/}.git" sha=""
  mkdir -p "$work/public/$1" || return 0
  _ga_git init -q --bare --initial-branch=main "$bare" || return 0
  _ga_git -C "$work/tree" checkout -q --detach "$earlier" || return 0
  sha=$(_ga_commit "$work/tree" "$2" "$3" "$4" || echo "")
  [ -n "$sha" ] || return 0
  _ga_git -C "$work/tree" push -q "$bare" "$sha:refs/heads/main" || return 0
  printf '%s\n' "$sha"
}

# `_ga_fork` — the fork road on GitHub. Returns 0 always.
_ga_fork() {
  local sha_m1="$earlier" sha_m2="$tip" sha_f1="" sha_f3="" sha_f4="" opened="" project_id="${project[0]}"
  # What the road reads (fork-mr-road.sh): the GitHub numbers are the scripted GitHub's, read off
  # its answers — the push half has opened a pull request before these.
  local FM_FORGE="scripted GitHub" FM_SIGIL="#" FM_LISTING="/api/v1/auth/forge/github/repos/$repo/open-merge-requests"
  local _FM_IID="" _FM_LINE="" _FM_GHOST="$_GF_GHOST"
  local _FM_FRESH_IID="" _FM_FRESH_LINE="" _FM_IDLE_IID="" _FM_IDLE_LINE=""

  # The leg user's call, in the road's contract: the body, then the HTTP code on the last line.
  _fm_api() { _ga_api "$@"; }
  # Opens the fresh and the idle pull request while the road runs, without restarting the scripted
  # GitHub; on a refusal returns 1 with the reason in the road's `fm_open_why`.
  # shellcheck disable=SC2034  # fm_open_why is the road's local, read there
  _fm_open_since() {
    local fresh="" idle=""
    fresh=$(_gf_open "${_GF_OWNERS[1]}")
    if [ "${fresh%%$'\t'*}" != "ok" ]; then fm_open_why="${fresh#*$'\t'}"; return 1; fi
    idle=$(_gf_open "${_GF_OWNERS[2]}")
    if [ "${idle%%$'\t'*}" != "ok" ]; then fm_open_why="${idle#*$'\t'}"; return 1; fi
    _FM_FRESH_IID="${fresh#*$'\t'}" _FM_FRESH_LINE="pull/${fresh#*$'\t'}"
    _FM_IDLE_IID="${idle#*$'\t'}" _FM_IDLE_LINE="pull/${idle#*$'\t'}"
    return 0
  }

  if _gf_switched_off; then return 0; fi
  if [ "$analysed" != "1" ]; then
    _gf_unverified "the project on the installation's repository was not analysed, and a branch pass needs its clone"
    return 0
  fi
  sha_f1=$(_gf_fork "${_GF_OWNERS[0]}" fork.py SmokeForkChange "the fork's change, on no branch of the base")
  sha_f3=$(_gf_fork "${_GF_OWNERS[1]}" fresh.py SmokeForkFresh "a pull request opened since the last pass")
  sha_f4=$(_gf_fork "${_GF_OWNERS[2]}" idle.py SmokeForkIdle "a pull request nobody asked about")
  if [ -z "$sha_f1" ] || [ -z "$sha_f3" ] || [ -z "$sha_f4" ]; then
    _gf_unverified "the forks could not be made (a commit or a push failed)"
    return 0
  fi
  opened=$(_gf_open "${_GF_OWNERS[0]}")
  if [ "${opened%%$'\t'*}" != "ok" ]; then
    _gf_unverified "the pull request from ${_GF_OWNERS[0]} could not be opened on the scripted GitHub: ${opened#*$'\t'}"
    return 0
  fi
  _FM_IID="${opened#*$'\t'}" _FM_LINE="pull/${opened#*$'\t'}"

  fork_mr_listed
  fork_mr_road
  return 0
}
