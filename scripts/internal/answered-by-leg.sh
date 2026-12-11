# shellcheck shell=bash
# Smoke leg 16zc (ADR-166): the host worker reads who ANSWERED from the gateway's own word.
#
# A review is signed by the model the project chose; the host worker asks for it with
# `claude --model <id>`. On an installation whose CLI talks to its own gateway
# (ANTHROPIC_BASE_URL), the gateway may run another model under that id — and the only place
# its own word appears is `message.model` of the stream's `assistant` events. `init.model` and
# `result.modelUsage` merely echo the request (measured on claude 2.1.281). So the one property
# that keeps the provenance check alive is: the worker reports the model the ENDPOINT named.
#
# The live review leg (16y, `line-answered-by-the-project-model`) cannot see that property:
# on Anthropic's API the endpoint names exactly the model asked for, so a worker that read the
# request's echo would pass there too. This leg is the input where the broken reader answers
# differently. It runs the real `claude` through the worker's own `agent_runner.run_agent`
# (scripts/internal/answered-by/ask_like_the_worker.py) against the recording stand-in of 16zb,
# twice:
#
#   answered-by[names-the-gateways-model]        the stand-in answers as qwen3-coder-plus while
#                                                claude-sonnet-5 was asked for; the worker must
#                                                report qwen3-coder-plus
#   answered-by[agrees-when-the-gateway-agrees]  the stand-in answers as claude-sonnet-5; the
#                                                worker must report exactly that — the control
#                                                that a reader returning the stand-in's name
#                                                whatever it is could not pass both
#
# Needs no stack, no credential and no network: the client runs in a HOME of its own against the
# local stand-in with a dummy key. Skips LOUDLY without a `claude` binary. Seen red offline:
# tests/unit/test_release_gate/test_the_answered_by_leg_reads_the_gateways_word.py drives a client
# that echoes the request into `message.model`, and the first marker fails.

_ANSWERED_BY_ASKED="claude-sonnet-5"
_ANSWERED_BY_OTHER="qwen3-coder-plus"

# The binary the leg drives: SMOKE_CLAUDE_BIN when set, else whatever `claude` resolves to.
_answered_by_bin() {
  if [ -n "${SMOKE_CLAUDE_BIN:-}" ]; then
    printf '%s' "$SMOKE_CLAUDE_BIN"
    return 0
  fi
  command -v claude 2>/dev/null || true
}

# One run: the stand-in answers as $3; the worker's runner asks for $_ANSWERED_BY_ASKED.
# Writes $1/answer.json (or leaves it absent, with the cause in $1/ask.log). Never fails.
_answered_by_drive() {
  local dir="$1" bin="$2" answering="$3" repo_root="$4" stand_in pid port="" rc=0
  stand_in="$repo_root/scripts/internal/client-cap/fake_messages_api.py"
  mkdir -p "$dir/home"
  python3 "$stand_in" "$dir/requests.jsonl" "$dir/port" answered-by-unused "$answering" \
    >"$dir/stand-in.log" 2>&1 &
  pid=$!
  for _ in $(seq 100); do
    [ -s "$dir/port" ] && break
    sleep 0.1
  done
  port="$(cat "$dir/port" 2>/dev/null || true)"
  if [ -z "$port" ]; then
    printf 'the recording stand-in did not start: %s' "$(head -c 200 "$dir/stand-in.log" 2>/dev/null)" \
      >"$dir/ask.log"
    kill "$pid" 2>/dev/null || true
    return 0
  fi
  # One command in the subshell and its status is the subshell's: nothing here leans on `set -e`.
  ( cd "$repo_root" && env \
      -u ANTHROPIC_AUTH_TOKEN -u CLAUDE_CODE_OAUTH_TOKEN -u CLAUDE_CONFIG_DIR \
      -u ANTHROPIC_MODEL -u ANTHROPIC_DEFAULT_SONNET_MODEL -u ANTHROPIC_CUSTOM_HEADERS \
      -u CLAUDE_CODE_USE_BEDROCK -u CLAUDE_CODE_USE_VERTEX -u CLAUDE_CODE_USE_FOUNDRY \
      HOME="$dir/home" \
      ANTHROPIC_API_KEY="sk-ant-api03-smoke-answered-by-not-a-key" \
      ANTHROPIC_BASE_URL="http://127.0.0.1:$port" \
      CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 \
      timeout "${SMOKE_ANSWERED_BY_TIMEOUT:-180}" \
      uv run --no-sync python scripts/internal/answered-by/ask_like_the_worker.py \
        "$bin" "$_ANSWERED_BY_ASKED" "$dir/answer.json" \
      </dev/null >"$dir/ask.log" 2>&1 ) || rc=$?
  echo "$rc" >"$dir/rc"
  kill "$pid" 2>/dev/null || true
  wait "$pid" 2>/dev/null || true
  return 0
}

# Prints and counts one marker. $1 run dir, $2 the model the worker must report, $3 marker.
_answered_by_mark() {
  local dir="$1" want="$2" marker="$3" said=""
  if [ ! -s "$dir/answer.json" ]; then
    c red "  FAIL  $marker: the worker's runner wrote no answer (exit $(cat "$dir/rc" 2>/dev/null || echo '?')): $(tail -c 300 "$dir/ask.log" 2>/dev/null)"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - $marker: the worker's runner wrote no answer"
    return 0
  fi
  said="$(python3 -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1])).get("answered_by")))' \
    "$dir/answer.json" 2>/dev/null || true)"
  if [ "$said" = "[\"$want\"]" ]; then
    c green "  PASS  $marker: asked for $_ANSWERED_BY_ASKED, the endpoint named $want, the worker reported $said"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  $marker: asked for $_ANSWERED_BY_ASKED, the endpoint named $want, the worker reported ${said:-nothing}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - $marker: the worker reported ${said:-nothing}, the endpoint named $want"
  fi
  return 0
}

answered_by_leg() {
  local bin repo_root work=""
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  bin="$(_answered_by_bin)"
  if [ -z "$bin" ] || ! command -v "$bin" >/dev/null 2>&1; then
    warn "no \`claude\` binary — answered-by leg skipped" \
      "whether the worker reports the model the ENDPOINT named, rather than the one it asked for, is UNVERIFIED in this run${SMOKE_CLAUDE_BIN:+ (SMOKE_CLAUDE_BIN=$SMOKE_CLAUDE_BIN)}"
    return 0
  fi
  work="$(mktemp -d)"
  mkdir -p "$work/other" "$work/agrees"
  _answered_by_drive "$work/other" "$bin" "$_ANSWERED_BY_OTHER" "$repo_root"
  _answered_by_drive "$work/agrees" "$bin" "$_ANSWERED_BY_ASKED" "$repo_root"
  _answered_by_mark "$work/other" "$_ANSWERED_BY_OTHER" "answered-by[names-the-gateways-model]"
  _answered_by_mark "$work/agrees" "$_ANSWERED_BY_ASKED" "answered-by[agrees-when-the-gateway-agrees]"
  rm -rf "$work" 2>/dev/null || true
  return 0
}
