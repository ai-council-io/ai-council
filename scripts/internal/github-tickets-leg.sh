#!/usr/bin/env bash
# shellcheck shell=bash
#
# Gate leg 17g — GitHub issues reach the project they are bound to (ADR-173, ADR-174).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters, `c`, `warn`, `smoke_curl`, `$BASE` and `$AUTH`.
#
# ## What it changes on the stand — first, because it is the one thing a reader must know
#
# For its own minutes it OPENS ticketing-service's outbound guard to host.docker.internal, the
# address of the scripted GitHub on the gate's host: it recreates that one container with
# AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL extended, the way an operator opens an on-prem tracker
# (setup-guide §7.3). On every exit it controls it recreates the container again with the value it
# found, and `github-tickets[closed-again]` asserts that it did. A gate killed in the middle leaves
# the address open until the next `docker compose up -d` of ticketing-service; the owner accepted
# that on 2026-09-29. It opens nothing when recreating would change anything besides that variable
# — a container that differs from its compose configuration, or an image rebuilt under its tag:
# the recreate would deploy somebody else's change.
#
# ## What this exists to catch
#
# GitHub issues became a ticket source on 2026-09-28 (ADR-173). The road crosses four services —
# the gateway carries a pasted link, ticketing-service reads GitHub with the user's token, the
# orchestrator's sweep writes what it read into the graph, graph-service reads it back to the
# ticket screen — and every hop was tested against a double written by the same author. It was
# verified by hand on keycloak/keycloak, whose issues move every hour and whose token the gate
# does not own. Nothing drove the road against a GitHub that answers the way GitHub does.
#
# The GitHub here is the scripted one (`fake-github/fake_github.py`), checked against the adapter
# that reads it by tests/unit/test_release_gate/test_the_fake_github_answers_what_the_adapter_reads.py.
#
# ## What it asserts
#
#   github-tickets[bound]              a link to issue #2, pasted in another case than GitHub
#                                      spells the repository, resolves to the repository as GitHub
#                                      spells it, and the counts the bind dialog shows are exact —
#                                      a month's horizon brings 2 issues, the whole history 3, the
#                                      pull request neither; the binding stores that pair;
#   github-tickets[synced]             a sweep of that binding writes issues #1 and #2 into the
#                                      project's tickets;
#   github-tickets[not-a-pr]           pull request #3, which GitHub lists among the issues, is not
#                                      one of them;
#   github-tickets[horizon]            neither is #4, changed 400 days ago — older than the month the
#                                      binding imports;
#   github-tickets[closer-in-journal]  issue #2's journal names pull request #3 as what closed it
#                                      (the timeline, ADR-173's reading version 1);
#   github-tickets[found-by-number]    with a page of ONE ticket, the issue that is not on it is
#                                      found by its number (`q=#N`) and the first page says more
#                                      exist (ADR-203: the page used to list the newest 200 and
#                                      search only those, so keycloak #53368 was unreachable);
#   github-tickets[closed-again]       after the leg, ticketing-service holds exactly the allowlist
#                                      and the configuration it held before.
#
# `not-a-pr` and `horizon` are judged only on a sweep that wrote #1 and #2: on a sweep that wrote
# nothing, "#3 is absent" is true of every version, broken or not.
#
# ## The sweep it starts
#
# Not the schedule's. That one walks every enabled binding of the installation and distils what
# changed, so the leg would wait behind somebody's import and hand its issues to a real
# `claude -p`. The leg switches its binding off the moment it exists — the schedule leaves a
# disabled binding alone — and starts TicketSourcePollSweepWorkflow itself, naming that binding
# and telling it not to distil (ADR-174, amendment of 2026-09-29). Between the bind and the switch
# a scheduled sweep that lists its bindings at that very moment could take the binding: a window of
# one request, not closed. An orchestrator older than that amendment would read the same start as a
# scheduled sweep of every binding, run beside the schedule's own; so the leg first asks the
# orchestrator's own code whether its sweep takes named bindings, and starts nothing otherwise.
#
# ## Whose identity
#
# Its own user, minted and retired here, never the operator: a ticket credential is per-user
# state, and writing the operator's would replace their real GitHub token. The credential is
# deleted before the user is retired, and the project — binding, records and graph with it
# (ADR-180) — before that.
#
# ## Skips, declared and never silent
#
# Switched off (a SKIP line); no docker; no ticketing-service, orchestrator or temporal container;
# a ticketing-service that cannot resolve host.docker.internal; an orchestrator whose sweep does
# not take named bindings, or that could not be asked; a ticketing-service that differs from its
# compose configuration or its image tag; a recreate that did not take; a user that could not be
# created or already holds a GitHub credential. None of these depends on how an issue is read, so
# a skip cannot hide the defect the leg exists to catch.
#
# ## What it does not cover
#
# Distillation: the sweep is told not to distil (distillation's own tests hold it; that a host
# worker is there to take it is leg 15d). GitHub Enterprise's `/api/v3` address (`graphql_url`'s
# unit tests). The bind dialog itself (`BindTicketSourceDialog` tests; this leg reads the routes
# the dialog reads). A renamed or transferred repository, rate limits, attachments.
#
# The road it shares with leg 17h — the preflight, opening and closing ticketing-service, its own
# user, the named sweep, the cleanup — lives in tracker-leg-lib.sh; the GitHub half is here.
#
# How to see it red: offline, against a stub API that reads the real scripted GitHub through the
# product's own adapter and a stub docker, each world broken in one place —
# tests/unit/test_release_gate/test_the_github_tickets_leg_sees_what_did_not_arrive.py.
#
# Returns 0 ALWAYS, like every other leg: this runs under the smoke's `set -euo pipefail`.

