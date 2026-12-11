#!/usr/bin/env bash
# Opening ONE commit from the workspace timeline — on a stand with TWO repos.
#
# The promise: an operator clicks a commit in the Commits scope and sees that
# commit's diff. Measured broken 2026-08-26 on git_test/git_test2, where every
# click answered
#
#     repo git_test2: commit 82bd7b9... does not exist in this repository
#
# because ``get_diff`` validated ``commit_sha`` INSIDE its per-repo loop and any
# repo not owning the sha failed the whole response. A commit belongs to exactly
# one repository, so on a container stand (ADR-046) that is the normal answer
# for every repo but one. The repeated failures then tripped the gateway's
# task_workspace circuit breaker, so healthy diff reads 500'd too.
#
# WHY THE STAND MUST BE MULTI-REPO: on a single-repo stand the broken handler
# and the fixed one answer identically, so the leg would be decorative. The
# fake agent is started with `--stand-repos api,web` for exactly this reason.
#
# The leg makes its commits with plain `git` against the same disk the agent
# builds its stand on, then asks the PRODUCT about them over REST. Nothing
# about the answer comes from this file.
#
# Declared skip: no two-repo stand on disk. Switch: SMOKE_TIMELINE_LEG=0.

commit_timeline_leg() {
  local task_id="$1" stands="$2"
  local stand="$stands/task-$task_id"

  if [ "${SMOKE_TIMELINE_LEG:-1}" = "0" ]; then
    warn "commit-timeline leg switched off (SMOKE_TIMELINE_LEG=0)" \
      "opening a commit from the timeline is NOT verified on this run"
    return 0
  fi

  # `16m`, not `16h`: this leg printed `16h` until 2026-09-09, the number the review
  # section prints in e2e-smoke.sh. Third collision in eight days, and the first
  # gate could not see this one — it matched only the framed `--- N. … ---` shape,
  # and this label carries no frame. Widened sweep:
  # tests/unit/test_release_gate/test_every_smoke_section_has_a_number_of_its_own.py
  echo "  16m. Commit timeline: opening one commit on a two-repo stand"
  # Reset per run: a flag left over from an earlier call would vouch for a run
  # in which nothing succeeded.
  TIMELINE_CONTROL_OK=0

  if [ ! -d "$stand/api/.git" ] || [ ! -d "$stand/web/.git" ]; then
    warn "no two-repo stand at $stand" \
      "opening a commit on a MULTI-REPO stand is NOT verified — on a single-repo stand the defect this leg exists for is not expressible"
    return 0
  fi

  # --- the commit lives in the SECOND repo -------------------------------- #
  # Repos are iterated sorted, so `api` is read first and does not own this
  # sha. That is the exact input the broken handler failed on.
  local sha_web
  sha_web=$(_timeline_commit "$stand/web" "timeline.txt" "web: add timeline.txt")
  if [ -z "$sha_web" ]; then
    warn "could not commit in the stand's second repo" \
      "commit-timeline leg skipped — see $stand/web"
    return 0
  fi
  _timeline_assert_opens "$task_id" "$sha_web" "web/timeline.txt" "second repo"

  # --- and in the FIRST repo ---------------------------------------------- #
  # The mirror order: `api` owns it and `web` does not, so a fix that only
  # tolerated a miss BEFORE the owning repo would still be wrong here.
  local sha_api
  sha_api=$(_timeline_commit "$stand/api" "timeline.txt" "api: add timeline.txt")
  if [ -n "$sha_api" ]; then
    _timeline_assert_opens "$task_id" "$sha_api" "api/timeline.txt" "first repo"
  fi

  # --- a sha NO repo owns is still refused -------------------------------- #
  # The positive control. Without it, deleting the existence check entirely
  # would pass both assertions above.
  local ghost raw code body
  ghost="0000000000000000000000000000000000000000"
  raw=$(smoke_curl -s -w "\n%{http_code}" \
    "$BASE/api/v1/tasks/$task_id/diff?commit_sha=$ghost" || echo "")
  code=$(echo "$raw" | tail -n1)
  body=$(echo "$raw" | head -n-1)
  # NOT `[ "$code" != 200 ]`: an unreachable gateway answers with an EMPTY
  # status, and reading that as "refused" turns a dead transport into a pass —
  # the leg would be greenest exactly when nothing was measured. The refusal has
  # to be a real 4xx/5xx.
  if [ "${TIMELINE_CONTROL_OK:-0}" != "1" ]; then
    # No request in this run got the 200 it was owed, so nothing here can be
    # read as the product refusing anything.
    c red "  FAIL  no control request succeeded — the refusal below is UNVERIFIED (the instrument is down, not the subject)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - commit-timeline control never returned 200; refusal assertions void"
    return 0
  fi
  case "$code" in
    [45][0-9][0-9])
      c green "  PASS  a commit no repository owns is refused (HTTP $code)"
      PASS=$((PASS + 1)) ;;
    200)
      c red "  FAIL  a commit no repository owns was served as a diff (HTTP 200)"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - /diff?commit_sha=<ghost> answered 200" ;;
    *)
      c red "  FAIL  no answer for a ghost commit_sha (HTTP '${code:-none}') — the read never reached the product"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - /diff?commit_sha=<ghost> produced no HTTP status" ;;
  esac
  # And the refusal has to SAY that, not name one arbitrary repo — a reader of
  # "repo git_test2: ... does not exist" concludes their stand is broken.
  case "$body" in
    *"does not exist in any repository"*)
      c green "  PASS  the refusal names the real cause"
      PASS=$((PASS + 1)) ;;
    *)
      c red "  FAIL  the refusal does not name the cause: $(echo "$body" | head -n 3 | tr '\n' ' ')"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - /diff?commit_sha=<ghost> refused without naming the cause" ;;
  esac

  return 0
}

# One real commit in ONE repo of the stand. Prints its sha, or nothing.
_timeline_commit() {
  local repo="$1" name="$2" subject="$3"
  printf 'added by the commit-timeline leg\n' > "$repo/$name" 2>/dev/null || return 0
  git -C "$repo" -c user.name=Smoke -c user.email=smoke@test \
    add -A >/dev/null 2>&1 || return 0
  git -C "$repo" -c user.name=Smoke -c user.email=smoke@test \
    commit -m "$subject" >/dev/null 2>&1 || return 0
  git -C "$repo" rev-parse HEAD 2>/dev/null || return 0
}

# Ask the PRODUCT for that commit's diff and assert it is that commit's.
_timeline_assert_opens() {
  local task_id="$1" sha="$2" want_path="$3" where="$4"
  local raw code body
  raw=$(smoke_curl -s -w "\n%{http_code}" \
    "$BASE/api/v1/tasks/$task_id/diff?commit_sha=$sha" || echo "")
  code=$(echo "$raw" | tail -n1)
  body=$(echo "$raw" | head -n-1)
  assert_status "a commit in the $where opens from the timeline" \
    "200" "$code" "$body"
  # A row whose correct answer is known BEFORE the run. The refusal check below
  # reads it: without it, a dead gateway answers every request with nothing, the
  # refusal reads as "correctly refused", and the leg is greenest exactly where
  # it measured nothing. (The instrument, not the subject — `47`, 2026-08-26.)
  [ "$code" = "200" ] && TIMELINE_CONTROL_OK=1
  # Not merely 200: the body must be THAT commit's, carrying the repo prefix.
  # A handler that skipped every repo would answer 200 with nothing in it.
  assert_json "the $where commit's own file is in the diff" \
    "str(sorted(f.get('path','') for f in (d.get('files') or [])))" \
    "['$want_path']" "$body"
  return 0
}
