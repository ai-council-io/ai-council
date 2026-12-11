#!/usr/bin/env bash
# Gate leg 16u — a knowledge write lands on the branch of the checkout it was called from.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL counters
# this file increments.
#
# ## What this exists to catch
#
# Measured on production 2026-09-17, read-only:
#
#     mcp_tool_call under <uuid>-resumed-N    32 calls   18 refused "Two different branches"
#     mcp_tool_call under the real uuid       49 calls    0 refused
#
# After 30 minutes of silence the mcp-server's session detector opens a NEW telemetry session named
# `<id>-resumed-N`, and the branch helpers used to ask the gateway about that alias. The hooks report
# under the client's real id, so the lookup missed, fell through to the per-project bucket, found two
# checkouts' readings and refused — while the hook beside the very file being written had measured the
# right branch seconds earlier (ADR-098).
#
# ## Why a leg, when unit tests cover every hop
#
# Every hop has one, and each is driven against a double of its neighbour. What no in-process test can
# reproduce is the whole chain with a REAL clock in it: the hook posting to the real gateway, the real
# detector renaming a real session after a real pause, and the tool's answer coming back through the
# real MCP transport. The production defect lived exactly there — in which id the tool asked about —
# and every unit test was green throughout.
#
# ## What it drives
#
#     two git worktrees (branches differ)
#         -> the real context hook (council-hooks context), through the leg's own mcp-server to the stand's api-gateway
#     an mcp-server of its OWN, from this tree's source, with the detector's idle timeout at 5s
#         -> real MCP calls carrying the headers a session bridge sets
#
# The server is the stand's production image with this checkout's source mounted over it (the same
# mounts `docker-compose.override.yml` uses) and the env of the running mcp-server, so what runs is
# production code and production configuration with two timeouts turned down. A leg that tested the
# image instead would go green on code that is not in the tree.
#
# Skips loudly — never silently — without docker, without the stand's mcp-server to derive from,
# without a token, or without git worktree support.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# Returns 0 ALWAYS. A leg that reports through its exit status takes the rest of the gate down with
# it under `set -euo pipefail` — measured, when leg 16e's first live run ate 16c and the cleanup.
# shellcheck source=scripts/internal/smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

