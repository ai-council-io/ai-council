"""CLI entry for the workspace load run (T13.1.a; executed by T13.1.c).

    uv run python -m tests.load.workspace --project <uuid> --vms 10 --tasks 3 \
        --prometheus-url http://localhost:9090

Prints a JSON summary (per-op latency p50/p95/p99 + throughput + the Prometheus
snapshot). The default PromQL set targets currently-scraped surfaces; the Neo4j
and Temporal queries only resolve after T13.1.b wires those into Prometheus.
"""
from __future__ import annotations

import argparse
import asyncio
import json

from tests.load.workspace.driver import LoadConfig, run_workspace_load, summarize

# Roadmap §13.1 metrics. ``api_gateway_*`` is scraped today; ``neo4j_*`` /
# ``temporal_*`` resolve to null until T13.1.b adds the scrape jobs — the
# harness degrades gracefully (the snapshot value is None).
DEFAULT_PROM_QUERIES: dict[str, str] = {
    "api_gateway_p95_s": (
        "histogram_quantile(0.95, sum(rate("
        "http_request_duration_seconds_bucket{job='api-gateway'}[1m])) by (le))"
    ),
    # NOTE: graph-service does NOT export a grpc_server_handling_seconds
    # histogram (verified live — no grpc_* series in Prometheus), so a
    # graph-service gRPC-p95 query would resolve to null forever. The
    # graph-service latency signal IS the neo4j_query_* histogram below
    # (graph-service is the sole Neo4j gateway), so it is not redundant.
    # Neo4j query p95 — the RED latency graph-service observes around each
    # Neo4j op (T13.1.b; Neo4j Community has no Prometheus endpoint, so this
    # client-observed histogram IS the production query-p95). Per-operation.
    "neo4j_query_p95_s": (
        "histogram_quantile(0.95, sum(rate("
        "neo4j_query_duration_seconds_bucket{job='graph-service'}[5m])) by (le))"
    ),
    # Temporal backlog — schedule-to-start latency p95 (a queue building up
    # shows here). Needs the temporal Prometheus endpoint (T13.1.b). The
    # metric is ``temporal_WORKFLOW_task_schedule_to_start_latency`` on this
    # Temporal version (verified against the live /metrics — the bare
    # ``temporal_task_…`` name does NOT exist and would return null).
    "temporal_wf_schedule_to_start_p95_s": (
        "histogram_quantile(0.95, sum(rate("
        "temporal_workflow_task_schedule_to_start_latency_bucket[5m])) by (le))"
    ),
}


def _parse_args() -> LoadConfig:
    p = argparse.ArgumentParser(prog="workspace-load", description="Workspace load test (roadmap §13.1)")
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--email", default="admin@ai-council.local")
    p.add_argument("--password", default="admin")
    p.add_argument("--project", required=True, help="Project UUID to create tasks in.")
    p.add_argument("--vms", type=int, default=10)
    p.add_argument("--tasks", type=int, default=3, help="Tasks per VM.")
    p.add_argument("--prometheus-url", default="", help="e.g. http://localhost:9090 (optional snapshot).")
    args = p.parse_args()
    return LoadConfig(
        base_url=args.base_url,
        email=args.email,
        password=args.password,
        project_id=args.project,
        n_vms=args.vms,
        tasks_per_vm=args.tasks,
        prometheus_url=args.prometheus_url,
        prometheus_queries=DEFAULT_PROM_QUERIES if args.prometheus_url else {},
    )


def main() -> int:
    cfg = _parse_args()
    report = asyncio.run(run_workspace_load(cfg))
    print(json.dumps(summarize(report), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
