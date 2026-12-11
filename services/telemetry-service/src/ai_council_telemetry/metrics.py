"""Prometheus metrics for telemetry-service itself.

These are *self-monitoring* metrics — the telemetry-service emitting data
about its own ingest health. The metrics it collects *about* MCP tool
calls on behalf of mcp-server live in ``packages/shared/telemetry/`` and
are exposed by mcp-server, not here.

Dead-man switch: ``last_ingest_timestamp`` is a gauge updated on every
successful write. A Prometheus alert in phase 0.B fires when
``time() - last_ingest_timestamp > 300`` while there are active MCP
sessions — a process that's alive but silently failing writes.
"""
from __future__ import annotations

import time

from prometheus_client import Counter, Gauge, Histogram

# ---- Ingest path (hot) ----------------------------------------------------

ingest_lag_seconds = Histogram(
    "ai_council_telemetry_ingest_lag_seconds",
    "Delta between event started_at/occurred_at and server-side receive time.",
    ["kind"],  # mcp_tool_call / client_hook_event / session_boundary / outcome
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
)

db_query_duration_seconds = Histogram(
    "ai_council_telemetry_db_query_duration_seconds",
    "Duration of write-path database operations.",
    ["operation"],  # insert_mcp_tool_calls / upsert_session / insert_hook / ...
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5),
)

ingest_errors_total = Counter(
    "ai_council_telemetry_ingest_errors_total",
    "Number of ingest operations that failed after all retries.",
    ["operation"],
)

ingest_accepted_events_total = Counter(
    "ai_council_telemetry_ingest_accepted_events_total",
    "Number of events accepted and persisted, per kind.",
    ["kind"],
)

ingest_rejected_events_total = Counter(
    "ai_council_telemetry_ingest_rejected_events_total",
    "Number of events rejected at validation, per kind and reason.",
    ["kind", "reason"],
)

# Payload keys stripped from a client hook event because the allowlist does not
# declare them, per event type. This is where the SCALE of a client/server version
# skew lives now: the log line that used to carry it is deduplicated (AF-113), and a
# line printed on every Read is a line people stop reading — the same way `debug` hid
# an unfixed enum map in AM-2.3.c.
ingest_dropped_payload_keys_total = Counter(
    "ai_council_telemetry_ingest_dropped_payload_keys_total",
    "Client hook-event payload keys dropped for not being allowlisted.",
    ["event_type"],
)

# ---- Dead-man switch ------------------------------------------------------

_last_ingest_timestamp = Gauge(
    "ai_council_telemetry_last_ingest_timestamp",
    "Unix timestamp of the most recent successful ingest write.",
)
# Initialise so the alert expression is defined on first scrape.
_last_ingest_timestamp.set(time.time())


def mark_successful_ingest() -> None:
    """Update the dead-man gauge — call after every successful commit."""
    _last_ingest_timestamp.set(time.time())