worktree_branch_leg() {
  local tmp="" port="" image="" network="" mcp_url="" repo_root token
  local session_main="" session_side="" tree_main="" tree_side=""
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  # The smoke's access token lives ten minutes and a run takes longer, so `smoke_curl` mints a new
  # one into SMOKE_TOKEN_FILE and `$TOKEN` keeps the dead one. This leg carries the token itself —
  # into the hook's environment and onto the MCP request — so it reads the live one, or it would
  # report its own 401 as the product's answer.
  token="${TOKEN:-}"
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "${SMOKE_TOKEN_FILE}" ]; then
    token="$(cat "$SMOKE_TOKEN_FILE")"
  fi

  if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
    warn "no usable docker — worktree branch leg skipped" \
      "the branch a knowledge write anchors on is UNVERIFIED in this run"
    return 0
  fi
  if [ -z "$token" ] || [ -z "${PROJECT_ID:-}" ]; then
    warn "no token or project for the worktree branch leg" \
      "sections 3 and 11 must have run first; branch anchoring is UNVERIFIED"
    return 0
  fi
  image="$(docker inspect ai-council-mcp-server-1 --format '{{.Config.Image}}' 2>/dev/null || echo "")"
  network="$(docker inspect ai-council-mcp-server-1 \
    --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' 2>/dev/null || echo "")"
  if [ -z "$image" ] || [ -z "$network" ]; then
    warn "the stand's mcp-server is not running" \
      "this leg derives its image, network and env from it; branch anchoring is UNVERIFIED"
    return 0
  fi

  tmp="$(mktemp -d)"
  port="$(python3 -c 'import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()' 2>/dev/null || echo "")"
  if [ -z "$port" ]; then
    warn "could not pick a free port for the leg's mcp-server" "branch anchoring is UNVERIFIED"
    rm -rf "$tmp"
    return 0
  fi
  mcp_url="http://127.0.0.1:$port/mcp"

  _wt_cleanup() {
    docker rm -f smoke-worktree-mcp >/dev/null 2>&1 || true
    # The hooks keep per-session state under their state root; these sessions exist only for this
    # leg, so they go with it. Anything else there belongs to a live agent. The root is asked of the
    # program the hooks ran with, so the sweep cannot aim where they did not write.
    local state=""
    if [ -n "${wt_program:-}" ]; then
      state="$("$wt_program" place state-root 2>/dev/null)" || state=""
    fi
    for session in "$session_main" "$session_side"; do
      if [ -n "$state" ] && [ -n "$session" ]; then rm -rf "${state:?}/${session}" || true; fi
    done
    [ -n "$tmp" ] && rm -rf "$tmp" || true
    return 0
  }

  # ---- the two checkouts, on two branches ----
  local main_dir="$tmp/main" side_dir="$tmp/side"
  local git_common=(-c user.name=smoke -c user.email=smoke@example.test -c commit.gpgsign=false)
  if ! (
    set -e
    git init -q -b stable "$main_dir"
    printf 'main\n' >"$main_dir/a.txt"
    git -C "$main_dir" "${git_common[@]}" add a.txt
    git -C "$main_dir" "${git_common[@]}" commit -q -m init
    git -C "$main_dir" "${git_common[@]}" worktree add -q -b feat/worktree-leg "$side_dir"
    printf 'side\n' >"$side_dir/b.txt"
  ) >"$tmp/git.log" 2>&1; then
    warn "could not build the two worktrees" "$(tail -c 200 "$tmp/git.log")"
    _wt_cleanup
    return 0
  fi

  # ---- the hook package, pointed at the stand ----
  # In the installer's layout: the Read hook runs on the program (HK-3.2), which reads the config
  # beside it — this copy's.
  local hooks="$tmp/ai-council-conventions" wt_program
  cp -r "$repo_root/scripts/hooks/ai-council-conventions" "$hooks"
  wt_program="$(smoke_hook_install_program "$tmp" \
    "$(smoke_hook_program "$repo_root/scripts/hooks/ai-council-conventions" "$repo_root")")"
  if [ -z "$wt_program" ]; then
    c red "  FAIL  worktree-branch: no hook program to run the Read hook with (SMOKE_HOOK_PROGRAM, an install beside the package, or cargo to build council-hooks/)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - worktree-branch: no hook program, so no checkout reported its branch"
  fi
  python3 - "$hooks/config.json" "$BASE" "$PROJECT_ID" <<'PY' || true
