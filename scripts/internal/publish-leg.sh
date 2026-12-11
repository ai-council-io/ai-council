#!/usr/bin/env bash
# R4 — the publication promise: the route is MOUNTED, GATED, and refuses with a
# cause a person can act on.
#
# `review:publish` reached every live company and had NOTHING to spend it on for
# months: the grant existed in the catalog, was mirrored into the UI, and
# `review:publish` appeared nowhere under `services/api-gateway/src/`. The step-0
# changelog said so itself — "the acceptance '403 without grants' has nothing to
# gate yet, there are no routes". The route exists now, so the acceptance that was unbuildable is
# buildable, and this is it.
#
# WHAT THIS LEG DOES NOT COVER, and the sentence is here rather than in a report
# because a reader who sees "publish leg: 4 PASS" will otherwise read it as the
# publication path being verified:
#
#   * The SUCCESS path. Publishing needs a forge-backed repository with an open
#     merge request; the smoke fixture is a LOCAL project by construction. That is
#     a property of the FIXTURE, not of the mechanism — the distinction that keeps
#     this skip from being the biased kind, where the skip condition watches the
#     very thing under test (knowledge/note/86c979755e144bc3b660f7a0a36eea0b).
#     The success path of a NOTE — and with it the response mapping (measured
#     2026-09-11: every successful publish answered 500, `ForgeMrNote.created_at`
#     being a Timestamp the schema declared `str`, AFTER the note was posted) — is
#     walked by leg 17i on the scripted GitHub: `github-publish[posted|journal|
#     not-twice]` in github-push-lib.sh, into the pull request that leg opens.
#
#   * A comment ON A LINE that lands. It needs a stored review of the change, which
#     only a real model writes; leg 16y holds that on a local line.
#
# So: this leg asserts the ROUTE, not the publication. Saying which is the point.
#
# The refusals go GitHub's road (the forge of the open build, OC-D2). A caller with no
# GitHub App installation is refused by forge-service before GitHub is asked anything;
# a caller with one (the stand's admin may have one) makes GitHub read the comments of
# a repository that cannot exist, and GitHub's 404 is the refusal. Either way the
# journal is read before any post, so nothing is ever written.
#
# One thing about the publication it DOES hold (ADR-162): a comment ON A LINE is placed by
# the STORED review of one change, never by the request. The page sends which finding and
# the text; review-service reads the file and the line from the review it holds, and judges
# that before it asks the forge anything. So a line comment for a line with no stored
# review is refused BY THE REVIEW — `publish[line-comment-placed-by-the-review]` — while a
# server that placed from the request, or asked the forge first, would answer with the
# forge's words about the nonexistent merge request instead.
#
# Never publishes. The merge-request coordinates it sends are deliberately
# nonexistent, and `publish[nothing-published]` fails the gate if a 2xx ever comes
# back — a release gate that posts comments into somebody's repository would be a
# worse defect than any it could catch.
#
# Declared skip: no project id from section 9. Switch: SMOKE_PUBLISH_LEG=0.

