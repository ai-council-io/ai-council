#!/usr/bin/env bash
# Gate leg 16e — the transcript, read in a real browser.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the
# PASS/FAIL counters this file increments.
#
# ## Why a browser at all
#
# Every other assertion about the transcript is about the API: how many rows
# come back, what the cursors say. None of them can see the thing that actually
# went wrong on 2026-08-21 — that a person opening the task saw a raw tool
# result at the top, with no indication that the task's own statement was three
# hundred rows above it and unreachable.
#
# "Reachable by scrolling up" and "does not jump under your hands while you
# read" are properties of a rendered page. They are checked here, or they are
# checked by somebody remembering to look.
#
# ## What it runs against
#
# The task the bash leg has just filled with a real agent's events — handed
# over by id, so the browser reads the SAME transcript the API assertions read
# rather than a fixture of its own. Which is also why this runs inside the
# workspace leg, before its cleanup: after it, the task is gone.

# The headless-browser probe is shared by every browser leg: scripts/internal/playwright-browser.sh.
# shellcheck source=playwright-browser.sh
source "$(dirname "${BASH_SOURCE[0]}")/playwright-browser.sh"

# shellcheck disable=SC2317  # called from the workspace leg, not fall-through

# Returns 0 ALWAYS. Under the smoke's `set -euo pipefail` a non-zero return
# from a leg ends the SCRIPT at that line — measured: the first live run of
# this leg failed on a missing browser, and the gate stopped there, silently
# skipping the isolation leg AND the cleanup that removes the run's projects.
# Assertions report through PASS/FAIL; a leg's exit status is not a channel.
browser_transcript_leg() {
  local task_id="$1"
  local repo_root out

  if [ "${SMOKE_BROWSER_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  browser transcript leg (SMOKE_BROWSER_LEG=0)"
    return 0
  fi
  if [ -z "$task_id" ]; then
    warn "no task to read in the browser" "browser transcript leg skipped"
    return 0
  fi

  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  if [ ! -d "$repo_root/ui/node_modules" ]; then
    warn "ui dependencies are not installed" \
      "run 'npx pnpm -C ui install'; the rendered transcript is UNVERIFIED"
    return 0
  fi
  # Probe for the BROWSER, not for the runner. ``playwright --version`` answers
  # happily on a machine with no browsers installed, and the leg then spends a
  # full test run to fail with a wall of install advice — which is what the
  # first live run of this leg did.
  #
  # The probe asks for the HEADLESS SHELL, which is what a headless run
  # actually launches and is a separate download from the headed binary. The
  # first attempt checked ``chromium.executablePath()``, saw the headed browser
  # a previous install had left behind, and passed — then the run died on a
  # missing shell of a different revision.
  if ! playwright_has_browser "$repo_root/ui"; then
    warn "playwright has no usable browser here" \
      "run './node_modules/.bin/playwright install chromium' in ui/ — the LOCAL binary, not npx, which resolves a different version and downloads the wrong revision; the rendered transcript is UNVERIFIED"
    return 0
  fi

  # Does the fixture transcript outgrow one window? The two pagination tests in the
  # spec cannot mean anything if it does not, and before this they asserted the
  # precondition instead of declaring it — a fixture shortfall arrived as "the
  # transcript is not readable in the browser" (2026-09-09, total=288 returned=288)
  # while the SHELL half of the same check declared the same shortfall as a warning.
  # One fact, one source: this is the same question `transcript_assertions` asks.
  #
  # Decided by the API's own counts, never by whether the marker renders. Skipping on
  # a missing marker would blind the gate exactly where the defect lives — a renderer
  # that stopped drawing it while rows exist is what these tests are for.
  local win_body="" win_total="" win_returned="" paginates="0"
  win_body=$(smoke_curl -s "$BASE/api/v1/tasks/$task_id/messages" || echo "")
  win_total=$(echo "$win_body" | python3 -c "import sys,json; print(json.load(sys.stdin).get('total_count',0))" 2>/dev/null || echo 0)
  win_returned=$(echo "$win_body" | python3 -c "import sys,json; print(len(json.load(sys.stdin).get('messages') or []))" 2>/dev/null || echo 0)
  if [ "$win_total" -gt "$win_returned" ] 2>/dev/null; then
    paginates="1"
  else
    warn "the rendered transcript's pagination was not exercised" \
      "total=$win_total returned=$win_returned — raise SMOKE_FILLER_ROWS; the two paging tests declared a skip"
  fi

  out="$(mktemp)"
  if (cd "$repo_root/ui" && \
      SMOKE_TRANSCRIPT_PAGINATES="$paginates" \
      SMOKE_TASK_ID="$task_id" \
      SMOKE_API_BASE="${BASE}/api/v1" \
      SMOKE_ADMIN_EMAIL="$SMOKE_ADMIN_EMAIL" \
      SMOKE_ADMIN_PASSWORD="$SMOKE_ADMIN_PASSWORD" \
      ./node_modules/.bin/playwright test e2e/transcript.spec.ts \
        --project=transcript --reporter=line >"$out" 2>&1); then
    c green "  PASS  the transcript reads correctly in a browser"
    PASS=$((PASS + 1))
  else
    rc=1
    c red "  FAIL  the rendered transcript did not behave"
    # The last lines carry Playwright's own diff; anything more would bury the
    # rest of the gate's output.
    c red "        $(tail -n 12 "$out" | tr '\n' ' ' | cut -c1-400)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - the transcript is not readable in the browser"
  fi
  rm -f "$out"
  return 0
}
