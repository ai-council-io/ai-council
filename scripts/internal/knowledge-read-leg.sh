#!/usr/bin/env bash
# Section 16k — writing a knowledge entry and reading it back is a promise a
# person STARTS and expects to FINISH, and on 2026-09-07 the product broke it on
# a customer install while every gate in this repository stayed green.
#
# WHAT BROKE, in the two calls this leg makes:
#
#     POST /api/v1/projects/{id}/knowledge         -> 503 in 17.4 ms
#     GET  /api/v1/projects/{id}/knowledge/{fqn}   -> 504 after 357 SECONDS
#
# 17 ms is too fast to have reached the peer: that is the gateway's circuit
# breaker refusing before the call. It had opened because `resolve_pattern_bindings`
# — the "live anchors" diagnostic rendered into EVERY `get_knowledge` — measured
# each anchor by scanning every entity in the project. `SHOW TRANSACTIONS` found
# eleven of those scans running at once, 6.6-87.1 s each, Neo4j at 89 % of its
# heap. The read path did O(entities) work for a DIAGNOSTIC, and the scans starved
# the background rebind that is the only thing which ends them.
#
# WHY THIS LEG ASSERTS A CONTRACT AND NOT A CLOCK. Both would be decorative here:
#
#   * A wall-clock assertion needs an input where the broken version answers
#     wrongly. On a 53-node fixture the scanning version answers fast enough, so
#     the check would be green against the defect it exists to catch.
#   * The verdict `unknown` — the state the fix introduces — CANNOT be produced
#     over HTTP at all. `_link_and_record` (knowledge.py) records a verdict for
#     every pattern at WRITE time, on all three write paths, so an entry created
#     through this route always arrives with its anchors already decided.
#     Building one took editing Neo4j by hand.
#
# So the leg asserts what the prod incident actually destroyed — the write is
# taken, the read answers, it answers about the entry that was asked for, and it
# reports every anchor — plus the one contract the fix establishes that a wrong
# fix would break: an entry whose anchors were just measured must not read back
# as "nobody has evaluated these".
#
# A STATUS CHECK ALONE IS PROVABLY NOT ENOUGH ON THIS ROUTE. graph-service answers
# a missing entry with `{"error": "Knowledge entry not found", "fqn": ...}` and the
# gateway forwards that body with HTTP **200**. `read-answers` would pass on a
# read that found nothing; `same-entry` is what makes the 200 mean something.
#
# WHAT IS DELIBERATELY NOT ASSERTED: which verdict each anchor gets. That is a
# property of the smoke's fixture (53 nodes, no git), not of the product, and
# pinning it would turn a fixture edit into a red gate. `anchors-decided` asks
# only that a verdict was REACHED — `linked`, `no_match`, `topic_word` and
# `invalid_pattern` all pass; `unknown` does not.
#
# HOW EACH ASSERTION IS MADE RED (all five seen red, gate arms in
# tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py):
#
#     write-accepted     the create answers 500          knowledge_create_code=500
#     read-answers       the read answers 503            knowledge_read_code=503
#     same-entry         the read answers 200 with
#                        another entry's title           knowledge_read_title=...
#     anchors-answered   the read reports one binding
#                        for two anchors                 knowledge_read_bindings=1
#     anchors-decided    the read reports a binding
#                        as verdict "unknown"            knowledge_read_unknown=True
#
# The last one is the mutation that reproduces the obvious WRONG fix: delete the
# fresh-count branch and report every anchor as unmeasured.
#
# THREE MORE PROMISES, added 2026-09-23 after agents reported both defects on production
# (ADR-132, ADR-133). The entry is written with a Cyrillic tag, then:
#
#     tag-finds-its-entry      the listing filtered by that tag
#                              misses it, as tags stored with
#                              ensure_ascii=True always did          knowledge_tag_filter_misses_cyrillic
#     absent-tag-is-named      the same listing drops
#                              `tags_unmatched`                      knowledge_tags_unmatched_dropped
#     lookup-names-its-window  the branch lookup drops
#                              `lookup.window_seconds`               session_branch_window_dropped
#
# What these cannot see: the "Branch unknown" REFUSAL itself needs a project with branches,
# and this fixture has none (see leg 16u) — the window is asserted where it originates.
#
# Cleanup: the entry dies with the project in section 17, the same arrangement
# export-leg relies on.
#
# Declared skip: no project id. Switch: SMOKE_KNOWLEDGE_READ_LEG=0.

