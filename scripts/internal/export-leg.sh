#!/usr/bin/env bash
# Section 16j — exporting a project's knowledge is a promise a person STARTS and
# expects to FINISH, and the smoke never asked about it.
#
# Measured 2026-09-02: `export-knowledge` and `import-knowledge` appeared **0
# times** across every smoke leg, while `review-state` appeared 9 and `/stats` 3
# — so the instrument that found the gap can find what is present. Both are named
# by the convention's own examples of a promise ("import knowledge, export a
# bundle").
#
# WHAT THIS ASSERTS, AND WHY IT IS A VALUE RATHER THAN A FORM. A bundle that is
# merely "non-empty" proves nothing: the failure worth catching is an export that
# answers 200 with somebody else's project, or with nothing in it. So the leg
# cross-checks the bundle against an INDEPENDENT read of the same project —
# `GET /conventions` — and asserts the two agree. Measured on the live stand
# before this was written: independent listing 12, bundle 12.
#
# The content is seeded BY THE PRODUCT, not by this file: every project is created
# with the default convention set (ADR-048), verified here on a throwaway project —
# 12 conventions, 0 knowledge entries, immediately after create. So there is no
# hand-built fixture standing in for an export.
#
# THE ROUND TRIP IS COVERED, and the paragraph that used to stand here saying it
# could not be was WRONG. It is kept, quoted, because its expiry is the lesson:
#
#     "BOTH smoke projects are seeded with the SAME 12 defaults — so 'found in the
#      target after importing' is satisfied by a no-op import. A round-trip leg
#      over that input would be decorative."
#
# True about the GRAPH, and irrelevant: the claim was reasoned from the projects'
# contents without ever asking what the import ANSWERS. Measured 2026-09-02, one
# call:
#
#     POST /import-knowledge  ->  {"imported_conventions": 12, "adopted_conventions": 12,
#                                  "renamed_conventions": 0, "unchanged_conventions": 0}
#
# The response counts what it took. An import that discards its payload reports 0,
# and the identical content of the two projects does not hide that — so the
# discriminating input was there all along, one layer away from where the
# conclusion stopped.
#
# What is still NOT asserted: a KNOWLEDGE entry making the trip — and BOTH reasons
# first given for that were wrong, so the measured one is written here with what
# would refute it.
#
#     said first   "no REST route creates knowledge"
#     measured     POST /{id}/knowledge/seed exists and does exactly that
#
#     said second  "it refuses a project with no forge (409 nothing_to_seed)"
#     measured     it answers 200 {"started": true, "repositories": 1}
#
# What actually holds, measured 2026-09-02 with a control:
#
#     a LOCAL project (the smoke's shape)   seed FAILS in under 10s, 0 entries written
#     a forge-backed project (control)      it RUNS — and see the duration note below
#
# The route walks MERGE-REQUEST history, and a local repository has none — so the
# run fails rather than refusing, and the smoke's project cannot be given a
# knowledge entry through REST at all. `imported_knowledge` is then 0 on a working
# import and a broken one alike, which is what makes it undiscriminating.
#
# DURATION, measured to a terminal state on both runs — and it answers the question
# the other way from the version of this comment that claimed "46 s, fast enough":
#
#     2026-08-15  15:12:58 -> 15:13:44   succeeded    46 SECONDS
#     2026-09-02  05:21:17 -> 05:30:16   succeeded    8 MIN 59 S, +37 entries
#
# Two orders of magnitude apart on the same project, so 46 s was never a property
# of the route — it was one observation, and it was the basis on which "too slow
# for a smoke" got dismissed. Nine minutes is inside the route's own thirty-minute
# cap and nowhere near a gate's budget.
#
# So the exemption holds on TWO independent grounds now, and the second is the one
# that survives a better fixture: the smoke's project cannot be seeded at all (no
# merge-request history), and even where seeding works it costs minutes.
#
# WHAT WOULD REFUTE IT: a forge-backed fixture whose seed is measured to a terminal
# state and fits the gate's budget. Measure it — do not read a single past run as
# the route's speed, which is the mistake this paragraph replaced.
#
# A PATH RULE MAKES THE TRIP WITH ITS GLOBS (ADR-148). The globs are the one half of a
# binding a copy cannot re-derive on the target, and until 2026-09-23 every exported
# path rule lost them twice over: the format encoded the list as an object — every
# bundle carried `null` — and the import request had no field for it. The counts above
# cannot see that: the rule still arrives and is counted, governing nothing. So the
# globs themselves are compared, on the bundle and on the imported rule. Declared skip:
# the rule could not be written.
#
# Declared skip: no project id. Switch: SMOKE_EXPORT_LEG=0.

