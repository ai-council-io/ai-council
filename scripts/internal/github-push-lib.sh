# shellcheck shell=bash
#
# Gate leg 17i, its push half (OC-4.2): a workspace task on the leg's GitHub project pushes its branch
# and opens a pull request through the product — the gateway, rag-service, agent-gateway, the REAL
# `council_agent.handlers.push` inside the fake agent, forge-service — onto the scripted GitHub.
#
# NOT an entry point. Sourced by github-app-leg.sh; `_ga_push` runs inside `github_app_leg` while the
# leg's App and its installation are in place, and reads its variables (repo, root, fake_url,
# fake_log, project, work, run_tag, LEG_AUTH) and helpers (_ga_api, _ga_field, _ga_git, _ga_pass,
# _ga_fail).
#
#   github-push[landed]        POST /tasks/{id}/push answers 200 and the task's branch is on the
#                              scripted GitHub at the stand's head, while the agent carries a hostile
#                              `insteadOf = http://` (the 2026-08-21 mine, armed for a forge over HTTP);
#   github-push[narrowed]      git pushed with an installation token narrowed to the repository
#                              (ADR-024 §4), as the scripted GitHub logged it;
#   github-push[pull-request]  POST /tasks/{id}/create-mr answers 200 with the pull request GitHub
#                              opened from the task's branch into main, and the task names its address;
#   github-push[ssh-explained] a task whose remote is reachable only over SSH — the agent restarted with
#                              an `ssh://` origin and the stderr an unseeded known_hosts gives — gets 409
#                              on POST /push (fix the machine, not "press retry"), and the answer carries
#                              git's own error and the command that removes the rewrite (2026-08-21).
#
# And then review findings published into that pull request (ADR-156) — what the publish leg 16o
# cannot reach, having no merge request on any forge:
#
#   github-publish[posted]     POST /projects/{id}/review-comments answers 200 with the note it posted,
#                              recording the finding, and the scripted GitHub holds exactly that one
#                              comment on the pull request;
#   github-publish[journal]    GET /projects/{id}/review-comments — the pull request's own comments,
#                              read back by their marker — names the finding and that note;
#   github-publish[not-twice]  publishing it again is 409 naming that note, and the scripted GitHub
#                              still holds one comment (the journal is read before every post).
#
# A step is judged only on the one before it having held: otherwise it is "NOT verified". A leg that
# could not drive the road at all (no machine, an agent that never connected) says so per marker.
#
# What it does not cover: a real ssh server (the agent's GIT_SSH_COMMAND fails host-key verification
# without dialling anything); branch protection and rules (the scripted GitHub
# answers "not protected" to every branch); the App's `contents` and `issues` permissions (every token
# the scripted GitHub mints may write); a finding published ON A LINE (it needs a stored review, which
# only a real model writes — leg 16y holds it on a local line); github.com itself.
#
# How to see it red: tests/unit/test_release_gate/test_the_github_app_leg_sees_what_did_not_arrive.py.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through
# shellcheck disable=SC2154  # repo, root, work, fake_url, fake_log, run_tag: github_app_leg's locals

# Its machine is owned until revoked AND purged (smoke-machines.sh).
# shellcheck source=scripts/internal/smoke-machines.sh
source "${BASH_SOURCE[0]%/*}/smoke-machines.sh"

# The agent the leg starts. The offline gate hands in its own: the same agent behind HTTP instead of
# the ControlChannel, which needs a running agent-gateway.
GITHUB_PUSH_LEG_AGENT="${GITHUB_PUSH_LEG_AGENT:-${BASH_SOURCE[0]%/*}/fake-agent/fake_agent.py}"

# `_gp_unverified <why>` — every github-push marker said to be NOT verified, and why.
_gp_unverified() {
  local marker=""
  for marker in landed narrowed pull-request ssh-explained; do
    warn "github-push[$marker] NOT verified" "$1"
  done
  _gp_publish_unverified "$1"
}

# `_gp_publish_unverified <why>` — every github-publish marker said to be NOT verified, and why.
_gp_publish_unverified() {
  local marker=""
  for marker in posted journal not-twice; do
    warn "github-publish[$marker] NOT verified" "$1"
  done
}

