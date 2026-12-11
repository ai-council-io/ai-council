#!/usr/bin/env bash
# The one probe every browser leg of the e2e gate runs before paying for Playwright.
#
# NOT an entry point. Sourced by each scripts/internal/browser-*-leg.sh itself, so a leg
# sourced on its own — as the offline unit tests do — has it too.
#
# What it does NOT do: launch anything. It checks that the two binaries a headless run needs
# are on disk. It asks for the HEADLESS SHELL, which is a separate download from the headed
# binary: a probe for the headed binary alone passes on a machine where every headless run
# then dies (the transcript leg spent a full run learning this). Three legs carried this block
# byte for byte until 2026-09-21; the fourth would have made it four copies of one fact.

# shellcheck disable=SC2317  # called from the legs, not fall-through

# Returns 0 when Playwright under <ui_dir> has both binaries, non-zero otherwise. Prints
# nothing: the calling leg says, in its own words, what went unverified.
playwright_has_browser() {
  local ui_dir="${1:?playwright_has_browser needs the ui directory}"
  (cd "$ui_dir" && node -e "
const { chromium } = require('@playwright/test');
const fs = require('node:fs');
const headed = chromium.executablePath();
const shell = headed
  .replace(/chromium-/, 'chromium_headless_shell-')
  .replace(/chrome-linux64\/chrome$/, 'chrome-headless-shell-linux64/chrome-headless-shell');
if (!fs.existsSync(headed) || !fs.existsSync(shell)) process.exit(1);
" >/dev/null 2>&1)
}
