#!/usr/bin/env bash
# The knowledge page in a real browser: the search reaches what only the server
# can match, nothing the page draws lands out of reach, and a selected entry is
# a link its address opens.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the
# PASS/FAIL counters this file increments. It prints NO section heading of its
# own — it runs as the second leg of section 16g (e2e-smoke.sh:1289), beside
# `browser_overflow_leg`. This header said "gate leg 16h" until 2026-09-08; that
# number was the smoke's heading when this leg was written on 2026-08-27, and the
# review section took it on 2026-09-02 (`--- 16h. Review: ...`). The leg has had
# no number of its own since.
#
# ## Three promises, and the failure record must say WHICH
#
# The spec holds the search half, the header's geometry (since 2026-09-08) and,
# since 2026-10-20, the entry-as-link half: the path
# `/knowledge/<type>/<id>` opens the entry on a cold load, and opening an entry
# writes that path. The geometry
# half exists because the defect below was on the Knowledge page and only a
# browser at 1600px could see it. So this leg's red is not self-explaining, and the FAIL branch
# reads the failing test titles out of the reporter rather than naming a promise
# it did not check.
#
# ## Why a browser at all
#
# The Knowledge page used to filter an already-loaded list on the client with a
# plain substring over title-or-tag. Everything below the browser was green while
# it did: the route carried `name_match`, the schema declared every key of the
# server's answer, and the agent surface has had spelling variants and a per-word
# conjunction since AF-30. The one thing nothing checked was whether the page
# ASKED. So `cfg` reached entries titled `config` for an agent and nothing at all
# for a person standing in front of the same base (AF-118).
#
# The acceptance case is a ROW A CLIENT FILTER CANNOT PRODUCE, and only a browser
# against the deployed container can show one: a component test proves the page
# renders what it is handed, never that it is handed the server's answer.
#
# ## What it runs against: a subject this leg builds
#
# The project the analysis leg built, handed over by id, and four entries this leg
# plants in it (`_ks_plan`): a title the server's filter answers for `cfg` although
# it carries no `cfg`, a title that answer leaves out, and two titles that share no
# title between `disk` and `cleanup`. The spec is handed them and discovers nothing;
# the entries are removed when the leg ends.
#
# Until 2026-10-25 the spec DISCOVERED its subject in `beforeAll`, asking every
# project on the stand five expanding queries and three phrases — the analysed
# project carries no entries of its own. Its cost was the stand's: projects times
# queries, each one to three seconds under the gate's load. That day the gate's two
# projects and four `smoke-review-lines-*` left by earlier runs stood in front of the
# first project that answered, discovery ran out the 30 s the hook shares with the
# test, and Playwright reported the timeout under the first test's title with six
# more "did not run". Planted, it costs four writes and four deletes, and its verdict
# is about data the gate built rather than about whatever the stand holds. The
# titles are judged against the listing's own filter (`expand_positions`) by
# tests/unit/test_release_gate/test_the_knowledge_search_leg_builds_its_own_subject.py.

# The headless-browser probe is shared by every browser leg: scripts/internal/playwright-browser.sh.
# shellcheck source=playwright-browser.sh
source "$(dirname "${BASH_SOURCE[0]}")/playwright-browser.sh"

# shellcheck disable=SC2317  # called from the smoke, not fall-through

