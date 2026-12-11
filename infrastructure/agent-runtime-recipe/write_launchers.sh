#!/bin/sh
# Writes the launchers in <root>/bin through which everything runs the agent's tools (RN-5.4).
#
#   codex, gemini, playwright-mcp — the package's own entry script on the SHIPPED node, by
#     absolute path. Not the npm shim: its `#!/usr/bin/env node` depends on PATH and on the
#     host's /usr/bin/env, and neither is ours.
#   chromium — the browser with the libraries shipped beside it (browser-libs/), given to it
#     ALONE. Measured 2026-10-29: handed to the whole Playwright MCP process instead, the
#     22.04-built libsystemd in that directory broke /usr/bin/env on Ubuntu 26.04
#     ("version LIBSYSTEMD_254 not found") and no browser ever started.
#
# Usage: write_launchers.sh [root]    (default /opt/ai-council)
set -eu
root="${1:-/opt/ai-council}"
modules="$root/tools/node_modules"

for tool in codex gemini playwright-mcp; do
    entry="$(readlink -f "$modules/.bin/$tool")" || { echo "no $tool in $modules/.bin" >&2; exit 1; }
    [ -f "$entry" ] || { echo "$tool points at nothing: $entry" >&2; exit 1; }
    {
        echo '#!/bin/sh'
        if [ "$tool" = playwright-mcp ]; then
            # Where `install-browser` put chromium and ffmpeg (screenshots, video).
            echo "PLAYWRIGHT_BROWSERS_PATH=$root/ms-playwright; export PLAYWRIGHT_BROWSERS_PATH"
        fi
        echo "exec $root/node/bin/node $entry \"\$@\""
    } > "$root/bin/$tool"
    chmod 755 "$root/bin/$tool"
done

# One chromium revision — the one @playwright/mcp asked for. Two would mean a stale download
# beside the current one, and guessing between them is how a launcher starts the wrong browser.
set -- "$root"/ms-playwright/chromium-*/chrome-linux64/chrome
if [ "$#" -ne 1 ] || [ ! -x "$1" ]; then
    echo "expected exactly one chromium under $root/ms-playwright, found: $*" >&2
    exit 1
fi
printf '#!/bin/sh\nLD_LIBRARY_PATH=%s/browser-libs exec %s "$@"\n' "$root" "$1" > "$root/bin/chromium"
chmod 755 "$root/bin/chromium"