# Read by the release gate's stand-in product too, so the name lives in one place.
_EXPORT_PATH_RULE_NAME="smoke round-trip path rule"
_EXPORT_PATH_RULE_SLUG="smoke-round-trip-path-rule"
_EXPORT_PATH_RULE_GLOBS='["smoke/round-trip/**"]'

# How long the round trip waits for the import it started (ADR-215: the POST answers with a RUN,
# and what the import did is read back from GET .../knowledge-import-runs/{run_id}). The smoke's
# bundle is a few dozen entries — seconds. Knob that turns the round trip red, run and seen:
# SMOKE_IMPORT_TIMEOUT=0 — the run is never read back, stays RUNNING, and the leg fails
# "did not finish".
_EXPORT_IMPORT_TIMEOUT="${SMOKE_IMPORT_TIMEOUT:-180}"

# Read a dispatched import back until it stops running or the budget runs out; prints the last read.
_await_import_run() {
  local auth="$1" target="$2" run_json="$3"
  local run_id="" state="" deadline=0
  run_id=$(echo "$run_json" | python3 -c "import sys,json; print(json.load(sys.stdin).get('run_id',''))" 2>/dev/null || echo "")
  deadline=$(( $(date +%s) + _EXPORT_IMPORT_TIMEOUT ))
  while [ -n "$run_id" ] && [ "$(date +%s)" -lt "$deadline" ]; do
    run_json=$(curl -s -H "$auth" "$BASE/api/v1/projects/$target/knowledge-import-runs/$run_id" || echo "{}")
    state=$(echo "$run_json" | python3 -c "import sys,json; print(json.load(sys.stdin).get('state',''))" 2>/dev/null || echo "")
    [ "$state" = "RUNNING" ] || break
    sleep 1
  done
  printf '%s' "$run_json"
}