# Returns 0 ALWAYS. Under the smoke's `set -euo pipefail` a non-zero return from a
# leg ends the SCRIPT at that line — measured on the transcript leg's first live
# run, which silently took the isolation leg and the cleanup with it.
#
# ## The switch is the guard, and that is not laziness
#
# Leg 16g first guarded itself by asking the API for a package graph — a PROXY for
# "is there a product behind this". The offline release-gate fixture answers that
# question with a graph, because it is built to, so the guard let a browser into a
# test that must never launch one: 16 failed, 26 minutes. A switch is the only
# discriminator a fixture cannot fake, because it is not derived from data.
#
# ## A run where everything skipped is NOT a pass
#
# Playwright exits 0 when every test skips. Reporting PASS on that would be this
# item's own defect one level up: an emptiness indistinguishable from a verdict.
# The counts are read out of the reporter's tail, and a run with no passing test is
# reported UNVERIFIED with the reason.
#
# ## Seen red: twice, and the first one cost an hour to read
#
# 2026-09-07, release-2026-09-07-2223-x86-64-v2 aborted here — on the GEOMETRY
# half, not the search. The branch picker is a native <select>, which takes its
# width from its WIDEST OPTION: 155 branches on the analysed project rendered it
# 442px wide, grew the header's action group from 835px to 1305px, and drew
# "Create" — the page's primary action — at [1624, 1713] inside a [224, 1600]
# clipping box. Present in the DOM, green in every unit test, unreachable by a
# person.
#
# 2026-09-08, on purpose: both guards reverted, the ui image rebuilt from the
# mutated tree, `--project=knowledge-search` -> 2 failed / 3 passed, the control
# naming the cause — "unbounded the same options render 2604px wide in a 1600px
# window". Restored and rebuilt -> 5 passed.
#
# The first one is why the FAIL branch below extracts titles. The record it wrote
# read "a person's knowledge search does not reach what the server matched" for a
# geometry failure, and the first hour of the diagnosis went to the search path,
# which was never broken.
#
# ## The SEARCH half is still a claim, and that is stated rather than implied
#
# The knob that would turn it red — make the page ignore the server's answer and
# filter the loaded list itself — needs a switch inside the page, and adding one
# to the product for a test's benefit is a change to the product. So by the
# standard leg 16g holds itself to, that half is a CLAIM and not a check. The
# defect it describes was live at 15:55 on 2026-08-26 and its unit-level sibling
# (`tests/unit/api_gateway/routes/test_the_search_box_reaches_the_same_listing_agents_use.py`)
# HAS been seen red, by removing `name_match=name_match` from the route.

# What the spec examines, as JSON: the term, the phrase and four titles. `$1` tags the titles
# with this run, so two runs never share one and an entry a failed reclaim left behind is not
# mistaken for this run's. No title says "smoke": the worktree leg asks `name_match=smoke` with
# `limit=1` on the same project.
_ks_plan() {
  python3 - "$1" <<'PY'
import json
import sys

tag = sys.argv[1]
probe = f"Knowledge search probe {tag}:"
print(json.dumps({
    "term": "cfg",
    "explained": "disk cleanup",
    "titles": {
        "beyond": f"{probe} the config loader reads the environment first",
        "vanishes": f"{probe} a long branch list keeps the header on screen",
        "explained_a": f"{probe} disk usage of a clone is measured weekly",
        "explained_b": f"{probe} the cleanup job keeps the last seven runs",
    },
}))
PY
}

# Plant the plan's entries in `$1` and leave the spec's subject in KS_SUBJECT; the planted
# addresses go to KS_PLANTED for `_ks_remove_subject`. Called directly, never through `$(…)`:
# the globals it sets would not survive a subshell. A write that is refused leaves KS_SUBJECT
# empty and the reason in KS_PLANT_WHY, after removing what it had already written — a half
# subject would make the spec assert about a page the leg did not build.
_ks_plant_subject() {
  local project_id="$1" plan key title answer code fqn beyond_fqn=""
  KS_SUBJECT=""
  KS_PLANT_WHY=""
  KS_PLANTED=()
  plan=$(_ks_plan "${KS_RUN_TAG:-$$-$(date +%s)}")
  for key in beyond vanishes explained_a explained_b; do
    title=$(printf '%s' "$plan" | python3 -c "import json, sys; print(json.load(sys.stdin)['titles']['$key'])")
    answer=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
      -d "$(python3 -c 'import json, sys; print(json.dumps({"type": "note", "title": sys.argv[1], "format": "markdown", "content": "Planted by the e2e gate so the knowledge page has a search subject it can predict; removed when the leg ends."}))' "$title")" \
      "$BASE/api/v1/projects/$project_id/knowledge" || true)
    code="${answer##*$'\n'}"
    answer="${answer%$'\n'*}"
    fqn=$(printf '%s' "$answer" | python3 -c "import json, sys; print(json.load(sys.stdin).get('fqn', ''))" 2>/dev/null || echo "")
    if [ "$code" != "201" ] || [ -z "$fqn" ]; then
      # Cut by CHARACTERS in Python: a byte cut can split a multibyte character in half.
      KS_PLANT_WHY="the knowledge write for '$key' answered HTTP ${code:-none}: $(printf '%s' "$answer" | python3 -c 'import sys; print(sys.stdin.read().strip()[:200])')"
      _ks_remove_subject "$project_id"
      return 0
    fi
    KS_PLANTED+=("$fqn")
    [ "$key" = "beyond" ] && beyond_fqn="$fqn"
  done
  KS_SUBJECT=$(printf '%s' "$plan" | python3 -c '
import json, sys
plan = json.load(sys.stdin)
titles = plan["titles"]
print(json.dumps({
    "projectId": sys.argv[1],
    "term": plan["term"],
    "beyondSubstring": titles["beyond"],
    "entryFqn": sys.argv[2],
    "entryTitle": titles["beyond"],
    "vanishes": titles["vanishes"],
    "explained": plan["explained"],
}))' "$project_id" "$beyond_fqn")
}

