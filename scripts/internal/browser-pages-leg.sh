#!/usr/bin/env bash
# Gate leg 16g — the pages a project opens render, on a desktop and on a phone.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the
# PASS/FAIL counters this file increments.
#
# ## Why it exists
#
# The `desktop` and `mobile` Playwright projects (ui/e2e/smoke.spec.ts, mobile.spec.ts) had no
# caller for months, and rotted the way an uncalled check does: their sign-in registered a fixture
# user that a provisioned install refuses (register=401, login=401, measured 2026-09-21), so every
# spec died before its first line, and three of them asserted pages the router stopped serving
# long ago (`/drift`, `/metrics`, `/layers`). Nothing noticed, because nothing ran them. They sign
# in as the smoke admin now; this leg is the caller they never had.
#
# ## What it does NOT do
#
# It proves a page RENDERS its frame — the heading, the tree, the level switcher — on the project
# the analysis leg built. It does not judge what the page says, and it opens only the pages the
# specs of the two projects name (dashboard, project overview, chat, compliance, quality, code,
# graph on a phone; the workspace hub, its task list with long names and a task page in every
# work mode, on a desktop and a phone — workspace-lists.spec.ts, mobile.spec.ts). On a phone it
# also opens every page the router serves and measures sideways scroll, the header under the
# status bar and field sizes (mobile-pages.spec.ts, ADR-210). A check that needs a subject the
# stand does not have (a task, an analysis run, a role) skips, and says so.
# A page nobody named in a spec is not covered by this leg.
#
# ## The knob that turns this leg RED, and it has been run
#
#   SMOKE_PAGES_BREAK=1
#
# makes the Compliance check open `/projects/<id>/compliance-renamed` — an address the router does
# not serve, which is exactly what a renamed page looks like to the caller that was not updated.
# The product's NotFound page renders instead of the heading, and the spec fails on it.
# Run 2026-09-21 on the local stand: without the knob PASS (11 passed); with it FAIL, citing
# `Expected substring: "Compliance"` and `element(s) not found`.

# The headless-browser probe is shared by every browser leg: scripts/internal/playwright-browser.sh.
# shellcheck source=playwright-browser.sh
source "$(dirname "${BASH_SOURCE[0]}")/playwright-browser.sh"

# shellcheck disable=SC2317  # called from the smoke, not fall-through

# Returns 0 ALWAYS. Under the smoke's `set -euo pipefail` a non-zero return from a leg ends the
# SCRIPT at that line (knowledge/note/d86b84cb, rule 1).
browser_pages_leg() {
  local project_id="${1:-}"
  local repo_root out passed

  if [ "${SMOKE_PAGES_LEG:-1}" = "0" ] || [ "${SMOKE_BROWSER_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  browser pages leg (switched off)"
    return 0
  fi
  # The project the analysis leg completed. Without it the specs would discover the first project
  # the admin can list, which on a shared stand is somebody else's — a pass there says nothing
  # about the install this gate just built.
  if [ -z "$project_id" ]; then
    warn "no analysed project to open the pages of" "page rendering is UNVERIFIED"
    return 0
  fi

  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  if [ ! -d "$repo_root/ui/node_modules" ]; then
    warn "ui dependencies are not installed" \
      "run 'npx pnpm -C ui install'; page rendering is UNVERIFIED"
    return 0
  fi
  if ! playwright_has_browser "$repo_root/ui"; then
    warn "playwright has no usable browser here" \
      "run './node_modules/.bin/playwright install chromium' in ui/ — the LOCAL binary, not npx, which resolves a different version and downloads the wrong revision; page rendering is UNVERIFIED"
    return 0
  fi

  out="$(mktemp)"
  local rc=0
  (cd "$repo_root/ui" && \
      SMOKE_PROJECT_ID="$project_id" \
      SMOKE_API_BASE="${BASE}/api/v1" \
      SMOKE_ADMIN_EMAIL="$SMOKE_ADMIN_EMAIL" \
      SMOKE_ADMIN_PASSWORD="$SMOKE_ADMIN_PASSWORD" \
      ./node_modules/.bin/playwright test --project=desktop --project=mobile \
        --reporter=line >"$out" 2>&1) || rc=$?
  # Playwright colours the text of a failed assertion even when writing to a file (no TTY, no
  # FORCE_COLOR — seen on the first red run of this leg, 2026-09-21), and the escape codes landed
  # in the gate's log. Stripped once here, so every line read below is plain text.
  sed -i -e 's/\x1b\[[0-9;]*[a-zA-Z]//g' "$out"
  if [ "$rc" -eq 0 ]; then
    # The count travels with the verdict: "every page renders" over an unstated population is
    # indistinguishable from a run that skipped them all.
    passed="$(grep -oE '[0-9]+ passed' "$out" | tail -n 1)"
    c green "  PASS  every page the specs open renders, desktop and phone (${passed:-count unread})"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a page a project opens did not render"
    # Bounded by LINES, never by bytes (see browser-overflow-leg.sh: a byte cut can split a
    # multibyte character and break every test that captures the smoke's stdout).
    c red "        $(grep -E '^\s+[0-9]+\) |Error:|Expected|Received' "$out" | head -n 6 | tr '\n' ' ')"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - a project page did not render in the browser"
  fi
  rm -f "$out"
  return 0
}
