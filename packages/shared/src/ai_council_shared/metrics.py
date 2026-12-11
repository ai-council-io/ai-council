"""Prometheus metrics endpoint and common metric definitions."""

from __future__ import annotations

import logging

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)
from prometheus_client import REGISTRY as DEFAULT_REGISTRY
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Common metrics (shared across services)
# ---------------------------------------------------------------------------

http_requests_total = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "path", "status"],
)

#: Buckets reaching the DECLARED caps, not merely the comfortable range (AF-292).
#:
#: The last finite bucket used to be 10 s while the REST facade carries a 120 s deadline, so a
#: request that came within a second of being cut and one that took eleven seconds landed in
#: the same `+Inf` counter. "The deadline is hurting somebody" was then neither observable nor
#: refutable — it could only be heard from a user.
#:
#: A histogram's buckets are its resolution, and resolution has to reach the number the system
#: promises. The tail values are the caps themselves: 60 s and 120 s are the generic gateway
#: deadlines, 600 s the longest declared budget (a knowledge-bundle import), so crossing one
#: is visible as a bucket rather than inferred from `+Inf`.
_LATENCY_BUCKETS = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0,
    30.0, 60.0, 120.0, 300.0, 600.0,
)

http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "path"],
    buckets=_LATENCY_BUCKETS,
)

grpc_requests_total = Counter(
    "grpc_requests_total",
    "Total gRPC requests",
    ["method", "status"],
)

grpc_request_duration_seconds = Histogram(
    "grpc_request_duration_seconds",
    "gRPC request latency in seconds",
    ["method"],
    # Same reasoning, same caps: `DEFAULT_GRPC_TIMEOUT_S` is 120 s, so a call approaching it
    # must be distinguishable from one that merely took a while.
    buckets=_LATENCY_BUCKETS,
)

# Neo4j query latency (RED / "Duration"), observed by graph-service — the SOLE
# Neo4j gateway (database-per-service), so its measurement IS the Neo4j query
# p95 the system experiences. Timed around the full run+consume of each repo
# operation, so it captures connection-pool wait + network + server execution
# + result streaming — the complete client-observed latency. This is the
# production-correct query-latency signal; it is more complete than Neo4j's
# own server-side execution-time metric (which omits pool/network) and needs
# no Enterprise licence. ``operation`` labels the repository method so a load
# test can see WHICH query class dominates (T13.1.b, roadmap §13.1).
neo4j_query_duration_seconds = Histogram(
    "neo4j_query_duration_seconds",
    "Neo4j query latency in seconds, client-observed by graph-service (full run+consume)",
    ["operation"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)


# ---------------------------------------------------------------------------
# Auth / refresh-token metrics (ADR-028)
# ---------------------------------------------------------------------------
#
# These let oncall distinguish real token-theft signals from race-induced
# false positives.  A spike in ``family_revoked_total{reason="reuse_detected"}``
# without a matching spike in incident reports is the canary that ADR-028's
# idempotency window has stopped catching some real-world replay scenario.

refresh_token_rotated_total = Counter(
    "ai_council_refresh_token_rotated_total",
    "Refresh-token rotation outcomes",
    ["result"],  # ok | replayed | revoked | not_found
)

refresh_token_family_revoked_total = Counter(
    "ai_council_refresh_token_family_revoked_total",
    "Refresh-token family revocations",
    ["reason"],  # reuse_detected | manual_revoke
)

# ADR-041 phase 10.3: permission-denial telemetry. Incremented in authz-service's
# CheckPermission on every DENY (complements the sampled authz_audit forensic
# log — this is the aggregate observability signal). A sustained spike in
# ``reason="lattice_deny"`` for one company is the canary for a mis-configured
# role; ``reason="not_a_member"`` spikes point at stale tokens / removed members.
authz_permission_denied_total = Counter(
    "ai_council_authz_permission_denied_total",
    "Authorization checks that resolved to DENY",
    ["reason"],  # not_a_member | lattice_deny
)


# An MCP tool call that named no session. Since protocol revision 2026-07-28 the
# transport carries no session of its own, so attribution depends entirely on the
# spawner setting ``X-AI-Council-Session-ID`` (ai_council_shared.mcp_config). When
# that stops happening the telemetry does not break loudly — it silently reports
# work nobody did: the header vanished on 2026-08-11 with an SDK upgrade and the
# loss was noticed a week later by a human looking at a page. This is the signal
# that should have said it on day one.
mcp_calls_unattributed_total = Counter(
    "ai_council_mcp_calls_unattributed_total",
    "MCP tool calls recorded with no session — nobody named the run",
    ["tool"],
)


# How much edge history one line of development holds, as of its last
# reconciliation (AM-9.2, ADR-063 point 6). Split open/closed because they answer
# different questions: OPEN is the architecture as it stands and grows with the
# project, CLOSED is the history proper and is the only part a retention window
# can bound. The pair is what makes the boundary reviewable by data rather than
# by memory — the ratio closed/open crossing 1 is the threshold the audit named.
#
# Labelled by project because "the graph is growing" is not actionable without
# knowing whose. Cardinality is bounded by the project roster (tens), not by
# anything a request can invent.
edge_history_versions = Gauge(
    "ai_council_edge_history_versions",
    "Versioned architectural edges held by one line, as of its last reconciliation",
    ["project", "state"],  # state: open | closed
)


def record_edge_history_volume(
    project_id: str, *, open_versions: int, closed_versions: int,
) -> None:
    """Publish one line's history volume. Never raises — a metric is not the work."""
    try:
        edge_history_versions.labels(project=project_id, state="open").set(open_versions)
        edge_history_versions.labels(project=project_id, state="closed").set(closed_versions)
    except Exception:  # noqa: BLE001 — a broken metric must not fail a reconciliation
        logger.debug("could not record edge history volume", exc_info=True)


# ---------------------------------------------------------------------------
# /metrics endpoint
# ---------------------------------------------------------------------------

async def metrics_endpoint(request: Request) -> Response:
    """Serve Prometheus metrics."""
    try:
        # Support multiprocess mode (gunicorn workers)
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    except ValueError:
        # Not in multiprocess mode — use default registry
        registry = DEFAULT_REGISTRY

    body = generate_latest(registry)
    return Response(content=body, media_type=CONTENT_TYPE_LATEST)


def metrics_route() -> Route:
    """Create a Starlette Route for /metrics.

    Usage in FastAPI:
        app.routes.append(metrics_route())
    """
    return Route("/metrics", metrics_endpoint)
