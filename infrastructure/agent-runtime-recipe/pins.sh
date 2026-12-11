# What recipe.sh fetches, pinned: one place for every version and checksum the agent runtime
# is built from, whether the build runs in the host-runtime image or on a developer VM.
# The vendor tools the agent runs (Playwright MCP, codex, gemini) are pinned by
# tools/package.json and its lock, beside this file.
#
# Each sha256 is the one the project publishes for that release: uv's <asset>.sha256 on GitHub,
# jq's sha256sum.txt, Node's SHASUMS256.txt. A new version takes its new checksum in the same
# edit, or the recipe refuses the download.
# shellcheck shell=bash disable=SC2034

UV_VERSION=0.7.22
UV_SHA256=0508e73f28fa4024c76c4e0a5e347fea6aeb4bead0234618e6cfb76804237259

# The interpreter uv installs (a python-build-standalone build; the uv version above fixes
# which patch release "3.11" resolves to).
PYTHON_VERSION=3.11

JQ_VERSION=1.7.1
JQ_SHA256=5942c9b0934e510ee61eb3e30273f1b3fe2590df93933a93d7c58b81d19c8ff5

NODE_VERSION=24.22.2
NODE_SHA256=48cc0e21e048790e54c0cf5749c2725005313d652651c40b7a21feb9697aaf75

# Claude Code ships through its own installer, which resolves a channel or an exact version.
# The caller may name one in CLAUDE_CODE_VERSION; this is what is taken otherwise.
CLAUDE_CODE_DEFAULT_VERSION=stable