publish_leg() {
  local admin_auth="$1" project_id="$2"
  local code="" body="" detail=""

  if [ "${SMOKE_PUBLISH_LEG:-1}" = "0" ]; then
    warn "publish leg switched off (SMOKE_PUBLISH_LEG=0)" \
      "the publication route is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16o. Publish: the route answers, is gated, and names its cause ---"

  if [ -z "$project_id" ]; then
    warn "publish leg has no project" \
      "the publication route is NOT verified — section 9 did not produce one"
    return 0
  fi

  local url="$BASE/api/v1/projects/$project_id/review-comments"
  # Coordinates that cannot address a real merge request on any forge.
  local payload
  payload='{"provider":"github","provider_repo_id":"999999999","provider_mr_id":"999999999",'
  payload="$payload"'"body":"smoke gate probe — this must never be published",'
  # The body names the finding it carries: without one the route refuses at the
  # schema (422) and never reaches the forge road this leg exists to exercise.
  payload="$payload"'"fingerprints":["5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c5a0c"]}'

  # 1. The gate is MOUNTED. Without this, every refusal below could be an
  #    unauthenticated 401 from the middleware and the route could be absent.
  code=$(curl -s -o /dev/null -w "%{http_code}" -X POST \
    -H "Content-Type: application/json" -d "$payload" "$url" || echo "000")
  assert_status "publish[gated] the route refuses a caller with no token" "401" "$code" ""

  # 2. The route EXISTS. A gateway answering the same thing to every path under
  #    the project would satisfy the assertions below without a route behind them.
  code=$(curl -s -o /dev/null -w "%{http_code}" -X POST \
    -H "$admin_auth" -H "Content-Type: application/json" -d "$payload" \
    "$BASE/api/v1/projects/$project_id/review-comments-not-a-route" || echo "000")
  assert_status "publish[route-exists] a neighbouring path is NOT the same route" "404" "$code" ""

  # 3. The subject. An entitled caller reaches the route and is refused BY THE
  #    FORGE ROAD, not by the gate — the fixture's project has no merge request to
  #    publish into.
  # `smoke_curl` supplies `$AUTH` itself and re-authenticates on a 401 — this run
  # outlives the access token's TTL, and a leg that carried one token would report
  # its OWN expiry as the product refusing. The status comes back appended, which
  # is this file's idiom for reading it: the wrapper returns curl's exit code, not
  # the HTTP one.
  body=$(smoke_curl -X POST -H "Content-Type: application/json" \
    -d "$payload" -w "\n%{http_code}" "$url" || echo "")
  code="${body##*$'\n'}"
  body="${body%$'\n'*}"

  local published=0
  if [ "$code" = "200" ] || [ "$code" = "201" ]; then
    published=1
    c red "  FAIL  publish[nothing-published] — the gate PUBLISHED a comment (HTTP $code)"
    c red "        body: ${body:0:200}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - publish[nothing-published]: the smoke posted a real comment"
  else
    c green "  PASS  publish[nothing-published] nothing was posted (HTTP $code)"
    PASS=$((PASS + 1))
  fi

  # 4. And the refusal NAMES something. Asserted ONLY when the call was refused:
  #    a 2xx has no cause to carry, so running this over a publish that succeeded
  #    would spend a SECOND red on one defect — and this file's discipline is that
  #    a red is attributable to its own marker. Caught by the mutation that makes
  #    the fake publish: it reddened two assertions for one broken thing. A bare "Internal Server Error" is the
  #    shape this project forbids: the reader of a UI page cannot open a container
  #    log, so a cause held at the moment of failure belongs in the response.
  detail=$(echo "$body" | python3 -c \
    "import sys,json
d = json.load(sys.stdin)
v = d.get('detail', '')
print(v if isinstance(v, str) else json.dumps(v))" 2>/dev/null || echo "")

  if [ "$published" = "1" ]; then
    # And no "the success path is not exercised" warning either: on this branch it
    # WAS exercised, catastrophically. Printing the skip beside the failure would
    # tell the reader the opposite of what happened.
    return 0
  fi

  case "$detail" in
    ""|"Internal Server Error"|"Internal server error")
      c red "  FAIL  publish[cause-named] — the refusal carries no cause: '${detail:-<empty>}'"
      c red "        body: ${body:0:200}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - publish[cause-named]: refusal body '${detail:-<empty>}'"
      ;;
    *)
      c green "  PASS  publish[cause-named] the refusal names its cause: ${detail:0:80}"
      PASS=$((PASS + 1))
      ;;
  esac

  # 5. The JOURNAL. What a merge request already holds is read from its own notes
  #    (design B7 rule 5), and a journal that could not be read must arrive as a
  #    refusal with its cause — NEVER as `published: []`, which reads as "holds
  #    nothing" and invites exactly the duplicate the journal exists to prevent.
  #    The coordinates are the same nonexistent ones, so a 2xx here IS that defect.
  body=$(smoke_curl -H "Content-Type: application/json" -w "\n%{http_code}" \
    "$url?provider=github&provider_repo_id=999999999&provider_mr_id=999999999" || echo "")
  code="${body##*$'\n'}"
  body="${body%$'\n'*}"
  detail=$(echo "$body" | python3 -c \
    "import sys,json
d = json.load(sys.stdin)
v = d.get('detail', '')
print(v if isinstance(v, str) else json.dumps(v))" 2>/dev/null || echo "")
  case "$code" in
    2*)
      c red "  FAIL  publish[journal-names-its-cause] — an unreadable journal read as a list (HTTP $code)"
      c red "        body: ${body:0:200}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - publish[journal-names-its-cause]: HTTP $code for a merge request that does not exist"
      ;;
    *)
      case "$detail" in
        ""|"Internal Server Error"|"Internal server error")
          c red "  FAIL  publish[journal-names-its-cause] — the refusal carries no cause: '${detail:-<empty>}'"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - publish[journal-names-its-cause]: refusal body '${detail:-<empty>}'"
          ;;
        *)
          c green "  PASS  publish[journal-names-its-cause] the journal refuses with its cause: ${detail:0:80}"
          PASS=$((PASS + 1))
          ;;
      esac
      ;;
  esac

  # 6. A LINE comment is placed by the stored review of its change (ADR-162). The line
  #    named here has no review, so the refusal must come from the review — before the
  #    forge is asked about the nonexistent merge request. A 2xx would be a comment on a
  #    line of somebody's merge request, and is the leg's own red.
  #
  #    The repository id is made up, and that is the point rather than a shortcut: the
  #    smoke's project is local with no repository row (measured 2026-09-24 — a local
  #    project answers `repositories: []`), and a line of a repository nobody has has no
  #    stored review either, so the answer this asserts is the same. A lookup that found
  #    no repository would have turned the assertion into a skip on every run.
  local repo_id="00000000-0000-4000-8000-00000000016f"
  payload=$(python3 -c '
import json, sys
print(json.dumps({
  "provider": "github", "provider_repo_id": "999999999", "provider_mr_id": "999999999",
  "line_comments": [{
      "fingerprint": "5a0c" * 16,
      "body": "smoke gate probe — this must never be published",
  }],
  "repo_id": sys.argv[1], "branch": "smoke/no-review-on-this-line",
}))' "$repo_id")
  body=$(smoke_curl -X POST -H "Content-Type: application/json" \
    -d "$payload" -w "\n%{http_code}" "$url" || echo "")
  code="${body##*$'\n'}"
  body="${body%$'\n'*}"
  detail=$(echo "$body" | python3 -c \
    "import sys,json
d = json.load(sys.stdin)
v = d.get('detail', '')
print(v if isinstance(v, str) else json.dumps(v))" 2>/dev/null || echo "")
  case "$code" in
    2*)
      c red "  FAIL  publish[line-comment-placed-by-the-review] — the gate PUBLISHED a line comment (HTTP $code)"
      c red "        body: ${body:0:200}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - publish[line-comment-placed-by-the-review]: the smoke posted a real line comment"
      ;;
    *)
      case "$detail" in
        *"stored review"*)
          c green "  PASS  publish[line-comment-placed-by-the-review] refused by the stored review: ${detail:0:100}"
          PASS=$((PASS + 1))
          ;;
        *)
          c red "  FAIL  publish[line-comment-placed-by-the-review] — refused by something other than the stored review: '${detail:-<empty>}' (HTTP $code)"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - publish[line-comment-placed-by-the-review]: HTTP $code '${detail:-<empty>}'"
          ;;
      esac
      ;;
  esac

  # A SKIP line, not a `warn`. The distinction is accounting, not taste: `warn`
  # increments a counter that other scenarios in the release-gate fixture assert
  # on, and this declaration is PERMANENT — the fixture's project is local by
  # construction, so a warning here would ride along with every unrelated
  # assertion about warning counts. Section 16n declares its own permanent skip
  # the same way, and one mechanism with one arithmetic is the point.
  c yellow "  SKIP  publication SUCCESS path (no forge-backed merge request in this fixture)"
  c yellow "        a note's success path is walked by leg 17i on the scripted GitHub:"
  c yellow "        github-publish[posted|journal|not-twice]; a line comment that lands"
  c yellow "        needs a stored review — leg 16y"

  return 0
}