# `_gp_stop` — the agent stopped and the task taken back; the machine stays. Reads _ga_push's variables.
_gp_stop() {
  if [ -n "$agent_pid" ]; then
    kill "$agent_pid" 2>/dev/null || true
    wait "$agent_pid" 2>/dev/null || true
  fi
  agent_pid=""
  if [ -n "$task_id" ]; then _ga_api DELETE "/api/v1/tasks/$task_id" >/dev/null; fi
  task_id=""
  return 0
}

# `_gp_drop` — the agent stopped, the task and the machine taken back. Reads _ga_push's variables.
_gp_drop() {
  _gp_stop
  if [ -n "$vm_id" ]; then smoke_retire_vm "$vm_id" "$LEG_AUTH"; fi
  return 0
}

# `_gp_agent <log> <option>...` — the leg's agent on its machine, started with the given stand options;
# returns 1 when it never connected. Sets agent_pid. Reads _ga_push's variables.
_gp_agent() {
  local log="$1"; shift
  uv run --frozen python "$GITHUB_PUSH_LEG_AGENT" --address "${SMOKE_AGENT_GATEWAY:-localhost:50100}" \
    --token "$vm_token" --vm-name smoke-github-push-vm "$@" >"$log" 2>&1 &
  agent_pid=$!
  for _ in $(seq 1 40); do
    case "$(cat "$log")" in *connected*) return 0 ;; esac
    sleep 0.5
  done
  case "$(cat "$log")" in *connected*) return 0 ;; esac
  return 1
}

# `_gp_active_task <branch>` — a task on the leg's GitHub project, waited for until it is active.
# Sets task_id and status. Reads _ga_push's variables.
_gp_active_task() {
  local answer=""
  answer=$(_ga_api POST /api/v1/tasks \
    "{\"project_id\":\"${project[0]}\",\"vm_id\":\"$vm_id\",\"branch\":\"$1\",\"base_branch\":\"main\",\"backend_config\":{}}")
  task_id=$(_ga_field 'd["task"]["id"]' <<<"${answer%$'\n'*}")
  status=""
  for _ in $(seq 1 40); do
    [ -n "$task_id" ] || break
    answer=$(_ga_api GET "/api/v1/tasks/$task_id")
    status=$(_ga_field 'd.get("status")' <<<"${answer%$'\n'*}")
    case "$status" in active|abandoned) break ;; esac
    sleep "${SMOKE_POLL_INTERVAL:-3}"
  done
  return 0
}

# `_gp_ssh` — the push of a task whose remote is reachable only over SSH: 409, git's error, the remedy.
# Needs only the machine and the project, not the push before it. Reads _ga_push's variables.
_gp_ssh() {
  local answer="" code="" detail=""
  _gp_stop
  if ! _gp_agent "$work/agent-ssh.log" --stands-dir "$work/stands-ssh" --origin-ssh; then
    warn "github-push[ssh-explained] NOT verified" \
      "the leg's ssh-origin agent never connected: $(tail -c 300 "$work/agent-ssh.log" | tr '\n' ' ')"
    return 0
  fi
  _gp_active_task "smoke-github-push-ssh-$run_tag"
  if [ "$status" != "active" ]; then
    warn "github-push[ssh-explained] NOT verified" \
      "the ssh-origin task never became active (task ${task_id:-<not created>}, status ${status:-<none>})"
    return 0
  fi
  answer=$(_ga_api POST "/api/v1/tasks/$task_id/push" \
    "{\"branch\":\"smoke-github-push-ssh-$run_tag\",\"force_push\":false,\"confirmed_reasons\":[]}")
  code="${answer##*$'\n'}"
  detail=$(_ga_field 'd.get("detail")' <<<"${answer%$'\n'*}")
  if [ "$code" != "409" ]; then
    _ga_fail "github-push[ssh-explained]" "POST /push to a remote reachable only over SSH answered HTTP $code, not 409: ${detail:0:200}"
    return 0
  fi
  case "$detail" in
    *[Hh]"ost key verification failed"*) : ;;
    *) _ga_fail "github-push[ssh-explained]" "the 409 does not carry the git error: ${detail:0:200}"
       return 0 ;;
  esac
  case "$detail" in
    *"--unset-all"*)
      _ga_pass "github-push[ssh-explained]" "a remote reachable only over SSH is 409 with git's own error and the command that removes the rewrite" ;;
    *) _ga_fail "github-push[ssh-explained]" "the 409 does not tell the operator how to fix the machine: ${detail:0:200}" ;;
  esac
  return 0
}