import json, sys
path, base, project = sys.argv[1], sys.argv[2], sys.argv[3]
json.dump({"api_url": base, "projects": {"smoke-worktree": project}}, open(path, "w"))
PY

  # The real hook, against the real gateway: only the payload is ours. It renders on mcp-server
  # (HK-1.2), and asks the leg's own one — this tree's source — which forwards the hook's query, the
  # branch reading this leg is about, to the stand's gateway.
  _wt_hook() {  # session, cwd, file -> "" (never fails the script)
    local session="$1" cwd="$2" file="$3"
    printf '{"hook_event_name":"PreToolUse","session_id":"%s","cwd":"%s","tool_name":"Read","tool_input":{"file_path":"%s"}}' \
      "$session" "$cwd" "$file" \
      | env -i HOME="$tmp" PATH="$PATH" \
          CLAUDE_PROJECT_DIR="$cwd" \
          AI_COUNCIL_PROJECT_NAME="smoke-worktree" \
          AI_COUNCIL_API_TOKEN="$token" \
          AI_COUNCIL_URL="$BASE" \
          AI_COUNCIL_MCP_URL="$mcp_url" \
          AI_COUNCIL_TELEMETRY_ENABLED=false \
          GIT_CEILING_DIRECTORIES="$tmp" \
          "${wt_program:-/nonexistent/council-hooks}" --agent claude-code context \
          >/dev/null 2>>"$tmp/hook.log" || true
    return 0
  }

  _wt_tree_id() {  # a checkout -> the identity the hook reports for it, as the program reads it
    "${wt_program:-/nonexistent/council-hooks}" place tree-id "$1" 2>/dev/null || echo ""
  }

  # ---- the leg's own mcp-server: production image, THIS tree's source, detector at 5s ----
  local env_flags=()
  mapfile -t env_flags < <(docker inspect ai-council-mcp-server-1 \
    --format '{{range .Config.Env}}-e
{{.}}
{{end}}' 2>/dev/null | sed '/^$/d')
  docker rm -f smoke-worktree-mcp >/dev/null 2>&1 || true
  if ! docker run -d --name smoke-worktree-mcp --network "$network" \
      -p "127.0.0.1:$port:8080" \
      -v "$repo_root/services/mcp-server/src:/app/services/mcp-server/src:ro" \
      -v "$repo_root/packages/shared/src:/app/packages/shared/src:ro" \
      "${env_flags[@]}" \
      -e AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S=5 \
      -e AI_COUNCIL_MCP_SESSION_SCAN_INTERVAL_S=1 \
      "$image" >/dev/null 2>"$tmp/run.err"; then
    warn "could not start the leg's mcp-server" "$(head -c 200 "$tmp/run.err")"
    _wt_cleanup
    return 0
  fi

  local ready="" waited=0
  while [ "$waited" -lt 60 ]; do
    ready="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/health/ready" 2>/dev/null || echo "")"
    [ "$ready" = "200" ] && break
    sleep 1
    waited=$((waited + 1))
  done
  if [ "$ready" != "200" ]; then
    warn "the leg's mcp-server never answered /health/ready" \
      "$(docker logs smoke-worktree-mcp 2>&1 | tail -c 300)"
    _wt_cleanup
    return 0
  fi

  # The address a store_knowledge receipt names, or "".
  _wt_fqn() {
    printf '%s' "$1" | python3 -c '
import re, sys
match = re.search(r"<knowledge_stored fqn=\"([^\"]+)\"", sys.stdin.read())
print(match.group(1) if match else "")'
  }

  # ---- 4b. The mark is said where the entry is read (HK-D25 rule 8). ----
  #
  # The entry cell 4 wrote unmeasured says so when it is read by its address (`<line_unmeasured`), and
  # `list_knowledge(line_unmeasured=True)` finds it badged [BRANCH NOT MEASURED] — with the tied entry
  # badged [HELD] when cell 4 held it. Red against a server whose readers drop the mark or do not know the
  # filter. `SMOKE_WT_MARK_BREAK=1` asks about cell 2's measured entry instead: the question changes, not
  # the product, and the cell must go red.
  _wt_mark_is_read() {  # receipt of the unmeasured write, receipt of the tied write
    local fqn held_fqn="" read listed
    fqn="$(_wt_fqn "$1")"
    if printf '%s' "$2" | grep -Fq "<held "; then held_fqn="$(_wt_fqn "$2")"; fi
    if [ "${SMOKE_WT_MARK_BREAK:-0}" = 1 ]; then fqn="$(_wt_fqn "$wrote")"; fi
    if [ -z "$fqn" ]; then
      warn "no address in the unmeasured write's receipt" \
        "the mark being said where the entry is read is UNVERIFIED this run"
      return 0
    fi
    read="$(_wt_mcp "" "" "" "get_knowledge" \
      "$(python3 -c "import json; print(json.dumps({'project': '$PROJECT_ID', 'fqn': '$fqn'}))")")"
    if printf '%s' "$read" | grep -Fq "<line_unmeasured "; then
      c green "  PASS  an unmeasured entry read by its address says its writer's branch was not measured"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  an unmeasured entry read by its address does not say its writer's branch was not measured"
      c red "        ${read:0:300}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - get_knowledge of an unmeasured entry carried no <line_unmeasured> mark"
    fi
    listed="$(_wt_mcp "" "" "" "list_knowledge" \
      "$(python3 -c "import json; print(json.dumps({'project': '$PROJECT_ID', 'line_unmeasured': True, 'limit': 0}))")")"
    if printf '%s' "$listed" | grep -Fq "$fqn" \
       && printf '%s' "$listed" | grep -Fq "[BRANCH NOT MEASURED]" \
       && { [ -z "$held_fqn" ] || { printf '%s' "$listed" | grep -Fq "$held_fqn" \
                                     && printf '%s' "$listed" | grep -Fq "[HELD]"; }; }; then
      c green "  PASS  list_knowledge(line_unmeasured) finds the unmeasured entries, badged${held_fqn:+, the held one among them}"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  list_knowledge(line_unmeasured) does not find the unmeasured entries with their badge"
      c red "        ${listed:0:300}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - list_knowledge(line_unmeasured=True) did not find the unmeasured set, badged"
    fi
  }

  # ---- 4c. A held entry is released by the same title written from a measured branch (HK-D25). ----
  #
  # The tied entry cell 4 held is written again, by its title, from the side checkout's session — whose
  # branch IS measured. The system resolves the hold: the same entry (no second one beside it) is placed
  # on `feat/worktree-leg` and released — the receipt says `<hold_released`, and read by its address it is
  # no longer `<held`. Red against a server that writes a second entry beside the held one, or writes over it
  # and keeps it held. `SMOKE_WT_RELEASE_BREAK=1` writes it again with no session and no tree instead: the
  # question changes, not the product, and the cell must go red.
  _wt_held_is_released() {  # receipt of the tied write, its title
    local held_fqn again read session="$session_side" tree="$tree_side" source="hook"
    held_fqn="$(_wt_fqn "$1")"
    if [ "${SMOKE_WT_RELEASE_BREAK:-0}" = 1 ]; then session=""; tree=""; source=""; fi
    again="$(_wt_mcp "$session" "$tree" "$source" "store_knowledge" \
      "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'type': 'note', 'title': '$2',
                  'affected_patterns': ['${SMOKE_WT_TIED_PATTERN:-inventory/models.py}'],
                  'content': 'Written again from the side checkout, whose branch is measured.'}))")")"
    read="$(_wt_mcp "" "" "" "get_knowledge" \
      "$(python3 -c "import json; print(json.dumps({'project': '$PROJECT_ID', 'fqn': '$held_fqn'}))")")"
    if [ "$(_wt_fqn "$again")" = "$held_fqn" ] \
       && printf '%s' "$again" | grep -Fq '<hold_released ' \
       && printf '%s' "$again" | grep -Fq 'to="feat/worktree-leg"' \
       && ! printf '%s' "$read" | grep -Fq "<held "; then
      c green "  PASS  a held entry written again from a measured branch lands on it and is released"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  a held entry written again from a measured branch was not placed there and released"
      c red "        ${again:0:300}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - a held entry rewritten by title from a measured branch stayed held or was doubled"
    fi
  }

  # One MCP call, with the headers a session bridge sets. Prints the tool's text, or "" on failure.
  _wt_mcp() {  # session, tree, source, tool, json-arguments
    python3 - "$mcp_url" "$token" "$1" "$2" "$3" "$4" "$5" <<'PY' 2>>"$tmp/mcp.log" || echo ""
import json, sys, urllib.error, urllib.request

url, token, session, tree, source, tool, arguments = sys.argv[1:8]
headers = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "mcp-protocol-version": "2026-07-28",
    # The 2026-07-28 transport carries the method and the tool in headers as well, and the server
    # refuses a request whose headers and body disagree.
    "mcp-method": "tools/call",
    "mcp-name": tool,
    "Authorization": f"Bearer {token}",
    # The release gate's own traffic (ai_council_shared.mcp_config.RUN_KIND_HEADER).
    "X-AI-Council-Run-Kind": "smoke",
}
if session:
    headers["X-AI-Council-Session-ID"] = session
