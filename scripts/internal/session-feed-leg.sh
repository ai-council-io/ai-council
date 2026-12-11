#!/usr/bin/env bash
# 16e. MCP Live: a session's feed is read a page at a time, and names what it can.
#
# The promise: an operator opens a session in MCP Live and sees its trail — the end of it
# first, the rest reachable, each row named rather than hashed. Two things can break it
# silently and neither shows as an error:
#
#   * a page that is not bounded. The largest session on the stand holds 8 658 rows
#     (`tests/scale_profile.ROWS_IN_ONE_SESSION_FEED`), and until 2026-10-15 every poll of an
#     open panel fetched all of them. A feed that answers slowly looks like a busy stand.
#   * a walk that loses or repeats a row. Cursors are the only thing keeping the pages
#     disjoint, and a cursor carrying only a timestamp silently drops one of two rows that
#     share a microsecond — which is the ordinary case here, since a hook fires on the call
#     it describes.
#
# And the names: an address of a project that no longer exists must be reported as the
# PROJECT's absence, not the entry's. On the stand 12 rows of one feed read "no longer in the
# base" for a project that had been deleted (ADR-205, amendment 2026-10-15).
#
# The leg builds its own session through the PRODUCT's own ingest route, so nothing about the
# answer comes from this file. Rows it files stay in telemetry: they are the gate's own trail,
# and there is no delete road for a hook event that would not also be a road to erase a real
# one.
#
# Declared skip: no token (sections 2-3 must have run first). Switch: SMOKE_FEED_LEG=0.
#
# Seen red 2026-10-15 against the services as they ran BEFORE this work was deployed — the
# genuine previous version, which ignores `limit` and the cursors:
#   feed[page-is-bounded]      FAIL  15 rows came back for a page of 5
#   feed[walk-is-disjoint]     FAIL  the walk never terminated (no older_cursor)
#   feed[poll-brings-only-new] FAIL  a poll with nothing new returned the whole session
#   feed[bad-cursor-refused]   FAIL  a cursor nobody can read answered 200