# `_gp_judge_landed` — the push, the branch on the scripted GitHub, the mine. Sets landed=1 on a PASS.
_gp_judge_landed() {
  local answer="" code="" stand_head="" upstream=""
  answer=$(_ga_api POST "/api/v1/tasks/$task_id/push" "{\"branch\":\"$branch\",\"force_push\":false,\"confirmed_reasons\":[]}")
  code="${answer##*$'\n'}"
  stand_head=$(_ga_git -C "$work/stands/task-$task_id" rev-parse HEAD 2>/dev/null || echo "")
  upstream=$(_ga_git -C "$root/$repo.git" rev-parse --verify --quiet "refs/heads/$branch" 2>/dev/null || echo "")
  if [ "$code" != "200" ]; then
    _ga_fail "github-push[landed]" "POST /push answered HTTP $code: $(_ga_field 'd.get("detail")' <<<"${answer%$'\n'*}")"
  elif [ -z "$stand_head" ] || [ "$upstream" != "$stand_head" ]; then
    _ga_fail "github-push[landed]" "POST /push answered 200, but $branch is not on the scripted GitHub at the stand's head (stand ${stand_head:0:12}, GitHub ${upstream:-<no such branch>})"
  else
    case "$(cat "$agent_log")" in
      *"ARMED the insteadOf mine"*)
        landed=1
        _ga_pass "github-push[landed]" "$branch landed on the scripted GitHub at ${stand_head:0:12} while the agent carried insteadOf = http://" ;;
      *) _ga_fail "github-push[landed]" "the push landed, but the agent never armed the insteadOf mine — the push proved nothing about it" ;;
    esac
  fi
}

# `_gp_judge_narrowed` — what the scripted GitHub logged the push was made with.
_gp_judge_narrowed() {
  local seen=""
  case "$(cat "$fake_log")" in
    *"push to $repo with a token narrowed to $repo"*)
      _ga_pass "github-push[narrowed]" "git pushed $branch with an installation token narrowed to $repo (ADR-024 §4)" ;;
    *)
      seen=$(grep "push to $repo with" "$fake_log" | tail -n 1 || true)
      _ga_fail "github-push[narrowed]" "the scripted GitHub logged ${seen:-no push of $repo}, not a token narrowed to $repo" ;;
  esac
}

# `_gp_judge_pull_request` — the pull request opened through the product, on GitHub, named by the task.
_gp_judge_pull_request() {
  local answer="" code="" body="" web_url="" number="" source="" target="" opened="" recorded=""
  answer=$(_ga_api POST "/api/v1/tasks/$task_id/create-mr" \
    "{\"target_branch\":\"main\",\"title\":\"Smoke: the work of $branch\",\"description\":\"Opened by gate leg 17i.\"}")
  code="${answer##*$'\n'}" body="${answer%$'\n'*}"
  web_url=$(_ga_field 'd.get("web_url")' <<<"$body")
  number=$(_ga_field 'd.get("number")' <<<"$body")
  source=$(_ga_field 'd.get("source_branch")' <<<"$body")
  target=$(_ga_field 'd.get("target_branch")' <<<"$body")
  opened=$(grep -c "POST /repos/$repo/pulls → .* 201" "$fake_log" || true)
  answer=$(_ga_api GET "/api/v1/tasks/$task_id")
  recorded=$(_ga_field 'd.get("mr_web_url") or "<none>"' <<<"${answer%$'\n'*}")
  if [ "$code" != "200" ]; then
    _ga_fail "github-push[pull-request]" "POST /create-mr answered HTTP $code: $(_ga_field 'd.get("detail")' <<<"$body")"
  elif [ "$web_url" != "$fake_url/$repo/pull/$number" ] || [ "$source" != "$branch" ] || [ "$target" != "main" ]; then
    _ga_fail "github-push[pull-request]" "POST /create-mr answered ${web_url:-<no address>} ($source -> $target), not a pull request of $repo from $branch into main"
  elif [ "${opened:-0}" = "0" ]; then
    _ga_fail "github-push[pull-request]" "POST /create-mr answered $web_url, but the scripted GitHub opened no pull request (no POST /repos/$repo/pulls answered 201)"
  elif [ "$recorded" != "$web_url" ]; then
    _ga_fail "github-push[pull-request]" "the pull request $web_url is open on GitHub, but the task names mr_web_url=$recorded"
  else
    pr_number="$number"
    _ga_pass "github-push[pull-request]" "pull request #$number from $branch into main is open on the scripted GitHub, and the task names $web_url"
  fi
}

