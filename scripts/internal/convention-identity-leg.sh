#!/usr/bin/env bash
# 16z — a convention whose name has no Latin letter keeps an identity of its own, and creating
# one never destroys another.
#
# Sourced by e2e-smoke.sh and never run alone: it reads BASE, the smoke's own project id,
# smoke_curl, c, warn and the PASS/FAIL/ERRORS counters the gate owns.
#
# ## Why this leg exists (ADR-141)
#
# A convention's identity is derived from its name. Until 2026-09-23 the derivation kept
# `[a-z0-9]` only, so every name with no Latin letter or digit got the SAME identity,
# `<project>::convention/` — and create wrote through an upsert, so each such rule silently
# replaced the one before it. Production had eight different rules created on that one identity
# since April; each creator saw 201 and a card, and the previous author's rule was simply gone.
# The trailing `/` then broke approve behind a customer proxy that decodes `%2F` and merges
# `//`, which is how the defect was finally reported.
#
# ## What is asserted
#
#   convention-identity[both-kept]          two rules with different all-Cyrillic names are both
#                                           listed afterwards, under two different identities. The
#                                           old derivation fails here: the second create lands on
#                                           the first one's node and the listing holds one.
#   convention-identity[addressable]        neither identity ends in `/` or has an empty tail — the
#                                           shape a proxy that merges `//` cannot carry.
#   convention-identity[duplicate-refused]  creating the first name AGAIN is refused with 409.
#   convention-identity[original-kept]      and the refusal wrote nothing: the first rule still
#                                           carries its own description. A 409 that had written
#                                           anyway would pass the status check and fail this one.
#
# ## What it does NOT assert
#
# The customer proxy itself: our nginx forwards `$request_uri` raw, so an identity ending in `/`
# is still addressable HERE, and approve would have passed on this stand even before the fix. The
# shape check above (`addressable`) is what stands in for the proxy; the gateway's own router is
# pinned against the decoded-and-merged path in
# tests/unit/api_gateway/test_a_convention_identity_survives_a_decoding_proxy.py.
#
# Created rules are soft-deleted on the way out, and they go with the smoke project in section 17
# either way. Runs AFTER 16j: a deleted rule stays in the admin listing and leaves the export
# bundle, and 16j compares the two.
#
# Switch: SMOKE_CONVENTION_IDENTITY_LEG=0.

# The two probe names. Top-level, so the release gate's fake reads them off this file rather than
# restating them (tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py).
CONVENTION_IDENTITY_NAME_A="Проверка гейта: правило альфа"
CONVENTION_IDENTITY_NAME_B="Проверка гейта: правило бета"

_ci_create() {
  # POST one convention; prints "<http code>\n<body>". The body is built by python so the names
  # and descriptions travel as JSON, never as shell-interpolated text.
  local project_id="$1" name="$2" description="$3" payload resp code
  payload=$(python3 -c '
import json, sys
print(json.dumps({
    "name": sys.argv[1], "description": sys.argv[2],
    "severity": "note", "category": "code", "scope": "project",
}, ensure_ascii=False))' "$name" "$description" 2>/dev/null || echo "")
  resp=$(smoke_curl -s -w $'\n%{http_code}' -X POST -H "Content-Type: application/json" \
    --data-binary "$payload" "$BASE/api/v1/projects/$project_id/conventions" 2>/dev/null || echo "")
  code="${resp##*$'\n'}"
  printf '%s\n%s' "${code:-000}" "${resp%$'\n'*}"
}

_ci_field() {
  # One top-level key of a JSON body, or "" when the body is not JSON.
  printf '%s' "$1" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get(sys.argv[1]) or "")' "$2" 2>/dev/null || echo ""
}

_ci_drop() {
  local project_id="$1" fqn="$2" code
  [ -z "$fqn" ] && return 0
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    "$BASE/api/v1/projects/$project_id/conventions/$fqn" 2>/dev/null || echo "000")
  case "$code" in
    2??) ;;
    *) warn "convention-identity: a probe rule was not deleted (HTTP $code)" \
         "it goes with the smoke project in section 17; rule $fqn" ;;
  esac
  return 0
}

