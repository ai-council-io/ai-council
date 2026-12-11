#!/usr/bin/env bash
# Gate leg 16t — tracing: one request is one trace, across the services it crosses.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL
# counters this file increments.
#
# ## What this exists to catch
#
# Until 2026-09-15 no service had ever started tracing: the bootstrap in ai_council_shared had had
# no caller since the initial commit, the production Jaeger held three spans after seven hours of
# traffic, and every test was green, because a service that does not trace behaves exactly like one
# that does. The first question that needed a trace — why a semantic search took 80 s — had none.
#
# So this leg asks what a person asks in Jaeger, on the product's own road:
#
#   mint a trace id, send it as W3C `traceparent` with one semantic search
#     -> GET /api/v1/projects/{id}/semantic-search    api-gateway, then vector-service over gRPC
#     -> poll Jaeger GET /api/traces/<that id>         until spans of two services are in it
#
# The trace id is the leg's own, so nothing else on the stand can satisfy it: a span of that trace
# exists only if the gateway continued the header, and a second service's span only if the gRPC
# hop carried it on.
#
# ## Markers
#
#   tracing[collector-answers]   Jaeger's query API answers — without it nothing below can be asked
#   tracing[request-is-traced]   the request's trace reached Jaeger within the budget
#   tracing[crosses-a-hop]       that trace holds spans of more than one service
#
# ## How to see it red
#
#   services that predate the tracing wiring, or AI_COUNCIL_OTEL_ENABLED=false  -> request-is-traced
#   api-gateway rebuilt, the services behind it not                          -> crosses-a-hop
#   SMOKE_JAEGER_URL pointed at a port nothing serves                        -> collector-answers
#
# ## What it cannot see
#
# A gate aimed at a remote install with no SMOKE_JAEGER_URL: the query port is not something the
# gate can guess, so the leg declares the skip — the condition is configuration, not the subject.
# It does not assert WHICH services a search reaches (graph-service is called only when the vector
# answer carries FQNs), how long any span took, the Temporal hop, or mcp-server's tool spans.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo pipefail`,
# so a non-zero status here would end the whole gate at this line.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# Where Jaeger's query API is. Named explicitly, or the stack's own published port when the gate
# targets this machine; empty when neither holds.
_tracing_jaeger_url() {
  if [ -n "${SMOKE_JAEGER_URL:-}" ]; then
    printf '%s' "${SMOKE_JAEGER_URL%/}"
    return 0
  fi
  case "$BASE" in
    http://localhost|http://localhost:*|http://127.0.0.1|http://127.0.0.1:*)
      printf '%s' "http://localhost:16686" ;;
  esac
  return 0
}

# Whether a body is Jaeger's service listing. Prints yes / no — a 200 alone would also come from a
# UI that answers every path with its index page.
_tracing_lists_services() {
  python3 -c '
import json, sys
try:
    body = json.loads(sys.stdin.read())
except ValueError:
    print("no")
    raise SystemExit(0)
print("yes" if isinstance(body, dict) and isinstance(body.get("data"), list) else "no")
' <<<"$1" 2>/dev/null || echo no
}

# The distinct services holding spans in a Jaeger trace answer, sorted and comma-separated. Empty
# for "trace not found"; `unreadable` for a body that is not a trace answer at all.
_tracing_services_in() {
  python3 -c '
import json, sys
try:
    traces = json.loads(sys.stdin.read()).get("data") or []
except (ValueError, AttributeError):
    print("unreadable")
    raise SystemExit(0)
names = set()
for found in traces:
    processes = found.get("processes") or {}
    for span in found.get("spans") or []:
        name = (processes.get(span.get("processID")) or {}).get("serviceName")
        if name:
            names.add(name)
print(",".join(sorted(names)))
' <<<"$1" 2>/dev/null || echo unreadable
}

tracing_leg() {
  local project_id="$1"
  local jaeger budget
  jaeger=$(_tracing_jaeger_url)
  # Spans leave each process in batches (the SDK flushes every 5 s) and every service flushes on
  # its own clock, so the budget covers several flushes and ingestion, not the request.
  budget="${SMOKE_TRACING_BUDGET:-60}"

  if [ -z "$project_id" ]; then
    warn "tracing leg skipped" "no project was created in this run — tracing was NOT verified"
    return 0
  fi
  if [ -z "$jaeger" ]; then
    warn "tracing leg skipped" \
      "the gate targets $BASE and SMOKE_JAEGER_URL is unset — tracing was NOT verified"
    return 0
  fi

  local listing listing_code
  listing=$(curl -s -w $'\n%{http_code}' --max-time 10 "$jaeger/api/services" || true)
  listing_code="${listing##*$'\n'}"
  if [ "$listing_code" = "200" ] && [ "$(_tracing_lists_services "${listing%$'\n'*}")" = "yes" ]; then
    c green "  PASS  tracing[collector-answers]: Jaeger's query API answers at $jaeger"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  tracing[collector-answers]: $jaeger/api/services answered HTTP ${listing_code:-000}, not a service listing"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tracing[collector-answers]: $jaeger/api/services answered HTTP ${listing_code:-000}"
    return 0
  fi

  local trace_id parent_id
  trace_id=$(python3 -c 'import secrets; print(secrets.token_hex(16))' 2>/dev/null || true)
  parent_id=$(python3 -c 'import secrets; print(secrets.token_hex(8))' 2>/dev/null || true)
  if [ ${#trace_id} -ne 32 ] || [ ${#parent_id} -ne 16 ]; then
    warn "tracing leg skipped" "could not mint a trace id on this host — tracing was NOT verified"
    return 0
  fi

  # Sampled flag 01: the services sample with ParentBased, so a caller's decision is kept even
  # where an operator lowered AI_COUNCIL_OTEL_SAMPLE_RATIO — the leg does not depend on the ratio.
  local search_code
  search_code=$(smoke_curl -s -o /dev/null -w '%{http_code}' \
    -H "traceparent: 00-${trace_id}-${parent_id}-01" \
    "$BASE/api/v1/projects/$project_id/semantic-search?q=smoke+tracing+probe&limit=3" || true)

  local deadline answer jaeger_code="" services=""
  deadline=$(( $(date +%s) + budget ))
  while : ; do
    answer=$(curl -s -w $'\n%{http_code}' --max-time 10 "$jaeger/api/traces/$trace_id" || true)
    jaeger_code="${answer##*$'\n'}"
    services=$(_tracing_services_in "${answer%$'\n'*}")
    case "$services" in *,*) break ;; esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      break
    fi
    sleep 2
  done

  if [ -z "$services" ] || [ "$services" = "unreadable" ]; then
    c red "  FAIL  tracing[request-is-traced]: no span of trace $trace_id reached Jaeger ${budget}s after the request (search: HTTP ${search_code:-000}; Jaeger: HTTP ${jaeger_code:-000})"
    c red "        a service that does not trace looks healthy in every other way — this is where it shows"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - tracing[request-is-traced]: trace $trace_id never reached Jaeger"
    return 0
  fi
  c green "  PASS  tracing[request-is-traced]: trace $trace_id is in Jaeger"
  PASS=$((PASS + 1))

  case "$services" in
    *,*)
      c green "  PASS  tracing[crosses-a-hop]: one request, spans of $services"
      PASS=$((PASS + 1))
      ;;
    *)
      c red "  FAIL  tracing[crosses-a-hop]: trace $trace_id holds spans of $services only — the service behind it started a trace of its own, or none"
      FAIL=$((FAIL + 1))
      ERRORS="${ERRORS}\n  - tracing[crosses-a-hop]: only $services in trace $trace_id"
      ;;
  esac
  return 0
}