# `_gp_comments` — how many comments the scripted GitHub created on the pull request.
_gp_comments() {
  grep -c "POST /repos/$repo/issues/$pr_number/comments → .* 201" "$fake_log" || true
}

# `_gp_publish` — one finding published into the pull request through the product, read back from the
# pull request's journal, and refused a second time. Reads _ga_push's variables.
_gp_publish() {
  local url="/api/v1/projects/${project[0]}/review-comments" fingerprint="" payload="" answer="" code=""
  local body="" note="" state="" recorded="" posts="" held="" journal="" posted=""
  fingerprint=$(printf 'github-publish-%s' "$run_tag" | sha256sum | cut -d' ' -f1)
  payload=$(python3 -c '
import json, sys
print(json.dumps({"provider": "github", "provider_repo_id": sys.argv[1], "provider_mr_id": sys.argv[2],
                  "body": "Smoke: one finding, published by gate leg 17i.", "fingerprints": [sys.argv[3]]}))
' "$provider_repo_id" "$pr_number" "$fingerprint")
  answer=$(_ga_api POST "$url" "$payload")
  code="${answer##*$'\n'}" body="${answer%$'\n'*}"
  note=$(_ga_field 'd.get("provider_note_id")' <<<"$body")
  state=$(_ga_field 'd.get("note_state")' <<<"$body")
  recorded=$(_ga_field '",".join(d.get("recorded") or [])' <<<"$body")
  posts=$(_gp_comments)
  if [ "$code" != "200" ]; then
    _ga_fail "github-publish[posted]" "POST /review-comments answered HTTP $code: $(_ga_field 'd.get("detail")' <<<"$body")"
  elif [ "$state" != "posted" ] || [ -z "$note" ] || [ "$recorded" != "$fingerprint" ]; then
    _ga_fail "github-publish[posted]" "POST /review-comments answered note ${note:-<none>}, note_state=${state:-<none>}, recording ${recorded:-nothing} — not one posted note recording the finding"
  elif [ "${posts:-0}" != "1" ]; then
    _ga_fail "github-publish[posted]" "POST /review-comments answered note $note, but the scripted GitHub holds ${posts:-0} comment(s) on pull request #$pr_number"
  else
    posted=1
    _ga_pass "github-publish[posted]" "the finding went onto pull request #$pr_number as note $note, the one comment the scripted GitHub holds there"
  fi
  if [ "$posted" != "1" ]; then
    warn "github-publish[journal] NOT verified" "the finding was not published, so there is nothing for the journal to hold"
    warn "github-publish[not-twice] NOT verified" "the finding was not published, so there is nothing to publish twice"
    return 0
  fi
  # The journal — judged by itself: the second publish below reads the pull request through its own road.
  answer=$(_ga_api GET "$url?provider=github&provider_repo_id=$(_ga_urlencode "$provider_repo_id")&provider_mr_id=$pr_number")
  code="${answer##*$'\n'}" body="${answer%$'\n'*}"
  held=$(_ga_field 'next((p.get("provider_note_id") for p in d.get("published") or [] if p.get("fingerprint") == arg), "")' \
    "$fingerprint" <<<"$body")
  if [ "$code" != "200" ]; then
    _ga_fail "github-publish[journal]" "GET /review-comments answered HTTP $code: $(_ga_field 'd.get("detail")' <<<"$body")"
  elif [ "$held" != "$note" ]; then
    _ga_fail "github-publish[journal]" "the journal of pull request #$pr_number names ${held:-no note} for the finding, not note $note"
  else
    _ga_pass "github-publish[journal]" "the journal of pull request #$pr_number, read from its own comments, holds the finding in note $note"
  fi
  answer=$(_ga_api POST "$url" "$payload")
  code="${answer##*$'\n'}" journal=$(_ga_field 'd.get("detail")' <<<"${answer%$'\n'*}")
  posts=$(_gp_comments)
  if [ "$code" != "409" ]; then
    _ga_fail "github-publish[not-twice]" "a second publish answered HTTP $code, not 409: ${journal:-${answer:0:200}}"
  elif [ "${posts:-0}" != "1" ]; then
    _ga_fail "github-publish[not-twice]" "a second publish answered 409, but the scripted GitHub holds ${posts:-0} comments on pull request #$pr_number"
  else
    case "$journal" in
      *"(note $note)"*)
        _ga_pass "github-publish[not-twice]" "a second publish is 409 naming note $note, and pull request #$pr_number still holds one comment" ;;
      *) _ga_fail "github-publish[not-twice]" "a second publish is 409, but its reason does not name note $note: ${journal:-<none>}" ;;
    esac
  fi
}