if tree:
    headers["X-AI-Council-Tree"] = tree
if source:
    headers["X-AI-Council-Session-Source"] = source
body = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
    "params": {"name": tool, "arguments": json.loads(arguments), "_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }},
}).encode()
request = urllib.request.Request(url, data=body, headers=headers)  # noqa: S310
try:
    with urllib.request.urlopen(request, timeout=120) as answer:  # noqa: S310
        raw = answer.read().decode()
        content_type = answer.headers.get("content-type", "")
except urllib.error.HTTPError as exc:
    print(f"HTTP {exc.code}: {exc.read().decode()[:200]}")
    raise SystemExit(0) from None
if content_type.startswith("text/event-stream"):
    raw = next((line[5:].strip() for line in raw.splitlines() if line.startswith("data:")), "{}")
payload = json.loads(raw)
content = payload.get("result", {}).get("content") or []
print(content[0]["text"] if content else json.dumps(payload)[:400])
PY
    return 0
  }

  session_main="smoke-wt-main-$$-$(date +%s)"
  session_side="smoke-wt-side-$$-$(date +%s)"
  tree_main="$(_wt_tree_id "$main_dir")"
  tree_side="$(_wt_tree_id "$side_dir")"
  if [ -z "$tree_main" ] || [ -z "$tree_side" ] || [ "$tree_main" = "$tree_side" ]; then
    warn "the two worktrees do not have two identities" \
      "main='$tree_main' side='$tree_side'; branch anchoring is UNVERIFIED"
    _wt_cleanup
    return 0
  fi

  # Both checkouts report, so the project's bucket holds two branches — the production shape.
  _wt_hook "$session_main" "$main_dir" "$main_dir/a.txt"
  _wt_hook "$session_side" "$side_dir" "$side_dir/b.txt"

  # The pause is the whole point: the detector must rename this session before the write. The call
  # before it makes the session known to the detector; the call after it is what gets the alias.
  _wt_mcp "$session_side" "$tree_side" "hook" "list_projects" '{}' >/dev/null
  sleep 8
  _wt_mcp "$session_side" "$tree_side" "hook" "list_projects" '{}' >/dev/null

  # ---- 1. The detector DID rename — otherwise the cell below tests nothing. ----
  #
  # A positive control, not decoration: with no rename the old code would have found the branch too,
  # and a green result would say nothing about the defect this leg exists for.
  local renamed="" tries=0
  while [ "$tries" -lt 10 ]; do
    renamed="$(smoke_curl -s "$BASE/api/v1/telemetry/sessions?page_size=200" 2>/dev/null \
      | python3 -c "