export_leg() {
  # Initialised, not merely declared — `local x` leaves x UNSET under `set -u`.
  local admin_auth="$1" project_id="$2" project_name="$3" probe_email="$4" probe_password="$5"
  local target_id="${6:-}"
  local body="" code="" bundle_n="" listed_n="" bundle_name="" probe_token=""
  local bundle_file="" import_body="" imported_n="" import_state=""
  local seeded_code="" bundle_k="" imported_k=""
  local path_code="" bundle_globs="" imported_globs=""

  if [ "${SMOKE_EXPORT_LEG:-1}" = "0" ]; then
    warn "export leg switched off (SMOKE_EXPORT_LEG=0)" \
      "exporting a project's knowledge is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16j. Export: a bundle that names its project and carries its content ---"

  if [ -z "$project_id" ]; then
    warn "export leg has no project id" \
      "the export promise is NOT verified — section 9 did not produce a project"
    return 0
  fi

  # A KNOWLEDGE entry, written before the export, so the bundle has one to carry.
  #
  # This is the half the leg exempted for a whole day, on three reasons that were
  # each read off a route and never called: "no REST route creates knowledge"
  # (POST /knowledge/seed does), "seed refuses a forge-less project" (it answers
  # 200), "seeding costs minutes" (true of seed, and seed is the wrong route).
  # `POST /projects/{id}/knowledge` creates one in a single call — measured
  # 2026-09-02, 201 with the fqn, and the bundle carried it.
  #
  # Without it the round trip below is satisfied at 0 == 0: a fresh project holds
  # no knowledge, so `imported_knowledge` reads 0 for a working import and a
  # discarding one alike. The entry is what gives that number a chance to differ.
  seeded_code=$(curl -s -o /dev/null -w "%{http_code}" -X POST \
    -H "$admin_auth" -H "Content-Type: application/json" \
    -d '{"type":"note","title":"smoke round-trip entry","content":"written by the smoke so the bundle carries a knowledge entry","format":"markdown"}' \
    "$BASE/api/v1/projects/$project_id/knowledge" || echo "000")
  if [ "$seeded_code" != "201" ]; then
    # DECLARED, not silent: the knowledge half of the round trip is the assertion
    # this seeding exists for, and without the entry it would pass vacuously.
    warn "could not write a knowledge entry (HTTP $seeded_code)" \
      "the KNOWLEDGE half of the round trip is NOT verified on this run; the convention half below still is"
  fi

  # The path rule, through the same route a person uses. Its globs are what the two
  # assertions below compare.
  path_code=$(curl -s -o /dev/null -w "%{http_code}" -X POST \
    -H "$admin_auth" -H "Content-Type: application/json" \
    -d "{\"name\":\"$_EXPORT_PATH_RULE_NAME\",\"description\":\"written by the smoke so a path rule makes the round trip with its globs\",\"severity\":\"note\",\"category\":\"architecture\",\"scope\":\"path\",\"path_globs\":$_EXPORT_PATH_RULE_GLOBS}" \
    "$BASE/api/v1/projects/$project_id/conventions" || echo "000")
  if [ "$path_code" != "201" ]; then
    warn "could not write a path rule (HTTP $path_code)" \
      "whether a path rule keeps its globs through export and import is NOT verified on this run"
  fi

  body=$(curl -s -H "$admin_auth" "$BASE/api/v1/projects/$project_id/export-knowledge" || echo "")
  code=$(curl -s -o /dev/null -w "%{http_code}" -H "$admin_auth" \
    "$BASE/api/v1/projects/$project_id/export-knowledge" || echo "000")
  assert_status "export[bundle-arrives] the owner can export the project" "200" "$code" "${body:0:200}"

  bundle_name=$(echo "$body" | python3 -c \
    "import sys,json; print((json.load(sys.stdin).get('source') or {}).get('project_name',''))" \
    2>/dev/null || echo "")
  bundle_n=$(echo "$body" | python3 -c \
    "import sys,json; print(len(json.load(sys.stdin).get('conventions',[])))" 2>/dev/null || echo "-1")
  bundle_k=$(echo "$body" | python3 -c \
    "import sys,json; print(len(json.load(sys.stdin).get('knowledge_entries',[])))" 2>/dev/null || echo "-1")

  # The bundle must name THE PROJECT ASKED FOR. A 200 carrying another project's
  # knowledge is the failure a status check cannot see, and it is not theoretical:
  # the export path resolves the project itself and could resolve the wrong one.
  if [ -n "$project_name" ] && [ "$bundle_name" = "$project_name" ]; then
    c green "  PASS  export[names-its-project] the bundle names '$bundle_name'"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  export[names-its-project] — bundle says '$bundle_name', project is '$project_name'"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - export[names-its-project]: '$bundle_name' != '$project_name'"
  fi

  # The control that makes the agreement below mean something. Two empty reads
  # agree at zero, so "the counts match" is satisfied by an export that returns
  # nothing at all — the exact failure this leg exists for.
  if [ "$bundle_n" -gt 0 ] 2>/dev/null; then
    c green "  PASS  export[carries-content] the bundle carries $bundle_n convention(s)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  export[carries-content] — the bundle carries '$bundle_n'; a project is created with the default set, so zero means the export lost it"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - export[carries-content]: bundle conventions '$bundle_n'"
  fi

  # No `?limit=`: the route declares no such parameter and returns every convention.
  # It used to be sent and silently dropped — FastAPI ignores an undeclared query
  # parameter — so this read looked paginated and never was. Since 2026-09-10 the
  # gateway refuses an undeclared name (api_gateway/strict_query.py), which turned the
  # decoration into a 400 and made this leg report the listing as 0.
  listed_n=$(curl -s -H "$admin_auth" "$BASE/api/v1/projects/$project_id/conventions" \
    | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d.get('conventions', d if isinstance(d,list) else d.get('items',[]))))" \
    2>/dev/null || echo "-1")
  if [ "$bundle_n" = "$listed_n" ]; then
    c green "  PASS  export[counts-agree] bundle and listing both say $bundle_n"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  export[counts-agree] — bundle says '$bundle_n', the listing says '$listed_n'"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - export[counts-agree]: bundle '$bundle_n' vs listing '$listed_n'"
  fi

  # The path rule's globs, as the bundle carries them. `null` here is the shape every
  # bundle had until 2026-09-23 — the rule counted, its binding gone.
  if [ "$path_code" = "201" ]; then
    bundle_globs=$(echo "$body" | python3 -c "
import json, sys
rule = next((c for c in json.load(sys.stdin).get('conventions', []) if c.get('name') == sys.argv[1]), None)
print('absent' if rule is None else json.dumps(rule.get('path_globs')))" "$_EXPORT_PATH_RULE_NAME" \
      2>/dev/null || echo "unreadable")
    if [ "$bundle_globs" = "$_EXPORT_PATH_RULE_GLOBS" ]; then
      c green "  PASS  export[bundle-carries-the-globs] the bundle carries the path rule's globs $bundle_globs"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  export[bundle-carries-the-globs] — the path rule's globs in the bundle are '$bundle_globs', written as $_EXPORT_PATH_RULE_GLOBS"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - export[bundle-carries-the-globs]: '$bundle_globs' != $_EXPORT_PATH_RULE_GLOBS"
    fi
  fi

  # THE ROUND TRIP. A bundle nobody can import is a file, not a backup, and the
  # import is the half that WRITES — the riskier one and the one with no assertion
  # anywhere until now. The target is the smoke's second project, deleted with the
  # first in section 17, so the trip leaves nothing behind.
  if [ -z "$target_id" ]; then
    warn "no second project for the round trip" \
      "IMPORTING a bundle is NOT verified — section 11 did not produce a target"
  else
    bundle_file=$(mktemp) || bundle_file=""
    if [ -z "$bundle_file" ]; then
      warn "could not stage the bundle for import" \
        "IMPORTING a bundle is NOT verified on this run"
    else
      printf '%s' "$body" > "$bundle_file"
      import_body=$(curl -s -X POST "$BASE/api/v1/projects/$target_id/import-knowledge" \
        -H "$admin_auth" -H "Content-Type: application/json" \
        --data-binary @"$bundle_file" || echo "")
      rm -f "$bundle_file"
      # The POST answers with the run it started; the import's own answer is read back.
      import_body=$(_await_import_run "$admin_auth" "$target_id" "$import_body")
      import_state=$(echo "$import_body" | python3 -c \
        "import sys,json; print(json.load(sys.stdin).get('state',''))" 2>/dev/null || echo "")
      if [ "$import_state" != "COMPLETED" ]; then
        # Never reaching COMPLETED inside the budget is a failure, not "still going".
        c red "  FAIL  export[round-trip-run] — the import did not finish: state '$import_state' after ${_EXPORT_IMPORT_TIMEOUT}s"
        c red "        body: ${import_body:0:300}"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - export[round-trip-run]: state '$import_state', not COMPLETED"
      fi
      imported_n=$(echo "$import_body" | python3 -c \
        "import sys,json; print((json.load(sys.stdin).get('result') or {}).get('imported_conventions',-1))" \
        2>/dev/null || echo "-1")
      imported_k=$(echo "$import_body" | python3 -c \
        "import sys,json; print((json.load(sys.stdin).get('result') or {}).get('imported_knowledge',-1))" \
        2>/dev/null || echo "-1")
      # The count is the assertion. The two projects hold the SAME default set, so
      # "the conventions are present afterwards" is satisfied by an import that
      # wrote nothing — but the RESPONSE counts what it took, and a discarding
      # import reports 0 against a bundle that carried $bundle_n.
      if [ "$imported_n" = "$bundle_n" ]; then
        c green "  PASS  export[round-trip] the import took all $bundle_n convention(s) the bundle carried"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  export[round-trip] — the bundle carried '$bundle_n', the import reports '$imported_n'"
        c red "        body: ${import_body:0:200}"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - export[round-trip]: carried '$bundle_n', imported '$imported_n'"
      fi

      # The KNOWLEDGE half, and it needs its own assertion rather than riding the
      # one above. Conventions arrive with the project (ADR-048) and knowledge does
      # not, so the two halves fail independently: an import that takes the default
      # set and drops the entries reports a perfect convention count.
      if [ "$bundle_k" -gt 0 ] 2>/dev/null && [ "$imported_k" = "$bundle_k" ]; then
        c green "  PASS  export[round-trip-knowledge] the import took all $bundle_k knowledge entr(ies) the bundle carried"
        PASS=$((PASS + 1))
      elif [ "$bundle_k" = "0" ]; then
        # Not a failure of the import — the bundle had nothing to carry, which the
        # seeding warning above has already reported. Saying it twice as a FAIL
        # would blame the wrong half.
        warn "the bundle carried no knowledge entry" \
          "export[round-trip-knowledge] did NOT run; the entry was not written, see the warning above"
      else
        c red "  FAIL  export[round-trip-knowledge] — the bundle carried '$bundle_k', the import reports '$imported_k'"
        c red "        body: ${import_body:0:200}"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - export[round-trip-knowledge]: carried '$bundle_k', imported '$imported_k'"
      fi

      # The imported path rule, read back from the TARGET by the identity the import gives
      # it. The count above already includes this rule, so it is the value — the globs —
      # that says whether the copy governs anything.
      if [ "$path_code" = "201" ]; then
        imported_globs=$(curl -s -H "$admin_auth" \
          "$BASE/api/v1/projects/$target_id/conventions/$target_id::convention/$_EXPORT_PATH_RULE_SLUG" \
          | python3 -c "import json, sys; print(json.dumps(json.load(sys.stdin).get('path_globs')))" \
          2>/dev/null || echo "unreadable")
        if [ "$imported_globs" = "$_EXPORT_PATH_RULE_GLOBS" ]; then
          c green "  PASS  export[round-trip-globs] the imported path rule governs $imported_globs"
          PASS=$((PASS + 1))
        else
          c red "  FAIL  export[round-trip-globs] — the imported path rule's globs are '$imported_globs', the source's $_EXPORT_PATH_RULE_GLOBS"
          FAIL=$((FAIL + 1))
          ERRORS="${ERRORS}\n  - export[round-trip-globs]: '$imported_globs' != $_EXPORT_PATH_RULE_GLOBS"
        fi
      fi
    fi
  fi

  # A bundle is the whole of a project's knowledge in one file, so who may take it
  # is part of the promise. The gateway hides a project from a caller who cannot
  # see it (404, existence-hiding) — the same contract section 16i asserts on the
  # project read, checked here on the heavier door.
  if [ -z "$probe_email" ]; then
    warn "no probe user for the export boundary" \
      "who may TAKE a bundle is NOT verified — section 5 did not produce a user"
    return 0
  fi
  probe_token=$(curl -s -X POST "$BASE/api/v1/auth/login" -H "Content-Type: application/json" \
    -d "{\"email\":\"$probe_email\",\"password\":\"$probe_password\"}" \
    | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))" \
    2>/dev/null || echo "")
  if [ -z "$probe_token" ]; then
    warn "the smoke's own user could not log in" \
      "who may TAKE a bundle is NOT verified — a denial to a dead token would prove nothing"
    return 0
  fi
  code=$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer $probe_token" \
    "$BASE/api/v1/projects/$project_id/export-knowledge" || echo "000")
  assert_status "export[hidden-from-outsider] a caller outside the company cannot take the bundle" \
    "404" "$code" ""

  return 0
}