# `_ga_push` — the push road on GitHub. Returns 0 always.
_ga_push() {
  local vm_id="" vm_token="" agent_pid="" agent_log="" task_id="" branch="" status="" answer="" landed=""
  local pr_number=""
  if [ -z "${project[0]}" ]; then
    _gp_unverified "there is no project on the installation's repository to make a task on"
    return 0
  fi
  answer=$(_ga_api POST /api/v1/vms '{"name":"smoke-github-push-vm","scopes":["workspace"],"expires_days":1}')
  vm_id=$(_ga_field 'd["vm"]["id"]' <<<"${answer%$'\n'*}")
  vm_token=$(_ga_field 'd["token"]' <<<"${answer%$'\n'*}")
  smoke_own_vm "$vm_id" "smoke-github-push-vm"
  if [ -z "$vm_id" ] || [ -z "$vm_token" ]; then
    _gp_unverified "the leg's machine could not be enrolled (HTTP ${answer##*$'\n'})"
    _gp_drop; return 0
  fi
  # `origin` is the scripted GitHub as this host reaches it: the agent runs here, not in a container.
  agent_log="$work/agent.log"
  if ! _gp_agent "$agent_log" --stands-dir "$work/stands" --stand-from "$root/$repo.git" \
      --origin-url "http://127.0.0.1:$GITHUB_APP_LEG_FORGE_PORT/$repo.git" --arm-insteadof; then
    _gp_unverified "the leg's agent never connected: $(tail -c 300 "$agent_log" | tr '\n' ' ')"
    _gp_drop; return 0
  fi
  branch="smoke-github-push-$run_tag"
  _gp_active_task "$branch"
  if [ "$status" != "active" ]; then
    _ga_fail "github-push[landed]" "a task on ${project[1]} never became active (task ${task_id:-<not created>}, status ${status:-<none>})"
    warn "github-push[narrowed] NOT verified" "there was no task to push from"
    warn "github-push[pull-request] NOT verified" "there was no task to push from"
    _gp_publish_unverified "there was no task, so no pull request to publish into"
    _gp_ssh
    _gp_drop; return 0
  fi
  _gp_judge_landed
  if [ "$landed" != "1" ]; then
    warn "github-push[narrowed] NOT verified" "the push did not land, so there is no push to judge the token of"
    warn "github-push[pull-request] NOT verified" "the push did not land, so there is no branch to open a pull request from"
    _gp_publish_unverified "the push did not land, so there is no pull request to publish into"
  else
    _gp_judge_narrowed
    _gp_judge_pull_request
    if [ -n "$pr_number" ]; then
      _gp_publish
    else
      _gp_publish_unverified "no pull request was opened, so there is nothing to publish into"
    fi
  fi
  _gp_ssh
  _gp_drop
  return 0
}