# Remove what `_ks_plant_subject` wrote in `$1`. A delete that fails is named with its address,
# never silent: debris is how the stand grew past the discovery this leg replaced.
_ks_remove_subject() {
  local project_id="$1" fqn code
  for fqn in "${KS_PLANTED[@]}"; do
    code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE \
      "$BASE/api/v1/projects/$project_id/knowledge/$fqn" || echo "000")
    smoke_note_reclaim "the planted knowledge entry $fqn" "${code:-000}"
  done
  KS_PLANTED=()
}

# The error block of the first failing test, from the line reporter's output in `$1`: the lines
# Playwright prints between a failure's `N) [project] › …` header and its code frame (`> 251 |`),
# call log or `at …` line — bounded by LINES, not bytes, and with the cursor escapes it writes even
# into a file taken out. Empty for a run nothing failed in. Before 2026-10-25 the record carried the
# reporter's last six lines, which are progress lines, so a `beforeAll` timeout reached it only as
# the first test's title.
#
# awk reads to the end rather than `exit`: under the smoke's `pipefail` a reader that leaves early
# hands `sed` a broken pipe on a long report, and the failed pipeline would end the gate at the
# assignment that called this.
_ks_failure_cause() {
  sed -e 's/\x1b\[[0-9;]*[a-zA-Z]//g' "$1" | awk '
    stop { next }
    /^ +[0-9]+\) \[/ { inside = 1; next }
    inside && (/^ +(> +)?[0-9]+ \|/ || /^ +Call log:/ || /^ +at /) { stop = 1; next }
    inside && NF { sub(/^ +/, ""); print; if (++shown == 4) stop = 1 }
  ' | paste -sd'|' - | sed 's/|/ | /g'
}