import json, sys
try:
    rows = json.load(sys.stdin).get('sessions') or []
except Exception:
    rows = []
print(sum(1 for r in rows if str(r.get('session_id', '')).startswith('$session_side-resumed')))
" 2>/dev/null || echo 0)"
    [ "${renamed:-0}" != "0" ] && break
    sleep 2
    tries=$((tries + 1))
  done
  if [ "${renamed:-0}" != "0" ]; then
    c green "  PASS  the session detector renamed the idle session (the production condition)"
    PASS=$((PASS + 1))
  else
    warn "the session was never renamed by the detector" \
      "the write below would pass on the OLD code too, so it proves nothing this run"
  fi

  # ---- 2. A write after the pause anchors on ITS OWN checkout's branch. ----
  local wrote
  wrote="$(_wt_mcp "$session_side" "$tree_side" "hook" "store_knowledge" \
    "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'type': 'note',
                  'title': 'smoke worktree branch anchor $session_side',
                  'content': 'Written by the e2e gate to check which branch a write anchors on.'}))")")"
  if printf '%s' "$wrote" | grep -Fq 'branch="feat/worktree-leg"'; then
    c green "  PASS  a write after the idle pause anchors on its own checkout's branch"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  the write did not anchor on the calling checkout's branch"
    c red "        ${wrote:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - a knowledge write from a worktree lands on the wrong branch (or is refused)"
  fi

  # ---- 3. Reading a file of the OTHER checkout does not move this session's branch. ----
  _wt_hook "$session_side" "$side_dir" "$main_dir/a.txt"
  local after_sibling
  after_sibling="$(_wt_mcp "$session_side" "$tree_side" "hook" "store_knowledge" \
    "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'type': 'note',
                  'title': 'smoke worktree sibling read $session_side',
                  'content': 'Written after reading a file of the neighbouring checkout.'}))")")"
  if printf '%s' "$after_sibling" | grep -Fq 'branch="feat/worktree-leg"'; then
    c green "  PASS  reading the neighbouring checkout's file did not move this session's branch"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a file read in ANOTHER checkout moved this session's branch"
    c red "        ${after_sibling:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - a sibling checkout's reading overwrote the session's branch"
  fi

  # ---- 4. A caller that names neither session nor tree: written, never on a guessed branch (HK-D25). ----
  #
  # The same two readings, asked WITHOUT identity. This is the instrument's proof that cells 2 and 3
  # can fail: identical data, one caller identified and one not. Until HK-D25 the write was refused
  # ("Branch unknown", both branches named); now it is written — as knowledge of the project, marked
  # `branch_not_measured`, on neither reading — and, since this person's checkouts DO report on the
  # project, held when it turns out tied to code. Red against a server that still refuses, or that
  # takes the per-person bucket's reading as the writer's branch.
  #
  # The tied write binds the fixture's `inventory/models.py`; `SMOKE_WT_TIED_PATTERN` names other code
  # when the leg is driven alone against another project.
  #
  # The project's own graph decides the shape: with NO branch in the graph reads are not filtered,
  # so the write proceeds unmarked (`_project_has_branches`). The cell says which shape it took.
  local branch_count anonymous tied
  branch_count="$(smoke_curl -s "$BASE/api/v1/projects/$PROJECT_ID/branches" 2>/dev/null \
    | python3 -c "
