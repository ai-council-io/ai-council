#!/usr/bin/env bash
# Gate leg 16g — nothing is drawn where nobody can reach it.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the
# PASS/FAIL counters this file increments.
#
# ## Why a browser at all
#
# 2026-08-20: clicking a node on either graph page opened the detail panel at
# left=1916 in a 1916px window — open, correct, and clipped away by
# `body { overflow-x: hidden }`. Nobody had ever seen it. It survived vitest
# (jsdom does no layout), tsc, pnpm build and a "the DOM has the right text"
# check. Only getBoundingClientRect in a real browser could see it, and the same
# class had already cost an incident on 2026-07-05 — so this is the second, not
# the unlucky first (AF-303).
#
# ## What it runs against
#
# The project the analysis leg has just built a graph for, handed over by id, so
# the browser measures the SAME graph the API assertions measured. Given nothing,
# the spec discovers a project with a non-empty package graph, and skips loudly
# when there is none rather than inventing a fixture and proving something about
# the fixture.

# The headless-browser probe is shared by every browser leg: scripts/internal/playwright-browser.sh.
# shellcheck source=playwright-browser.sh
source "$(dirname "${BASH_SOURCE[0]}")/playwright-browser.sh"

# shellcheck disable=SC2317  # called from the smoke, not fall-through