# shellcheck source=scripts/internal/tracker-leg-lib.sh
source "$SCRIPT_DIR/tracker-leg-lib.sh"

GITHUB_TICKETS_FAKE_PORT="${GITHUB_TICKETS_FAKE_PORT:-8093}"
# The password of the user this leg mints for itself. It exists for the minutes between that
# user's creation and its deactivation, on an account that owns nothing but this run's project —
# the same honest shape as PUSH_LEG_PASSWORD, and named once for the same reason.
GITHUB_TICKETS_PASSWORD="smoke-github-tickets-pw"
# How issue #2's journal names the pull request that closed it (ticketing_service.github.timeline,
# `_closed_by_pull_request`). The offline gate reads it through the real adapter, so a reworded
# line reddens its right world before it reddens a live run.
_GT_CLOSER_WORDS="Closed by pull request #3"

_gt_drop() {
  _tl_drop "github-tickets[closed-again]"
}

github_tickets_leg() {
  # Initialised, not merely declared: this runs under `set -u`.
  local repo="" link_repo="" token="" fake_url="" link="" out="" code="" body="" verdict=""
  local detail="" project_name="" project_id="" source_id="" month="" answer_base=""
  local answer_repo="" month_count="" all_count="" stored_repo="" stored_since="" updated=""
  local ids="" synced="" notes="" i=""

  # ---- 0. switched off --------------------------------------------------------------------
  # A declared SKIP, not a WARN: the switch is somebody's deliberate choice, and the whole-smoke
  # offline fixture that switches this leg off counts warnings exactly.
  if [ "${SMOKE_GITHUB_TICKETS_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  github-tickets leg (SMOKE_GITHUB_TICKETS_LEG=0) — that GitHub issues reach the project they are bound to is NOT verified on this run"
    return 0
  fi
  _tl_begin github-tickets "$GITHUB_TICKETS_PASSWORD" "${SMOKE_GITHUB_TICKETS_START_TIMEOUT:-90}"

  # ---- 1-3. the containers, the orchestrator's sweep, a ticketing-service safe to recreate --
  _tl_preflight
  if [ "$TL_GO" != "1" ]; then return 0; fi

  # ---- 4. the scripted GitHub ---------------------------------------------------------------
  repo="smoke/tickets-$TL_RUN_TAG"
  # The link a person pastes need not spell the repository as GitHub does; the binding must.
  link_repo="Smoke/Tickets-${TL_RUN_TAG^^}"
  token="github_pat_smoke_$TL_RUN_TAG"
  TL_FAKE_LOG=$(mktemp)
  python3 "$SCRIPT_DIR/fake-github/fake_github.py" --port "$GITHUB_TICKETS_FAKE_PORT" \
    --repo "$repo" --token "$token" >"$TL_FAKE_LOG" 2>&1 &
  TL_FAKE_PID=$!
  _tl_wait_fake GitHub
  if [ "$TL_GO" != "1" ]; then _gt_drop; return 0; fi
  fake_url="http://$_TL_HOST:$GITHUB_TICKETS_FAKE_PORT"

  # ---- 5. open ticketing-service to it, for the leg's minutes ------------------------------
  _tl_open
  if [ "$TL_GO" != "1" ]; then _gt_drop; return 0; fi

  # ---- 6. an identity of this leg's own ---------------------------------------------------
  _tl_identity "GitHub Tickets Leg"
  if [ "$TL_GO" != "1" ]; then _gt_drop; return 0; fi

  # ---- 7. its GitHub token, and the connection test ----------------------------------------
  _tl_no_credential_yet github
  if [ "$TL_GO" != "1" ]; then _gt_drop; return 0; fi
  out=$(_tl_api PUT /api/v1/auth/ticketing/github/credentials \
    "{\"base_url\":\"$fake_url\",\"api_key\":\"$token\"}")
  case "${out##*$'\n'}" in
    2??) TL_CREDENTIAL=github ;;
    *) _tl_fail "github-tickets[bound]" \
         "the GitHub token could not be saved (HTTP ${out##*$'\n'}): $(_tl_field 'd.get("detail")' <<<"${out%$'\n'*}")"
       _gt_drop; return 0 ;;
  esac
  # The first call to the recreated container may meet a gateway channel still reconnecting: a
  # 503 is asked again, a bounded number of times, and anything else is the answer.
  for i in $(seq 1 15); do
    out=$(_tl_api POST /api/v1/auth/ticketing/github/credentials/test)
    if [ "${out##*$'\n'}" != "503" ]; then break; fi
    sleep "${SMOKE_POLL_INTERVAL:-2}"
  done
  verdict=$(_tl_field 'd.get("status")' <<<"${out%$'\n'*}")
  if [ "${out##*$'\n'}" != "200" ] || [ "$verdict" != "OK" ]; then
    detail=$(_tl_field 'd.get("message") or d.get("detail")' <<<"${out%$'\n'*}")
    _tl_fail "github-tickets[bound]" \
      "the connection test of the saved token answered HTTP ${out##*$'\n'} ${verdict:-no status}: ${detail:-${out:0:200}} — ticketing-service must reach the scripted GitHub at $fake_url; its log: $(tail -c 300 "$TL_FAKE_LOG" | tr '\n' ' ')"
    _gt_drop; return 0
  fi

  # ---- 8. a project with no code, and the link resolved against it ------------------------
  project_name="smoke-github-tickets-$TL_RUN_TAG"
  _tl_project "$project_name"
  project_id="$TL_NEW_PROJECT"
  if [ -z "$project_id" ]; then
    warn "github-tickets NOT checked: the leg's project could not be created ($TL_FAILURE)" \
      "nothing past the credential was driven"
    _gt_drop; return 0
  fi
  link="$fake_url/$link_repo/issues/2"
  month=$(( $(date +%s) - 30 * 86400 ))
  out=$(_tl_api GET "/api/v1/projects/$project_id/ticket-sources/resolve?provider=github&url=$(_tl_urlencode "$link")&since=$month&since=0")
  code="${out##*$'\n'}"
  body="${out%$'\n'*}"
  IFS="$_TL_SEP" read -r answer_base answer_repo month_count all_count <<<"$(_tl_field '