import json, sys
try:
    print(len(json.load(sys.stdin).get('branches') or []))
except Exception:
    print(-1)
" 2>/dev/null || echo -1)"
  anonymous="$(_wt_mcp "" "" "" "store_knowledge" \
    "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'type': 'note', 'title': 'smoke worktree anonymous $$',
                  'affected_patterns': [],
                  'content': 'The caller names no session and no tree: the branch must not be guessed.'}))")")"
  if printf '%s' "$anonymous" | grep -Fq "Branch unknown" \
     || printf '%s' "$anonymous" | grep -Fq 'branch_derived branch=' \
     || ! printf '%s' "$anonymous" | grep -Fq "knowledge_stored"; then
    c red "  FAIL  an unidentified caller's entry was refused or placed on a guessed branch"
    c red "        ${anonymous:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - a write with no session and no tree was refused or answered by a guess"
  elif [ "${branch_count:-0}" -gt 0 ]; then
    if printf '%s' "$anonymous" | grep -Fq "<branch_not_measured " \
       && ! printf '%s' "$anonymous" | grep -Fq "<held "; then
      c green "  PASS  an unidentified caller's entry is written as the project's, marked, not held"
      PASS=$((PASS + 1))
    else
      c red "  FAIL  an unidentified caller's entry tied to nothing is not marked, or was held"
      c red "        ${anonymous:0:300}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - an unmeasured entry tied to no code was not written as the project's, marked"
    fi
    tied="$(_wt_mcp "" "" "" "store_knowledge" \
      "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'type': 'note', 'title': 'smoke worktree anonymous tied $$',
                  'affected_patterns': ['${SMOKE_WT_TIED_PATTERN:-inventory/models.py}'],
                  'content': 'Written with no session and no tree, about code of the fixture.'}))")")"
    if printf '%s' "$tied" | grep -Fq 'linked_count="0"'; then
      warn "the fixture's code was not bound by the pattern" \
        "an unmeasured entry tied to code being HELD is UNVERIFIED this run"
    elif printf '%s' "$tied" | grep -Fq "<held "; then
      c green "  PASS  an unidentified caller's entry tied to code is held, not placed on a reading"
      PASS=$((PASS + 1))
      # 4d. The hold keeps the branches this person's checkouts reported on — the lines the knowledge review
      # checks it on after the default line (HK-D25, second amendment). The receipt prints what the SERVER
      # stored, so a server that drops them is red here.
      if printf '%s' "$tied" | grep -Eq 'author_lines="[^"]*feat/worktree-leg'; then
        c green "  PASS  the held entry keeps the branches its writer's checkouts reported on"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  the held entry does not keep the branches its writer's checkouts reported on"
        c red "        ${tied:0:300}"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - a hold by HK-D25's table lost the writer's measured lines the review needs"
      fi
    else
      c red "  FAIL  an unidentified caller's entry tied to code was not held"
      c red "        ${tied:0:300}"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - an unmeasured entry tied to code, from a person who codes elsewhere, was not held"
    fi
    _wt_mark_is_read "$anonymous" "$tied"
    if printf '%s' "$tied" | grep -Fq "<held "; then
      _wt_held_is_released "$tied" "smoke worktree anonymous tied $$"
    fi
  elif [ "${branch_count:-0}" -eq 0 ]; then
    c green "  PASS  an unidentified caller's entry is written and derived no branch (project has none)"
    PASS=$((PASS + 1))
  else
    warn "could not read this project's branches" \
      "the unidentified-caller cell could not choose its shape; it is UNVERIFIED this run"
  fi

  # ---- 5. A misfiled entry is moved onto the calling checkout's branch (ADR-116). ----
  #
  # The entry cell 2 wrote sits on the side checkout's branch. Asked from the MAIN checkout, the move
  # measures `stable` and must put the entry there, off `feat/worktree-leg`. Same shape choice as
  # cell 4, read from the project's own graph: with no branch in it there is nowhere else to put an
  # entry, and the move must SAY so and change nothing — never report a move that did not happen.
  #
  # Seen red 2026-09-21, in the no-branch shape, with the tool's own check switched off
  # (`if not resolution.anchors:` -> `if False:` in `knowledge_tool._move_refusal`): the tool sent
  # the gateway an EMPTY anchor list, and the red line printed the gateway's schema refusal
  # (`422 too_short`, `'input': []`). That `input: []` is the evidence the mutation reached the tool's
  # check instead of tripping a guard beside it, and the gateway's refusal still reads as red here on
  # purpose: it names a schema field, not where the entry could go.
  #
  # What this cell has NOT covered: the moving shape. Both runs of 2026-09-21 met a smoke project
  # with no branch in its graph — the fixture is a local project without `.git`, so no branch sync
  # ever fills one. The move itself is pinned against real Neo4j by
  # tests/integration/test_moving_knowledge_between_branches.py and was checked live on the stand's
  # own project (ADR-116).
  local moved_fqn="" moved=""
  moved_fqn="$(printf '%s' "$wrote" | python3 -c '
