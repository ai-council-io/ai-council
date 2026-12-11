#!/usr/bin/env bash
# Section 16zh — a question asked in Russian finds an entry written in English (KC-2.26, ADR-199).
#
# The owner's words that started KC-2.26: "only the English model was left — that is terrible, so
# many languages in the world". A team that documents in Russian over a base accumulated in English
# asks across the boundary every day, and on `bge-small-en-v1.5` that question did not reach the
# entry: the knowledge collection now stands on `multilingual-e5-large`, moved by a generation built
# beside the serving one (ADR-199). This leg is the promise as a person would test it.
#
# THE INPUT ON WHICH THE BROKEN VERSION ANSWERS DIFFERENTLY. The smoke project holds two entries,
# so "find it among your own" would pass on any model. What separates them is the RELEVANCE BAR of
# `/knowledge-similar` (bar=relevance — the bar is resolved on the model that answered, ADR-199).
# Measured 2026-10-08 through the product's own text builders (`knowledge_point_text`,
# `as_query_for`, `as_document_for`):
#
#                         Russian question -> the entry   unrelated entry   English question   bar
#     bge-small-en-v1.5   0.482  (below the bar: no row)   0.400            0.906              0.62
#     multilingual-e5-l   0.838                            0.715 (cut)      0.927              0.73
#
# So on bge the Russian question returns nothing, on e5 it returns the entry first. Seen red on the
# live stand while the knowledge collection was still served by bge (2026-10-08, mid-move).
#
#     crosslingual[en-question-finds-the-entry]   CONTROL: the English question finds the entry —
#                                                 it is indexed and searchable at all. Without it a
#                                                 red below could be "not indexed yet".
#     crosslingual[ru-question-finds-the-en-entry]  the Russian question returns the English entry
#                                                 first. Asserted only when the control passed; the
#                                                 other case is declared, not counted twice.
#
# Seen red offline: tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py
# (TestTheQuestionCrossesTheLanguage): a stub answering on a monolingual index reddens exactly the
# Russian marker; a stub that never indexes reddens exactly the control.
#
# What this cannot see: other pairs of languages, or a base where the English entry competes with
# hundreds of near neighbours — it is one pair on a two-entry project. Those are the benchmark's
# (`knowledge/note/8075a89a09e54fa6bd73ca871958e761` §5–§7).
#
# Cleanup: both entries die with the project in section 17.
# Declared skip: no project id. Switch: SMOKE_CROSSLINGUAL_LEG=0.

_XL_TITLE="smoke crosslingual: nightly invoice reconciliation retries a failed bank export three times before paging the on-call accountant"
_XL_BODY="The reconciliation job exports the day's invoices to the bank at 02:00. When the bank rejects the export, the job waits ten minutes and tries again, three times in all; after the third failure it pages the accountant on call instead of retrying forever."
_XL_OTHER_TITLE="smoke crosslingual: the mobile app keeps avatar thumbnails in its cache for seven days"
_XL_OTHER_BODY="Avatar thumbnails are cached on the device for a week and refreshed when the profile changes."
_XL_QUESTION_EN="how many times does the nightly invoice reconciliation retry a failed bank export before paging the accountant"
_XL_QUESTION_RU="сколько раз ночная сверка счетов повторяет неудачную выгрузку в банк, прежде чем вызвать дежурного бухгалтера"

# POST one entry; prints its fqn, or nothing. Never fails.
_xl_write() {
  local admin_auth="$1" project_id="$2" title="$3" body="$4" payload="" answer=""
  payload=$(python3 -c 'import json, sys; print(json.dumps({"type": "decision", "title": sys.argv[1], "content": sys.argv[2], "format": "markdown"}))' \
    "$title" "$body" 2>/dev/null || echo "")
  [ -n "$payload" ] || return 0
  answer=$(curl -s -X POST -H "$admin_auth" -H "Content-Type: application/json" -d "$payload" \
    "$BASE/api/v1/projects/$project_id/knowledge" || echo "")
  echo "$answer" | python3 -c "import sys, json; print(json.load(sys.stdin).get('fqn', ''))" 2>/dev/null || true
  return 0
}

# GET /knowledge-similar for one question on the relevance bar; prints the JSON body. Never fails.
_xl_ask() {
  local project_id="$1" question="$2" q=""
  q=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$question" 2>/dev/null || echo "")
  smoke_curl -s "$BASE/api/v1/projects/$project_id/knowledge-similar?q=$q&limit=5&bar=relevance" || echo ""
  return 0
}

crosslingual_leg() {
  local admin_auth="$1" project_id="$2"
  local fqn="" other_fqn="" en_body="" ru_body="" found="False" attempt=0

  if [ "${SMOKE_CROSSLINGUAL_LEG:-1}" = "0" ]; then
    warn "cross-language leg switched off (SMOKE_CROSSLINGUAL_LEG=0)" \
      "a Russian question finding an English entry is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16zh. Knowledge: a question in Russian finds an entry written in English (KC-2.26) ---"

  if [ -z "$project_id" ]; then
    warn "cross-language leg has no project id" \
      "a Russian question finding an English entry is NOT verified — section 9 did not produce a project"
    return 0
  fi

  fqn=$(_xl_write "$admin_auth" "$project_id" "$_XL_TITLE" "$_XL_BODY")
  other_fqn=$(_xl_write "$admin_auth" "$project_id" "$_XL_OTHER_TITLE" "$_XL_OTHER_BODY")
  if [ -z "$fqn" ] || [ -z "$other_fqn" ]; then
    warn "the cross-language leg could not write its two entries (entry: '${fqn}', other: '${other_fqn}')" \
      "a Russian question finding an English entry is NOT verified on this run; leg 16k covers the write itself"
    return 0
  fi

  # The control, polled: the entry is indexed when it is written, but the index is another
  # service, and a first read racing the write is the "not indexed yet" this control exists for.
  for attempt in $(seq 1 "${SMOKE_CROSSLINGUAL_TRIES:-15}"); do
    en_body=$(_xl_ask "$project_id" "$_XL_QUESTION_EN")
    found=$(echo "$en_body" | python3 -c \
      "import sys, json; d = json.load(sys.stdin); print('$fqn' in [r.get('fqn') for r in d.get('results') or []])" \
      2>/dev/null || echo "False")
    [ "$found" = "True" ] && break
    sleep 2
  done
  assert_json "crosslingual[en-question-finds-the-entry] the English question finds the English entry (control)" \
    "'$fqn' in [r.get('fqn') for r in d.get('results') or []]" "True" "$en_body"
  if [ "$found" != "True" ]; then
    warn "the entry never became searchable in English (after $attempt tries)" \
      "the Russian question is NOT asserted: a miss there would say 'not indexed', not 'cannot cross'"
    return 0
  fi

  ru_body=$(_xl_ask "$project_id" "$_XL_QUESTION_RU")
  echo "  (the Russian question was answered by: $(echo "$ru_body" | python3 -c \
    "import sys, json; d = json.load(sys.stdin); print(d.get('model') or '?', 'at bar', d.get('floor'))" \
    2>/dev/null || echo '?'))"
  assert_json "crosslingual[ru-question-finds-the-en-entry] a question in Russian finds the entry written in English, first" \
    "[r.get('fqn') for r in d.get('results') or []][:1] == ['$fqn']" "True" "$ru_body"

  return 0
}