knowledge_read_leg() {
  # Initialised, not merely declared — `local x` leaves x UNSET under `set -u`,
  # and this file runs with it on.
  local admin_auth="$1" project_id="$2"
  local title="" create_body="" create_code="" fqn=""
  local read_body="" read_code="" body_file=""
  # A tag in another alphabet, and one no entry carries (ADR-133). Cyrillic on purpose: the
  # defect was the alphabet, and a Latin tag passed through the broken code unharmed.
  local carried_tag="смок-тег" absent_tag="смок-тег-которого-нет"
  local tags_query="" listing="" lookup_body=""

  if [ "${SMOKE_KNOWLEDGE_READ_LEG:-1}" = "0" ]; then
    warn "knowledge read-back leg switched off (SMOKE_KNOWLEDGE_READ_LEG=0)" \
      "writing a knowledge entry and reading it back is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16k. Knowledge: an entry that was written can be read back ---"

  if [ -z "$project_id" ]; then
    warn "knowledge read-back leg has no project id" \
      "the write/read promise is NOT verified — section 9 did not produce a project"
    return 0
  fi

  body_file=$(mktemp) || body_file=""
  if [ -z "$body_file" ]; then
    warn "could not stage a response body" \
      "the write/read promise is NOT verified on this run"
    return 0
  fi

  # One POST, not two: a second create would leave a second entry behind. The
  # body goes to a file so the status and the payload come from the SAME call.
  #
  # Two anchors, because the count is an assertion below. The first is shaped
  # like the fixture's own tree so the write exercises the real counting path;
  # the second cannot match anything. Neither verdict is asserted — see the
  # header.
  title="smoke knowledge read-back $$-$(date +%s)"
  create_code=$(curl -s -o "$body_file" -w "%{http_code}" -X POST \
    -H "$admin_auth" -H "Content-Type: application/json" \
    -d "{\"type\":\"note\",\"title\":\"$title\",\"content\":\"written by the smoke so the read below has an entry to answer about\",\"format\":\"markdown\",\"tags\":[\"$carried_tag\"],\"affected_patterns\":[\"reporting/service\\\\.py\",\"smoke-anchor-nothing-matches-this\"]}" \
    "$BASE/api/v1/projects/$project_id/knowledge" || echo "000")
  create_body=$(cat "$body_file" 2>/dev/null || echo "")

  # The call that answered 503 in 17.4 ms on the customer install.
  assert_status "knowledge-read[write-accepted] the product takes a knowledge entry" \
    "201" "$create_code" "${create_body:0:200}"

  fqn=$(echo "$create_body" | python3 -c \
    "import sys,json; print(json.load(sys.stdin).get('fqn',''))" 2>/dev/null || echo "")
  if [ -z "$fqn" ]; then
    # DECLARED, not silent: everything below reads THIS entry, so without the fqn
    # there is nothing to ask for and four assertions did not run.
    warn "the create returned no fqn (HTTP $create_code)" \
      "READING an entry back is NOT verified on this run; the write half above still is"
    rm -f "$body_file"
    return 0
  fi

  # The call that answered 504 after 357 seconds on the customer install.
  read_code=$(curl -s -o "$body_file" -w "%{http_code}" -H "$admin_auth" \
    "$BASE/api/v1/projects/$project_id/knowledge/$fqn" || echo "000")
  read_body=$(cat "$body_file" 2>/dev/null || echo "")
  rm -f "$body_file"

  assert_status "knowledge-read[read-answers] the entry can be read back" \
    "200" "$read_code" "${read_body:0:200}"

  # The assertion that gives the 200 above its meaning. graph-service answers a
  # missing entry with an `error` envelope and the gateway forwards it as 200, so
  # a status check alone passes on a read that found nothing.
  assert_json "knowledge-read[same-entry] the read answers about the entry that was written" \
    "d.get('title','')" "$title" "$read_body"

  # Every anchor the author wrote comes back with a verdict. This also guards the
  # hop: `get_knowledge` carries no `response_model`, and a narrower schema
  # declared here later would drop `pattern_bindings` silently — this route's
  # neighbours have eaten four fields that way.
  assert_json "knowledge-read[anchors-answered] every anchor written is reported" \
    "len(d.get('pattern_bindings') or [])" "2" "$read_body"

  # The write measured these anchors, so the read must not claim nobody has. This
  # is the line that reddens on the obvious wrong version of the 2026-09-07 fix:
  # drop the scan from the read path and report every anchor as unevaluated.
  #
  # Its blind spot, said here rather than in a report: over an EMPTY list this
  # counts zero and passes. A read that dropped `pattern_bindings` altogether
  # would satisfy it — which is why `anchors-answered` above is its floor and the
  # two are separate assertions rather than one.
  assert_json "knowledge-read[anchors-decided] a just-written entry has no unevaluated anchor" \
    "sum(1 for b in (d.get('pattern_bindings') or []) if isinstance(b,dict) and b.get('verdict')=='unknown')" \
    "0" "$read_body"

  # ADR-133. Production, 2026-09-22: `list_knowledge(tags="<a Cyrillic word>,…")` came back
  # empty with nothing said. Tags were stored as JSON with `ensure_ascii=True`, so a Cyrillic
  # tag lived as `\u0440…` escapes and a filter comparing the word could never match it — on
  # any install. ONE listing asks for the carried tag and an absent one together: the any-of
  # filter must find the entry, and the same answer must still NAME the absent tag. Asking on
  # a page the other tag filled is deliberate — a signpost armed only for the empty page is silent exactly where
  # the reader is most certain (AF-342).
  tags_query=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' \
    "$carried_tag,$absent_tag" 2>/dev/null || echo "")
  listing=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/knowledge?tags=$tags_query&limit=50" \
    || echo "")
  assert_json "knowledge-read[tag-finds-its-entry] a tag in another alphabet finds the entry that carries it" \
    "'$title' in [e.get('title') for e in (d.get('entries') or []) if isinstance(e, dict)]" \
    "True" "$listing"
  assert_json "knowledge-read[absent-tag-is-named] a tag no entry carries is named beside what the other tag found" \
    "'$absent_tag' in [t.get('tag') for t in ((d.get('tags_unmatched') or {}).get('tags') or []) if isinstance(t, dict)]" \
    "True" "$listing"

  # ADR-132. A write refused as "Branch unknown" must say when the reading that blocks it ages
  # out, and only the gateway knows that number (`branch_memo.BRANCH_MEMO_TTL_SECONDS`) — so it
  # has to cross this hop, which has eaten four fields before. The session id names nobody: an
  # unknown session's lookup carries the window all the same, and needs no branch in the graph
  # (this fixture has none, which is why the refusal itself cannot be produced here).
  lookup_body=$(smoke_curl -s \
    "$BASE/api/v1/projects/$project_id/session-branch?session_id=smoke-no-such-session-$$" || echo "")
  assert_json "knowledge-read[lookup-names-its-window] the branch lookup says how long a reading lives" \
    "(lambda w: isinstance(w, int) and not isinstance(w, bool) and w > 0)((d.get('lookup') or {}).get('window_seconds'))" \
    "True" "$lookup_body"

  return 0
}