convention_identity_leg() {
  local project_id="$1"
  local name_a="$CONVENTION_IDENTITY_NAME_A" name_b="$CONVENTION_IDENTITY_NAME_B"
  local desc_a="Первое правило ноги 16z: его текст не должен измениться." desc_b="Второе правило ноги 16z."
  local out code body fqn_a="" fqn_b="" listing probe_rows

  if [ "${SMOKE_CONVENTION_IDENTITY_LEG:-1}" = "0" ]; then
    warn "convention identity leg switched off (SMOKE_CONVENTION_IDENTITY_LEG=0)" \
      "that creating a convention never destroys another is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16z. Conventions: a name with no Latin letter keeps an identity of its own ---"

  if [ -z "$project_id" ]; then
    warn "convention identity leg has no project" \
      "NOT verified — section 11 created no smoke project"
    return 0
  fi

  # A create that fails outright breaks the promise before anything below can be asked, so it is
  # reported under the first marker and the leg stops.
  out=$(_ci_create "$project_id" "$name_a" "$desc_a"); code="${out%%$'\n'*}"; body="${out#*$'\n'}"
  if [ "$code" != "201" ]; then
    assert_status "convention-identity[both-kept] a rule with no Latin letter in its name is created" \
      "201" "$code" "$body"
    return 0
  fi
  fqn_a=$(_ci_field "$body" fqn)
  out=$(_ci_create "$project_id" "$name_b" "$desc_b"); code="${out%%$'\n'*}"; body="${out#*$'\n'}"
  if [ "$code" != "201" ]; then
    assert_status "convention-identity[both-kept] a second such rule is created beside the first" \
      "201" "$code" "$body"
    _ci_drop "$project_id" "$fqn_a"
    return 0
  fi
  fqn_b=$(_ci_field "$body" fqn)

  # Both checks below read the LISTING, an independent read: the two create answers each show a
  # 201 and an fqn even when the second one landed on the first one's node. The listing is first
  # narrowed to the probe rules, so each assertion reads — and prints — a short expression.
  listing=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/conventions" 2>/dev/null || echo "")
  probe_rows=$(printf '%s' "$listing" | python3 -c '
import json, sys
names = set(sys.argv[1:])
rows = json.load(sys.stdin).get("conventions", [])
print(json.dumps([{"name": r.get("name"), "fqn": r.get("fqn") or ""} for r in rows if r.get("name") in names]))' \
    "$name_a" "$name_b" 2>/dev/null || echo "unreadable listing")
  assert_json "convention-identity[both-kept] two all-Cyrillic names are two rules" \
    "'%d names under %d identities' % (len({r['name'] for r in d}), len({r['fqn'] for r in d}))" \
    "2 names under 2 identities" "$probe_rows"
  # An identity a proxy that decodes `%2F` and merges `//` can still carry: a tail after
  # `::convention/`, not ending in `/` and without `//`. Printed as the identities that fail it.
  assert_json "convention-identity[addressable] every identity carries a tail" \
    "[r['fqn'] for r in d if r['fqn'].endswith('/') or '//' in r['fqn'].partition('::convention/')[2] or not r['fqn'].partition('::convention/')[2]]" \
    "[]" "$probe_rows"

  out=$(_ci_create "$project_id" "$name_a" "Попытка переписать первое правило."); code="${out%%$'\n'*}"; body="${out#*$'\n'}"
  assert_status "convention-identity[duplicate-refused] the same name again is refused" "409" "$code" "$body"

  # And the refusal wrote nothing: a 409 that had written anyway passes the status check above and
  # fails this one.
  body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/conventions/$fqn_a" 2>/dev/null || echo "")
  assert_json "convention-identity[original-kept] the first rule still carries its own text" \
    "d.get('description')" "$desc_a" "$body"

  _ci_drop "$project_id" "$fqn_a"
  if [ "$fqn_b" != "$fqn_a" ]; then
    _ci_drop "$project_id" "$fqn_b"
  fi
  return 0
}