session_feed_leg() {
  local project_id="$1"

  if [ "${SMOKE_FEED_LEG:-1}" = "0" ]; then
    # A SKIP, not a WARN: the degradation scenarios of the offline fixture assert an exact
    # warning count, and a switched-off leg must not move it. The sentence still says what
    # went unverified, so a run without this leg cannot read as coverage.
    c yellow "  SKIP  session-feed leg (SMOKE_FEED_LEG=0) — paging and naming of the MCP Live feed are NOT verified"
    return 0
  fi

  echo "  16e. MCP Live: one session's feed, a page at a time"

  if [ -z "${AUTH:-}" ]; then
    warn "no token for the session-feed leg" \
      "sections 2 and 3 must have run first; the MCP Live feed is UNVERIFIED"
    return 0
  fi

  local sid="smoke-feed-$(date +%s)-$$"
  local gone_project="00000000-0000-4000-8000-0000000016e0"
  local rows=0 code

  # --- build a feed through the product's own ingest ------------------------ #
  _feed_post "$sid" "session_start" '{}' || true
  rows=$((rows + 1))
  local i
  for i in $(seq 1 12); do
    _feed_post "$sid" "file_read" "{\"file_path\": \"smoke/feed/file-$i.py\"}" || true
    rows=$((rows + 1))
  done
  # An address of a project that is NOT there, and one of a project that is: the two must not
  # collapse into one answer, which is exactly what they did before the amendment.
  _feed_post "$sid" "knowledge_rendered" \
    "{\"named\": \"$gone_project::knowledge/note/smoke-feed-gone\"}" || true
  rows=$((rows + 1))
  if [ -n "$project_id" ]; then
    _feed_post "$sid" "knowledge_rendered" \
      "{\"named\": \"$project_id::knowledge/note/smoke-feed-live\"}" || true
    rows=$((rows + 1))
  fi

  # The ingest is asynchronous at the dispatcher, so the feed is POLLED rather than read once:
  # a read that happens to race the write would report a product defect that is not there.
  #
  # The catch-up counts ROWS, never `total_entries`: a server that does not page does not
  # send that field, so waiting on it would turn "the feed is not paged" — the defect this
  # leg exists for — into a skip, and the leg would be quietest exactly where it is needed
  # (the biased-skip shape, `knowledge/note/86c979755e144bc3b660f7a0a36eea0b`).
  #
  # And it is read with NO paging parameters, which every version of this route accepts: a
  # server that refuses `limit` is the defect, and asking it here would turn that refusal
  # into "the rows never landed" — a skip where a failure belongs.
  local landed body attempt
  for attempt in $(seq 1 20); do
    landed=$(_feed_json \
      "$(smoke_curl -s "$BASE/api/v1/telemetry/sessions/$sid/timeline" || echo "")" \
      "len(d.get('entries') or [])")
    [ "${landed:-0}" -ge "$rows" ] && break
    sleep 1
  done

  if [ "${landed:-0}" -lt "$rows" ]; then
    warn "the feed never caught up with what the leg filed (${landed:-0} of $rows)" \
      "paging is NOT verified on this run — the rows never landed, which is an ingest matter"
    return 0
  fi

  local page_code
  body=$(smoke_curl -s -w "\n%{http_code}" \
    "$BASE/api/v1/telemetry/sessions/$sid/timeline?limit=5" || echo "")
  page_code=$(printf '%s' "$body" | tail -n1)
  body=$(printf '%s' "$body" | head -n-1)
  if [ "$page_code" != "200" ]; then
    c red "  FAIL  feed[page-is-bounded] asking for a page of 5 answered HTTP '${page_code:-none}' — this feed cannot be read a page at a time"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - feed[page-is-bounded]: HTTP '${page_code:-none}' for ?limit=5"
    return 0
  fi
  local total
  total=$(_feed_json "$body" "d.get('total_entries', 0)")
  if [ "${total:-0}" = "$landed" ]; then
    c green "  PASS  feed[session-size-told] the page says the session holds $total rows"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  feed[session-size-told] total_entries='$total' against $landed rows on record — a bounded page reads as the whole trail"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - feed[session-size-told]: total='$total' rows=$landed"
  fi

  # --- the page is bounded, and says what it is a part of ------------------- #
  local shown older newer
  shown=$(_feed_json "$body" "len(d.get('entries') or [])")
  older=$(_feed_json "$body" "d.get('older_cursor','')")
  newer=$(_feed_json "$body" "d.get('newer_cursor','')")
  if [ "$shown" = "5" ]; then
    c green "  PASS  feed[page-is-bounded] a session of $total rows answered with 5"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  feed[page-is-bounded] a page of 5 came back with $shown rows of $total"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - feed[page-is-bounded]: asked for 5, got $shown"
  fi
  if [ -n "$older" ] && [ -z "$newer" ]; then
    c green "  PASS  feed[page-is-the-end] the first page ends the feed and offers the one before"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  feed[page-is-the-end] older='$older' newer='$newer' — a reader opening this session cannot walk back"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - feed[page-is-the-end]: older='$older' newer='$newer'"
  fi

  # --- the walk back loses nothing and repeats nothing ---------------------- #
  local walked seen pages=1 page_body
  walked=$(_feed_json "$body" "' '.join(e.get('cursor','') for e in (d.get('entries') or []))")
  while [ -n "$older" ] && [ "$pages" -lt 12 ]; do
    page_body=$(smoke_curl -s --get \
      --data-urlencode "limit=5" --data-urlencode "before=$older" \
      "$BASE/api/v1/telemetry/sessions/$sid/timeline" || echo "")
    walked="$walked $(_feed_json "$page_body" "' '.join(e.get('cursor','') for e in (d.get('entries') or []))")"
    older=$(_feed_json "$page_body" "d.get('older_cursor','')")
    pages=$((pages + 1))
  done
  seen=$(printf '%s' "$walked" | tr ' ' '\n' | grep -c . || true)
  local distinct
  distinct=$(printf '%s' "$walked" | tr ' ' '\n' | grep . | sort -u | wc -l)
  if [ "$seen" = "$total" ] && [ "$distinct" = "$total" ]; then
    c green "  PASS  feed[walk-is-disjoint] $pages pages returned all $total rows, each once"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  feed[walk-is-disjoint] $pages pages returned $seen rows ($distinct distinct) of $total"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - feed[walk-is-disjoint]: $seen rows, $distinct distinct, of $total"
  fi

  # --- the poll of an open page brings only what is new --------------------- #
  local newest fresh_body fresh_count
  newest=$(_feed_json "$body" "(d.get('entries') or [{}])[-1].get('cursor','')")
  fresh_body=$(smoke_curl -s --get \
    --data-urlencode "limit=5" --data-urlencode "after=$newest" \
    "$BASE/api/v1/telemetry/sessions/$sid/timeline" || echo "")
  fresh_count=$(_feed_json "$fresh_body" "len(d.get('entries') or [])")
  if [ "$fresh_count" = "0" ]; then
    c green "  PASS  feed[poll-brings-only-new] a poll with nothing new returned no rows"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  feed[poll-brings-only-new] a poll with nothing new returned $fresh_count rows — an open panel re-reads the session every ten seconds"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - feed[poll-brings-only-new]: $fresh_count rows where none were new"
  fi

  # --- a cursor nobody can read is refused, never answered as the end ------- #
  local refusal_code
  refusal_code=$(smoke_curl -s -o /dev/null -w "%{http_code}" --get \
    --data-urlencode "before=not-a-cursor" \
    "$BASE/api/v1/telemetry/sessions/$sid/timeline" || echo "")
  case "$refusal_code" in
    400)
      c green "  PASS  feed[bad-cursor-refused] an unreadable cursor is a caller fault (400)"
      PASS=$((PASS + 1)) ;;
    200)
      c red "  FAIL  feed[bad-cursor-refused] an unreadable cursor answered 200 — a reader paging backwards lands on the end of the feed with nothing to say why"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - feed[bad-cursor-refused]: answered 200" ;;
    *)
      c red "  FAIL  feed[bad-cursor-refused] answered '${refusal_code:-none}', which is neither the refusal nor a reachable product"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - feed[bad-cursor-refused]: HTTP '${refusal_code:-none}'" ;;
  esac

  # --- a deleted project is named as the PROJECT's absence ------------------ #
  # The whole session in one page, so both addresses are judged in one answer.
  local all_body withheld_for_gone withheld_for_live
  all_body=$(smoke_curl -s "$BASE/api/v1/telemetry/sessions/$sid/timeline?limit=500" || echo "")
  withheld_for_gone=$(_feed_json "$all_body" \
    "';'.join(w.get('reason','') for w in (d.get('withheld') or []) if w.get('project_id')=='$gone_project')")
  case "$withheld_for_gone" in
    *"no longer exists"*)
      c green "  PASS  feed[deleted-project-named] an address of a deleted project blames the project"
      PASS=$((PASS + 1)) ;;
    *)
      c red "  FAIL  feed[deleted-project-named] reason='$withheld_for_gone' — its rows read as entries that were deleted, which is a claim about the wrong thing"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - feed[deleted-project-named]: reason='$withheld_for_gone'" ;;
  esac
  if [ -n "$project_id" ]; then
    # The control: without it, withholding EVERY project would pass the assertion above.
    withheld_for_live=$(_feed_json "$all_body" \
      "';'.join(w.get('project_id','') for w in (d.get('withheld') or []) if w.get('project_id')=='$project_id')")
    if [ -z "$withheld_for_live" ]; then
      c green "  PASS  feed[live-project-not-withheld] (control) a project the caller may read is not withheld"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  feed[live-project-not-withheld] the smoke's own project was withheld from its own admin"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - feed[live-project-not-withheld]: withheld '$withheld_for_live'"
    fi
  fi

  return 0
}

# One hook event through the product's own ingest route — carrying its own clock, as every real
# hook does (AF-93). Without `occurred_at_ms` the gateway stamps the receipt time, and MCP Live
# counted these events as "arrived with no clock of their own": all 213 such events of the
# 30 days to 2026-10-21 were this leg's, while the panel told people to reinstall their hooks.
_feed_post() {
  local sid="$1" kind="$2" payload="$3" now_ms
  now_ms=$(python3 -c 'import time; print(int(time.time() * 1000))')
  smoke_curl -s -o /dev/null -X POST "$BASE/api/v1/telemetry/hook-events" \
    -H "Content-Type: application/json" \
    -d "{\"session_id\": \"$sid\", \"event_type\": \"$kind\", \"payload\": $payload, \"occurred_at_ms\": $now_ms}"
}

# Read one value out of a feed answer. Prints nothing when the body is not JSON — which the
# caller's own assertion then fails on, rather than this helper inventing a value.
_feed_json() {
  local body="$1" expr="$2"
  printf '%s' "$body" | python3 -c "import sys,json; d=json.load(sys.stdin); print($expr)" 2>/dev/null || echo ""
}
