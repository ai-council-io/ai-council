#!/usr/bin/env bash
# R5 — the rights promise: a caller without rights sees nothing, and the SAME
# request from an entitled caller succeeds.
#
# `rights` appeared 0 times in `e2e-smoke.sh` while the product's whole
# multi-tenant story rests on one function — `enforce_project_permission`
# (`api_gateway/dependencies.py`), whose bypass order is platform admin →
# active membership → company manager → project owner → lattice, and which
# answers 404 (existence-hiding) rather than 403 for anything outside the
# caller's company.
#
# WHAT THIS LEG EXERCISES, EXACTLY. Measured on the live stand 2026-09-02
# before it was written:
#
#     probe user (role=user, company_id None)   /auth/me            200
#                                               /projects            0 items
#                                               /projects/{id}     404
#     admin, the SAME project                   /projects/{id}     200
#                                                /projects          16 items
#
# So the rung under test is **a caller who belongs to no company**, and the 404
# comes from the cross-company check that runs BEFORE any grant is consulted.
#
# WHAT IT DOES NOT EXERCISE, and this is a declaration rather than an omission:
# a MEMBER of the project's company who lacks the grant. That is a different
# rung of the same function, it answers 403 rather than 404, and reaching it
# needs a company membership this leg would have to create — a write into the
# authz store that the gate would then have to unwind. The positive grant path
# is untested live by the product's own record ("nobody in this deployment holds
# the new grant yet", knowledge/decision/366c713c).
#
# NO NEW STATE. The leg reuses the user section 5 already creates and section 17
# already deactivates. Creating a second probe would add a row to a table that
# measured 99 users, 72 of them `test-*` left by earlier runs.
#
# Declared skip: the smoke user could not log in. Switch: SMOKE_RIGHTS_LEG=0.

rights_leg() {
  # Initialised, not merely declared: `local x` leaves x UNSET and this file runs
  # under `set -u`, so a later read would die before reporting anything.
  local admin_auth="$1" project_id="$2" probe_email="$3" probe_password="$4"
  local probe_token="" body="" code="" admin_n="" probe_n=""

  if [ "${SMOKE_RIGHTS_LEG:-1}" = "0" ]; then
    warn "rights leg switched off (SMOKE_RIGHTS_LEG=0)" \
      "the rights boundary is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16i. Rights: a caller outside the company sees nothing ---"

  if [ -z "$project_id" ] || [ -z "$probe_email" ]; then
    warn "rights leg has no project or no probe user" \
      "the rights boundary is NOT verified — section 5 (user) or section 9 (project) did not produce one"
    return 0
  fi

  body=$(curl -s -X POST "$BASE/api/v1/auth/login" \
    -H "Content-Type: application/json" \
    -d "{\"email\":\"$probe_email\",\"password\":\"$probe_password\"}" || echo "")
  probe_token=$(echo "$body" | python3 -c \
    "import sys,json; print(json.load(sys.stdin).get('access_token',''))" 2>/dev/null || echo "")

  if [ -z "$probe_token" ]; then
    warn "the smoke's own user could not log in" \
      "the rights boundary is NOT verified — without a live non-admin token every denial below would be indistinguishable from a dead token"
    return 0
  fi

  # THE POSITIVE CONTROL, and it is not decoration. A revoked, expired or
  # malformed token produces exactly the 404 this leg asserts below, so without
  # proving the token is alive the leg would pass on a broken login and report
  # the rights boundary as held.
  code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "Authorization: Bearer $probe_token" "$BASE/api/v1/auth/me" || echo "000")
  assert_status "rights[token-alive] the probe's own token is accepted" "200" "$code" ""

  # The subject: the same project, two callers.
  code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "Authorization: Bearer $probe_token" "$BASE/api/v1/projects/$project_id" || echo "000")
  assert_status "rights[project-hidden] a caller outside the company cannot read the project" \
    "404" "$code" ""

  # The other half of the same measurement. Without it a gateway answering 404
  # to EVERYONE — a deleted project, a broken route, a dead graph — would satisfy
  # the assertion above and read as a rights boundary being enforced.
  code=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "$admin_auth" "$BASE/api/v1/projects/$project_id" || echo "000")
  assert_status "rights[control-visible] the SAME project is readable by an entitled caller" \
    "200" "$code" ""

  # Listing is scoped too, and it is a separate mechanism from the single read:
  # one filters rows, the other hides an id. A leg that checked only the second
  # would miss a listing that returns every tenant's projects.
  body=$(curl -s -H "Authorization: Bearer $probe_token" "$BASE/api/v1/projects" || echo "")
  probe_n=$(echo "$body" | python3 -c \
    "import sys,json; d=json.load(sys.stdin); print(len(d.get('projects', d if isinstance(d,list) else [])))" \
    2>/dev/null || echo "-1")
  # NOT assert_status: it labels its third argument "HTTP <n>", and a count of 0
  # would print as `(HTTP 0)` — which is exactly what curl reports for a connection
  # that never happened. A reader would see a successful assertion and read it as a
  # dead gateway. Measured on the first live run of this leg.
  if [ "$probe_n" = "0" ]; then
    c green "  PASS  rights[list-empty] the listing shows the probe 0 projects"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  rights[list-empty] — the probe's listing returned '$probe_n' project(s), expected 0"
    c red "        body: ${body:0:200}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - rights[list-empty]: probe listing returned '$probe_n'"
  fi

  body=$(curl -s -H "$admin_auth" "$BASE/api/v1/projects" || echo "")
  admin_n=$(echo "$body" | python3 -c \
    "import sys,json; d=json.load(sys.stdin); print(len(d.get('projects', d if isinstance(d,list) else [])))" \
    2>/dev/null || echo "-1")
  if [ "$admin_n" -gt 0 ] 2>/dev/null; then
    c green "  PASS  rights[list-control] the same listing shows an entitled caller $admin_n project(s)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  rights[list-control] — the entitled caller's listing is also empty ($admin_n); the empty listing above says nothing about rights"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - rights[list-control]: admin listing returned '$admin_n'"
  fi

  return 0
}