import re, sys
match = re.search(r"<knowledge_stored fqn=\"([^\"]+)\"", sys.stdin.read())
print(match.group(1) if match else "")' 2>/dev/null || echo "")"
  if [ -z "$moved_fqn" ]; then
    warn "cell 2 printed no entry to move" "moving a misfiled entry is UNVERIFIED this run"
  else
    _wt_hook "$session_main" "$main_dir" "$main_dir/a.txt"
    moved="$(_wt_mcp "$session_main" "$tree_main" "hook" "update_knowledge" \
      "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'fqn': '$moved_fqn', 'move_to_current_branch': True}))")")"
    if [ "${branch_count:-0}" -gt 0 ]; then
      # Bash matching, not `printf | grep -q`: under pipefail that pipe can read a match as a
      # miss (grep exits first, the writer takes EPIPE) — measured in this repository.
      if [[ "$moved" == *'<branch_moved'* && "$moved" == *'from="feat/worktree-leg"'* \
            && "$moved" == *'to="stable"'* ]]; then
        c green "  PASS  a misfiled entry moves onto the calling checkout's branch, off the other"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  moving the entry did not land it on the calling checkout's branch"
        c red "        ${moved:0:300}"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - update_knowledge(move_to_current_branch) did not move a misfiled entry"
      fi
    elif [ "${branch_count:-0}" -eq 0 ]; then
      if [[ "$moved" == *"Nothing to move the entry to"* && "$moved" == *"Nothing was changed"* \
            && "$moved" != *'<branch_moved'* ]]; then
        c green "  PASS  a move on a project with no branches says there is nowhere to go, and moves nothing"
        PASS=$((PASS + 1))
      else
        c red "  FAIL  a move on a project with no branches did not refuse honestly"
        c red "        ${moved:0:300}"
        FAIL=$((FAIL + 1))
        ERRORS="${ERRORS}\n  - update_knowledge(move_to_current_branch) claimed a move with nowhere to go"
      fi
    else
      warn "could not read this project's branches" \
        "the move cell could not choose its shape; moving a misfiled entry is UNVERIFIED this run"
    fi
  fi

  # ---- 6. Parameters glued into one string are refused before anything runs (ADR-135). ----
  #
  # Production, 2026-09-22: four of the five agent reports on System Health carried
  # `</could_not> <parameter name="worked_around">…` INSIDE `could_not` — the model closed a
  # parameter with its own name and wrote the next one within it, the server stored that as
  # text, and the fields after it arrived empty. `strict_arguments` now refuses such a call before
  # any tool body runs. Asked through a READ tool on purpose: if the refusal were gone, a write
  # tool would leave a glued record on the stand.
  #
  # The second call is the control that makes the first mean something: a value that merely ENDS
  # in its own closing tag is answered, with the tag cut. Without it, a validator that refused
  # every value containing markup would pass the first half.
  #
  # Seen red 2026-09-23, reproduced outside the gate: this leg's own mcp-server image and the same
  # two calls, with a COPY of the source mounted instead of the tree. With the glued check disabled
  # (`found = None`) the first call answered a listing; with a check that refused any closing tag
  # the second call was refused. The unmutated copy refused the first and answered the second.
  local glued="" tailed=""
  glued="$(_wt_mcp "$session_main" "$tree_main" "hook" "list_knowledge" \
    "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'limit': 1,
                  'name_match': 'smoke</name_match>\n<parameter name=\"tags\">glued'}))")")"
  if [[ "$glued" == *"glued into one string"* && "$glued" == *"Nothing was saved"* ]]; then
    c green "  PASS  a call whose parameters were glued into one string is refused, and says so"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a call with glued parameters was not refused"
    c red "        ${glued:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - a tool call whose parameters were glued into one string was taken as written"
  fi
  tailed="$(_wt_mcp "$session_main" "$tree_main" "hook" "list_knowledge" \
    "$(python3 -c "
import json
print(json.dumps({'project': '$PROJECT_ID', 'limit': 1, 'name_match': 'smoke</name_match>'}))")")"
  if [[ "$tailed" == *"<knowledge"* && "$tailed" != *"glued into one string"* ]]; then
    c green "  PASS  a value ending in its own closing tag is answered, not refused"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a value ending in its own closing tag was refused or not answered"
    c red "        ${tailed:0:300}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - the glued-parameter check refused a call it should only have trimmed"
  fi

  _wt_cleanup
  return 0
}