"\x1f".join([str(d.get("base_url") or ""), str(d.get("project_identifier") or ""),
             next((str(c.get("tickets")) for c in d.get("counts") or [] if c.get("since") == int(arg)), "absent"),
             next((str(c.get("tickets")) for c in d.get("counts") or [] if c.get("since") is None), "absent")])
' "$month" <<<"$body")"
  if [ "$code" != "200" ]; then
    _tl_fail "github-tickets[bound]" "the link $link answered HTTP $code: $(_tl_field 'd.get("detail")' <<<"$body")"
    _gt_drop; return 0
  fi
  if [ "$answer_repo" != "$repo" ] || [ "$answer_base" != "$fake_url" ]; then
    _tl_fail "github-tickets[bound]" \
      "the link $link resolved to ${answer_repo:-<no repository>} at ${answer_base:-<no address>}, not to $repo at $fake_url — the repository as GitHub spells it, on the token's own GitHub"
    _gt_drop; return 0
  fi
  if [ "$month_count" != "2" ] || [ "$all_count" != "3" ]; then
    _tl_fail "github-tickets[bound]" \
      "the bind dialog would show $month_count issues for a month and $all_count for the whole history; GitHub holds 2 and 3 (the pull request is in neither, and 'None' is a count GitHub did not give)"
    _gt_drop; return 0
  fi

  # ---- 9. bind it with a month's horizon, and take it away from the schedule -------------
  out=$(_tl_api POST "/api/v1/projects/$project_id/ticket-sources" \
    "{\"provider\":\"github\",\"project_url\":\"$link\",\"import_since\":$month}")
  code="${out##*$'\n'}"
  body="${out%$'\n'*}"
  source_id=$(_tl_field 'd.get("id")' <<<"$body")
  stored_repo=$(_tl_field 'd.get("project_identifier")' <<<"$body")
  stored_since=$(_tl_field 'd.get("import_since")' <<<"$body")
  if [ -z "$source_id" ]; then
    _tl_fail "github-tickets[bound]" "binding the link answered HTTP $code: $(_tl_field 'd.get("detail")' <<<"$body")"
    _gt_drop; return 0
  fi
  out=$(_tl_api PATCH "/api/v1/projects/$project_id/ticket-sources/$source_id" '{"enabled":false}')
  updated=$(_tl_field 'd.get("updated")' <<<"${out%$'\n'*}")
  if [ "${out##*$'\n'}" != "200" ] || [ "$updated" != "True" ]; then
    warn "github-tickets NOT checked past the bind: the binding could not be switched off (HTTP ${out##*$'\n'})" \
      "a binding left on is swept and distilled by the schedule — the leg removes it instead"
    _gt_drop; return 0
  fi
  if [ "$stored_repo" != "$repo" ] || [ "$stored_since" != "$month" ]; then
    _tl_fail "github-tickets[bound]" \
      "the binding stored ${stored_repo:-<no repository>} from ${stored_since:-<the whole history>}, not $repo from $month — what the dialog showed is not what the sweep reads"
    _gt_drop; return 0
  fi
  _tl_pass "github-tickets[bound]" \
    "a link to issue #2 as $link_repo bound $repo, with 2 issues for a month and 3 for the whole history"

  # ---- 10. a sweep of that binding alone, without distillation ----------------------------
  _tl_sweep "$project_id" "$source_id" "${SMOKE_GITHUB_TICKETS_SWEEP_TIMEOUT:-300}" ""
  if [ "$TL_GO" != "1" ]; then
    _tl_fail "github-tickets[synced]" "$TL_FAILURE"
    _gt_drop; return 0
  fi

  # ---- 11. what reached the project -------------------------------------------------------
  out=$(_tl_api GET "/api/v1/projects/$project_id/tickets?limit=50")
  ids=$(_tl_field '" ".join(sorted(str(t.get("external_id")) for t in d.get("tickets") or []))' \
    <<<"${out%$'\n'*}")
  if [ "${out##*$'\n'}" != "200" ]; then
    _tl_fail "github-tickets[synced]" "the project's tickets could not be read (HTTP ${out##*$'\n'})"
  elif [[ " $ids " == *" 1 "* && " $ids " == *" 2 "* ]]; then
    synced=1
    _tl_pass "github-tickets[synced]" "the sweep wrote issues #1 and #2 into the project (tickets: $ids)"
  else
    _tl_fail "github-tickets[synced]" \
      "the project holds tickets [${ids:-none}] after a sweep that reported ${TL_WRITTEN:-no count of} tickets written — issues #1 and #2 did not arrive"
  fi
  if [ "$synced" != "1" ]; then
    warn "github-tickets[not-a-pr], [horizon], [closer-in-journal] and [found-by-number] NOT verified" \
      "issues #1 and #2 did not arrive, so what is absent says nothing"
    _gt_drop; return 0
  fi
  if [[ " $ids " == *" 3 "* ]]; then
    _tl_fail "github-tickets[not-a-pr]" "pull request #3 became a ticket of the project (tickets: $ids)"
  else
    _tl_pass "github-tickets[not-a-pr]" "pull request #3, listed by GitHub among the issues, is not a ticket"
  fi
  if [[ " $ids " == *" 4 "* ]]; then
    _tl_fail "github-tickets[horizon]" \
      "issue #4, changed 400 days ago, was imported by a binding that imports a month (tickets: $ids)"
  else
    _tl_pass "github-tickets[horizon]" "issue #4, changed 400 days ago, stayed outside the month's horizon"
  fi
  out=$(_tl_api GET "/api/v1/projects/$project_id/tickets/2")
  notes=$(_tl_field '"\n".join(str(j.get("notes") or "") for j in d.get("journals") or [] if isinstance(j, dict))' \
    <<<"${out%$'\n'*}")
  if [ "${out##*$'\n'}" != "200" ]; then
    _tl_fail "github-tickets[closer-in-journal]" "issue #2 could not be read back (HTTP ${out##*$'\n'})"
  elif [[ "$notes" == *"$_GT_CLOSER_WORDS"* ]]; then
    _tl_pass "github-tickets[closer-in-journal]" "issue #2's journal names pull request #3 as what closed it"
  else
    _tl_fail "github-tickets[closer-in-journal]" \
      "issue #2's journal does not say '$_GT_CLOSER_WORDS' — it reads: $(tr '\n' ' ' <<<"${notes:-<empty>}" | head -c 300)"
  fi

  # ---- 12. a ticket below the first page is found by its number (ADR-203) -----------------
  # A page of one: whichever of #1 and #2 it does not show is exactly the case the Tickets page
  # could not reach before — below the page, and searchable only among what the page held.
  local first="" more="" target="" found="" total=""
  out=$(_tl_api GET "/api/v1/projects/$project_id/tickets?limit=1")
  IFS="$_TL_SEP" read -r first more <<<"$(_tl_field \
    '"\x1f".join([" ".join(str(t.get("external_id")) for t in d.get("tickets") or []), str(d.get("has_more"))])' \
    <<<"${out%$'\n'*}")"
  target=1
  [ "$first" = "1" ] && target=2
  out=$(_tl_api GET "/api/v1/projects/$project_id/tickets?limit=1&q=$(_tl_urlencode "#$target")")
  IFS="$_TL_SEP" read -r found total <<<"$(_tl_field \
    '"\x1f".join([" ".join(str(t.get("external_id")) for t in d.get("tickets") or []), str(d.get("total"))])' \
    <<<"${out%$'\n'*}")"
  if [ "${out##*$'\n'}" != "200" ]; then
    _tl_fail "github-tickets[found-by-number]" "the search for #$target could not be read (HTTP ${out##*$'\n'})"
  elif [ "$found" = "$target" ] && [ "$total" = "1" ] && [ "$more" = "True" ]; then
    _tl_pass "github-tickets[found-by-number]" \
      "issue #$target, not on a page of one (it shows #${first:-nothing}), is found by its number"
  else
    _tl_fail "github-tickets[found-by-number]" \
      "a page of one showed #${first:-nothing} (more: ${more:-not said}); the search for #$target answered [${found:-none}] of ${total:-an unsaid total} — the page reaches only what it lists"
  fi

  _gt_drop
  return 0
}