browser_knowledge_search_leg() {
  local project_id="${1:-}"
  local repo_root out passed skipped cause

  if [ "${SMOKE_KNOWLEDGE_SEARCH_LEG:-1}" = "0" ] || [ "${SMOKE_BROWSER_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  browser knowledge-search leg (switched off)"
    return 0
  fi

  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  if [ ! -d "$repo_root/ui/node_modules" ]; then
    warn "ui dependencies are not installed" \
      "run 'npx pnpm -C ui install'; the human's knowledge search is UNVERIFIED"
    return 0
  fi
  # Probe for the HEADLESS SHELL, a separate download from the headed binary and
  # what a headless run actually launches. The transcript leg learned this by
  # spending a full run to fail with a wall of install advice.
  if ! playwright_has_browser "$repo_root/ui"; then
    warn "playwright has no usable browser here" \
      "run './node_modules/.bin/playwright install chromium' in ui/ — the LOCAL binary, not npx, which resolves a different version and downloads the wrong revision; the human's knowledge search is UNVERIFIED"
    return 0
  fi
  if [ -z "$project_id" ]; then
    c yellow "  SKIP  browser knowledge-search leg (no analysed project to plant its subject in)"
    return 0
  fi
  _ks_plant_subject "$project_id"
  if [ -z "$KS_SUBJECT" ]; then
    warn "could not plant the knowledge-search subject: $KS_PLANT_WHY" \
      "the human's knowledge search is UNVERIFIED"
    return 0
  fi

  out="$(mktemp)"
  if (cd "$repo_root/ui" && \
      KNOWLEDGE_SEARCH_SUBJECT="$KS_SUBJECT" \
      SMOKE_API_BASE="${BASE}/api/v1" \
      SMOKE_ADMIN_EMAIL="$SMOKE_ADMIN_EMAIL" \
      SMOKE_ADMIN_PASSWORD="$SMOKE_ADMIN_PASSWORD" \
      ./node_modules/.bin/playwright test e2e/knowledge-search.spec.ts \
        --project=knowledge-search --reporter=line >"$out" 2>&1); then
    passed=$(grep -oE '[0-9]+ passed' "$out" | tail -n 1 | grep -oE '[0-9]+' || echo 0)
    skipped=$(grep -oE '[0-9]+ skipped' "$out" | tail -n 1 | grep -oE '[0-9]+' || echo 0)
    if [ "${passed:-0}" -lt 1 ]; then
      warn "every knowledge-search check skipped (${skipped:-0} skipped) although the leg planted its subject" \
        "the human's knowledge search is UNVERIFIED"
    else
      c green "  PASS  the knowledge page: the search reaches server-only rows, nothing is drawn out of reach, and an entry's address opens it (${passed} checks, ${skipped:-0} skipped)"
      PASS=$((PASS + 1))
    fi
  else
    rc=1
    # WHICH of the two promises broke, read out of the reporter instead of assumed.
    # The line reporter prints the failing titles between its "N failed" and
    # "N passed" lines, each as `[project] > file:line > describe > title`, wrapped
    # in the cursor-move escapes it emits even into a file. Measured on this stand
    # 2026-09-08, both directions: a mutated geometry assertion yields exactly
    # "nothing the search draws lands outside its clipping box", and a clean run
    # yields nothing at all — which is what sends the fallback below to the record.
    failed_titles="$(sed -e 's/\x1b\[[0-9;]*[a-zA-Z]//g' "$out" \
      | awk '/[0-9]+ failed/{f=1;next}
             /[0-9]+ (passed|skipped|flaky)/{f=0}
             f && /›/{sub(/.*› /,""); gsub(/^[ \t]+|[ \t]+$/,""); if (length($0)) print}' \
      | sort -u | paste -sd'|' - | sed 's/|/ | /g')"
    # The CAUSE, which the reporter prints above its summary: a failing title alone
    # cannot tell a broken search from a hook that ran out of time, so it travels
    # into the record beside the title. When the reporter printed no error block,
    # its last lines are all there is. Both are bounded by LINES, never by bytes:
    # `cut -c1-400` counts BYTES in the C locale and can slice a multibyte character
    # in half. This spec's assertions carry em dashes and Cyrillic titles, and the
    # broken byte then travels up the smoke's stdout and kills every unit test that
    # captures it, nowhere near this line.
    cause="$(_ks_failure_cause "$out")"
    if [ -n "$failed_titles" ]; then
      c red "  FAIL  the knowledge page in a browser: ${failed_titles}"
      ERRORS="${ERRORS}\n  - the knowledge page in a browser: ${failed_titles}${cause:+ — ${cause}}"
    else
      # No title means the run died before any test reported — a missing stand, a
      # browser that would not launch, a spec that failed to load. Naming a promise
      # here would point the reader at a page nothing has looked at yet.
      c red "  FAIL  the knowledge page in a browser: the reporter named no test"
      ERRORS="${ERRORS}\n  - a browser check of the knowledge page failed before any test reported"
    fi
    if [ -n "$cause" ]; then
      c red "        cause: ${cause}"
    else
      c red "        $(tail -n 6 "$out" | tr '\n' ' ')"
    fi
    FAIL=$((FAIL + 1))
  fi
  rm -f "$out"
  _ks_remove_subject "$project_id"
  return 0
}