# Returns 0 ALWAYS. Under the smoke's `set -euo pipefail` a non-zero return from
# a leg ends the SCRIPT at that line — measured on the transcript leg's first
# live run, which silently took the isolation leg and the cleanup with it.
#
# ## The knob that turns this leg RED, and it has been run
#
#   OVERFLOW_LEAVE_GUARD_OFF=1
#
# strands the detail panel for real in the live page — `min-w-0` removed from the
# canvas's flex child, exactly the pre-2026-08-20 geometry — so the spec fails on the
# product's own layout rather than on a rewritten expectation.
#
# Measured 2026-08-26 against the deployed `ui`, both directions, at THIS leg's level
# rather than the spec's:
#
#     guard in place   PASS  nothing is drawn out of reach (3 states measured)   rc=0
#     knob set         FAIL  something is drawn outside its clipping box         rc=1
#
# Two of the three tests fail under the knob, and the second one is worth naming: the
# mutation control asserts the page is CLEAN before it breaks it, and with the guard
# already off that premise is false. It fails for a true reason, so it is left alone
# rather than taught to tolerate the knob.
#
# An assertion nobody has seen red is a claim, not a check, and until this paragraph
# existed that is what this leg was.
browser_overflow_leg() {
  local project_id="${1:-}"
  local repo_root out

  local nodes graph_resp graph_code graph_body
  if [ "${SMOKE_OVERFLOW_LEG:-1}" = "0" ] || [ "${SMOKE_BROWSER_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  browser overflow leg (switched off)"
    return 0
  fi

  # Ask for the graph BEFORE launching a browser. With no nodes there is no node to
  # click, so the spec would skip anyway — but only after paying for Playwright, a
  # browser probe and a page load. It also keeps the leg harmless where the smoke is
  # driven against a SCRIPTED API with no product behind it
  # (tests/unit/test_release_gate) — a context an offline unit test must not have a
  # browser dragged into, and one this leg would otherwise enter on every scenario.
  if [ -z "$project_id" ]; then
    warn "no analysed project to click a node on" "screen geometry is UNVERIFIED"
    return 0
  fi
  # The status is read SEPARATELY from the body, and that is the whole point of the
  # shape below.  The previous version was `curl -sf … || echo 0`, which collapsed a
  # refused connection, a 401, a 404 and a genuinely empty graph into the same `0` —
  # so the warning blamed the FIXTURE for what was usually the instrument.  It is the
  # HTTP form of "a zero from inability against a zero from observation"
  # (knowledge/note/ce6da51e, rule 1: require a real status, never its negation).
  graph_resp=$(curl -s -w '\n%{http_code}' --max-time 10 \
    -H "Authorization: Bearer ${TOKEN:-}" \
    "${BASE}/api/v1/projects/${project_id}/graph?level=package" 2>/dev/null || echo "")
  graph_code=$(printf '%s' "$graph_resp" | tail -n 1)
  graph_body=$(printf '%s' "$graph_resp" | sed '$d')
  if [ "$graph_code" != "200" ]; then
    warn "could not READ the package graph (HTTP '${graph_code:-none}')" \
      "this says NOTHING about the graph — the request never landed; screen geometry is UNVERIFIED"
    return 0
  fi
  nodes=$(printf '%s' "$graph_body" | python3 -c 'import sys,json
try: print(len(json.load(sys.stdin).get("nodes", [])))
except Exception: print("unparsable")' 2>/dev/null || echo "unparsable")
  # A non-numeric answer must not reach `[ … -lt … ]`: under `set -e` that is a fatal
  # error, and it would end the whole gate from inside a guard (knowledge/note/d86b84cb).
  case "$nodes" in
    ''|*[!0-9]*)
      warn "the package graph answered 200 with a body this leg cannot read" \
        "instrument, not subject; screen geometry is UNVERIFIED"
      return 0
      ;;
  esac
  if [ "$nodes" -lt 1 ]; then
    warn "the analysed project has no package graph to click" \
      "the product answered 200 with zero package nodes; screen geometry is UNVERIFIED"
    return 0
  fi

  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  if [ ! -d "$repo_root/ui/node_modules" ]; then
    warn "ui dependencies are not installed" \
      "run 'npx pnpm -C ui install'; screen geometry is UNVERIFIED"
    return 0
  fi
  # Probe for the HEADLESS SHELL, which is what a headless run launches and is a
  # separate download from the headed binary — the transcript leg learned this by
  # spending a full run to fail with a wall of install advice.
  if ! playwright_has_browser "$repo_root/ui"; then
    warn "playwright has no usable browser here" \
      "run './node_modules/.bin/playwright install chromium' in ui/ — the LOCAL binary, not npx, which resolves a different version and downloads the wrong revision; screen geometry is UNVERIFIED"
    return 0
  fi

  out="$(mktemp)"
  if (cd "$repo_root/ui" && \
      OVERFLOW_PROJECT_ID="$project_id" \
      SMOKE_API_BASE="${BASE}/api/v1" \
      SMOKE_ADMIN_EMAIL="$SMOKE_ADMIN_EMAIL" \
      SMOKE_ADMIN_PASSWORD="$SMOKE_ADMIN_PASSWORD" \
      ./node_modules/.bin/playwright test e2e/overflow.spec.ts \
        --project=overflow --reporter=line >"$out" 2>&1); then
    # The measurement frame, not just the verdict: "0 out of reach" over an
    # unstated population is indistinguishable from a page that never rendered.
    c green "  PASS  nothing is drawn out of reach ($(grep -c 'examined' "$out" 2>/dev/null || echo 0) states measured)"
    PASS=$((PASS + 1))
  elif grep -q 'INSTRUMENT:' "$out" 2>/dev/null; then
    # The spec never reached any geometry, and it says so in its own words. Reporting
    # "something is drawn outside its clipping box" here would accuse the layout of a
    # run that did not look at the layout — the failure mode this leg's own guard was
    # rewritten to stop (knowledge/note/ce6da51e, rule 2: a refusal naming the wrong
    # cause sends the next reader to fix what is not broken). A WARN, not a FAIL: the
    # subject is unmeasured, which is not the same fact as the subject being wrong.
    warn "the overflow spec could not put the page into the state it measures" \
      "instrument, not subject; screen geometry is UNVERIFIED"
    c yellow "        $(tail -n 6 "$out" | tr '\n' ' ')"
  else
    rc=1
    c red "  FAIL  something is drawn outside its clipping box"
    # Bounded by LINES, never by bytes. `cut -c1-400` counts BYTES in the C locale, so
    # it can slice a multibyte character in half — and this leg's own assertions carry
    # em dashes. The broken byte then travels up the smoke's stdout, and every unit
    # test that CAPTURES that stdout dies with `UnicodeDecodeError: invalid
    # continuation byte`, nowhere near this line. Measured: 16 of 41 in one run.
    # The transcript leg (16e) still carries the byte form; its text is Playwright's
    # own ASCII today, so it has not fired there yet.
    c red "        $(tail -n 6 "$out" | tr '\n' ' ')"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - a visible element sits where nobody can reach it"
  fi
  rm -f "$out"
  return 0
}
