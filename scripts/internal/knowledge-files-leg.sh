#!/usr/bin/env bash
# Gate leg 16zn — Knowledge: files go into the base without the model typing them (ADR-225).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# `store_knowledge_files` takes PATHS; the stdio bridge on the agent's machine (the hook program's
# `council-hooks mcp-bridge`, HK-3.4) reads the files and
# mcp-server assembles the entry. The first live write of ten times the largest file (2026-11-12)
# was cut off by mcp-server's own HTTP transport: the MCP SDK refuses a body over 4 MiB with 413,
# `main()` set no limit of its own, and the bridge read the broken pipe as "could not reach"
# (knowledge/note/55f928e3d55f477e9330ab42e2ec29fc). No unit test crossed that wall. This leg runs
# the bridge FROM THIS TREE against the RUNNING server (knowledge_files_leg.py does the talking),
# three dry runs, nothing written:
#
#   knowledge-files[read-by-the-bridge]  a small file comes back received="checked" with the
#                                        sha256 of its bytes on disk
#   knowledge-files[ten-times-crosses]   HEADROOM x LARGEST_KNOWLEDGE_FILE_BYTES (tests/scale_profile.py)
#                                        crosses the transport and is assembled whole
#   knowledge-files[refused-by-name]     a data file named api_token.txt is refused by the bridge
#
# ## How to see it red
#
#   SMOKE_MCP_URL=http://127.0.0.1:9/mcp           -> all three: the bridge cannot reach a server
#   SMOKE_KNOWLEDGE_FILES_BRIDGE=<a hook program built before the bridge read files (HK-3.4 part 2)>
#                                                  -> all three: the server answers that the bridge
#                                                     forwarded the call without reading the files
#   SMOKE_MCP_URL=<a proxy that hands the server another version of ok.json, digest to match>
#                                                  -> read-by-the-bridge alone; the other two stay green
#                                                     (tests/unit/test_release_gate/
#                                                      test_the_knowledge_files_leg_sees_its_own_defect.py)
#   SMOKE_MCP_URL=<a proxy refusing bodies over 4 MiB, as the SDK's default does>
#                                                  -> ten-times-crosses alone, with the broken pipe of
#                                                     2026-11-12; the other two stay green
# All three were run against the local stand on 2026-11-12.
#
# ## What it cannot see
#
# The walls past mcp-server — gateway, graph-service, Neo4j, the indexer: a dry run never reaches
# them (ADR-225 records the live writes that did). A bridge installed on a developer's machine is
# not this tree's bridge. The bridge names its calls `interactive`, so MCP Live counts these three
# as such.

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "$SCRIPT_DIR/smoke-mcp-lib.sh"
# shellcheck source=scripts/internal/smoke-hooks-lib.sh
source "$SCRIPT_DIR/smoke-hooks-lib.sh"

knowledge_files_leg() {
  local url="" token="" bridge="" work="" verdicts="" marker="" status="" detail="" repo=""

  url="$(smoke_mcp_url)"
  token="${TOKEN:-}"
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "${SMOKE_TOKEN_FILE}" ]; then
    token="$(cat "$SMOKE_TOKEN_FILE" 2>/dev/null || echo "")"
  fi
  if [ -z "$url" ] || [ -z "$token" ] || [ -z "${PROJECT_ID:-}" ]; then
    warn "knowledge files leg skipped" \
      "needs the MCP endpoint (${url:-none}), a token and the gate's project — whether files reach the base through the bridge is UNVERIFIED"
    return 0
  fi

  repo="$(cd "$SCRIPT_DIR/../.." && pwd)"
  bridge="${SMOKE_KNOWLEDGE_FILES_BRIDGE:-$(smoke_hook_program "$repo/scripts/hooks" "$repo")}"
  if [ -z "$bridge" ]; then
    warn "knowledge files leg skipped" \
      "no hook program to run the bridge with (SMOKE_HOOK_PROGRAM, or cargo to build council-hooks/) — whether files reach the base through the bridge is UNVERIFIED"
    return 0
  fi
  work="$(mktemp -d)"
  verdicts="$(python3 "$SCRIPT_DIR/knowledge_files_leg.py" "$bridge" "$url" "$token" "$PROJECT_ID" "$work" "$repo" \
    2>/dev/null || echo "")"
  rm -rf "$work" 2>/dev/null || true

  if [ -z "$verdicts" ]; then
    c red "  FAIL  knowledge-files[read-by-the-bridge]: the driver printed nothing (python3 missing or crashed)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - knowledge-files[read-by-the-bridge]: no verdict from the driver"
    return 0
  fi
  while IFS=$'\t' read -r marker status detail; do
    [ -n "$marker" ] || continue
    if [ "$status" = "PASS" ]; then
      c green "  PASS  $marker: $detail"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  $marker: ${detail:-no detail}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - $marker: ${detail:-no detail}"
    fi
  done <<< "$verdicts"
  return 0
}
