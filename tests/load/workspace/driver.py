"""Workspace load-test driver (T13.1.a, roadmap §13.1).

Drives the Council-side load of "10 VMs × 3 tasks": log in, enrol ``n_vms``
developer VMs via ``POST /api/v1/vms``, create ``tasks_per_vm`` tasks against
each via ``POST /api/v1/tasks``, and measure the operator-facing API latency
(login / enrol / create-task) plus an optional Prometheus snapshot.

It hits the api-gateway REST surface only — exactly the path a real VM fleet's
operator drives — so the measured latency is what a fleet would experience.
Task creation does NOT need a live agent on the VM: the workflow starts and
the Council-side work (state writes, Temporal workflow start, graph reads) is
what generates the measured load; a task simply stalls at CloneRepo without a
real agent, which is fine for the API/orchestration metrics roadmap §13.1 asks
for.

This module is the hermetic, unit-tested harness. Provisioning real VMs (or N
council-agent processes) and running it against the live stack + the bottleneck
analysis is T13.1.c; wiring Neo4j/Temporal into Prometheus so their p95/queue
metrics are scrapeable is T13.1.b.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

import httpx


class LoadError(RuntimeError):
    """A precondition for the run could not be met (e.g. login failed)."""


@dataclass(frozen=True, slots=True)
class LoadConfig:
    """Inputs for a workspace load run. All have safe local-dev defaults."""

    base_url: str = "http://localhost:8000"
    email: str = "admin@ai-council.local"
    password: str = "admin"
    project_id: str = ""
    n_vms: int = 10
    tasks_per_vm: int = 3
    branch_prefix: str = "load/t13-1"
    expires_days: int = 1
    # Optional end-of-run Prometheus snapshot: {label: PromQL}. Empty → skipped.
    # Neo4j-p95 / Temporal-queue-depth queries become meaningful after T13.1.b.
    prometheus_url: str = ""
    prometheus_queries: dict[str, str] = field(default_factory=dict)
    request_timeout_s: float = 30.0


@dataclass(slots=True)
class Sample:
    """One timed request outcome."""

    op: str
    latency_ms: float
    ok: bool
    status: int


@dataclass(slots=True)
class LoadReport:
    samples: list[Sample] = field(default_factory=list)
    vm_ids: list[str] = field(default_factory=list)
    task_ids: list[str] = field(default_factory=list)
    prometheus: dict[str, float | None] = field(default_factory=dict)
    started_at: float = 0.0
    finished_at: float = 0.0

    @property
    def wall_seconds(self) -> float:
        return max(0.0, self.finished_at - self.started_at)


def percentile(values: Sequence[float], p: float) -> float:
    """Linear-interpolated percentile (``p`` in [0, 1]); 0.0 for an empty set."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * p
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


async def _timed(
    op: str, call: Callable[[], Awaitable[httpx.Response]],
) -> tuple[Sample, httpx.Response | None]:
    """Time one request; a transport error becomes an ``ok=False`` sample."""
    start = time.perf_counter()
    try:
        resp = await call()
    except httpx.HTTPError:
        elapsed = (time.perf_counter() - start) * 1000.0
        return Sample(op=op, latency_ms=elapsed, ok=False, status=0), None
    elapsed = (time.perf_counter() - start) * 1000.0
    return Sample(op=op, latency_ms=elapsed, ok=resp.is_success, status=resp.status_code), resp


async def login(client: httpx.AsyncClient, cfg: LoadConfig) -> tuple[Sample, str | None]:
    sample, resp = await _timed(
        "login",
        lambda: client.post(
            "/api/v1/auth/login", json={"email": cfg.email, "password": cfg.password},
        ),
    )
    token: str | None = None
    if resp is not None and resp.is_success:
        token = resp.json().get("access_token") or None
    return sample, token


async def enrol_vm(
    client: httpx.AsyncClient, cfg: LoadConfig, name: str,
) -> tuple[Sample, str | None]:
    sample, resp = await _timed(
        "enrol_vm",
        lambda: client.post(
            "/api/v1/vms",
            json={"name": name, "scopes": ["exec"], "expires_days": cfg.expires_days},
        ),
    )
    vm_id: str | None = None
    if resp is not None and resp.is_success:
        vm_id = resp.json().get("vm", {}).get("id") or None
    return sample, vm_id


async def create_task(
    client: httpx.AsyncClient, cfg: LoadConfig, vm_id: str, branch: str,
) -> tuple[Sample, str | None]:
    sample, resp = await _timed(
        "create_task",
        lambda: client.post(
            "/api/v1/tasks",
            json={
                "project_id": cfg.project_id,
                "vm_id": vm_id,
                "branch": branch,
                "backend_config": {},
            },
        ),
    )
    task_id: str | None = None
    if resp is not None and resp.is_success:
        # POST /api/v1/tasks → CreateTaskResponse {"task": {"id", ...},
        # "workflow_id"}. The id is nested under "task" (symmetric to
        # enrol_vm's "vm" envelope) — a bare ``.get("id")`` silently yields
        # None and undercounts every created task to zero.
        task_id = resp.json().get("task", {}).get("id") or None
    return sample, task_id


async def scrape_prometheus(
    client: httpx.AsyncClient, cfg: LoadConfig,
) -> dict[str, float | None]:
    """Snapshot the configured PromQL queries; any failure → ``None`` (advisory)."""
    out: dict[str, float | None] = {}
    if not cfg.prometheus_url or not cfg.prometheus_queries:
        return out
    for label, query in cfg.prometheus_queries.items():
        try:
            resp = await client.get(
                f"{cfg.prometheus_url}/api/v1/query",
                params={"query": query},
                timeout=cfg.request_timeout_s,
            )
            result = resp.json().get("data", {}).get("result", [])
            out[label] = float(result[0]["value"][1]) if result else None
        except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError):
            out[label] = None
    return out


async def run_workspace_load(
    cfg: LoadConfig, *, client: httpx.AsyncClient | None = None,
) -> LoadReport:
    """Execute the full load run and return a :class:`LoadReport`.

    Enrols ``n_vms`` VMs concurrently, then fans out ``tasks_per_vm`` task
    creations per successfully-enrolled VM concurrently. A caller may inject an
    ``httpx.AsyncClient`` (tests pass a ``MockTransport`` client); otherwise one
    is built from ``cfg.base_url`` and closed on exit.
    """
    if not cfg.project_id:
        raise LoadError("cfg.project_id is required (a real project UUID to create tasks in)")

    report = LoadReport()
    owns_client = client is None
    client = client or httpx.AsyncClient(
        base_url=cfg.base_url, timeout=cfg.request_timeout_s,
    )
    try:
        report.started_at = time.perf_counter()

        login_sample, token = await login(client, cfg)
        report.samples.append(login_sample)
        if not token:
            report.finished_at = time.perf_counter()
            raise LoadError(f"login failed (HTTP {login_sample.status}); aborting run")
        client.headers["Authorization"] = f"Bearer {token}"

        enrol_results = await asyncio.gather(
            *(enrol_vm(client, cfg, f"load-vm-{i:03d}") for i in range(cfg.n_vms)),
        )
        for sample, vm_id in enrol_results:
            report.samples.append(sample)
            if vm_id:
                report.vm_ids.append(vm_id)

        task_calls = [
            create_task(client, cfg, vm_id, f"{cfg.branch_prefix}-{i:03d}-{j}")
            for i, vm_id in enumerate(report.vm_ids)
            for j in range(cfg.tasks_per_vm)
        ]
        for sample, task_id in await asyncio.gather(*task_calls):
            report.samples.append(sample)
            if task_id:
                report.task_ids.append(task_id)

        report.prometheus = await scrape_prometheus(client, cfg)
        report.finished_at = time.perf_counter()
    finally:
        if owns_client:
            await client.aclose()
    return report


def summarize(report: LoadReport) -> dict[str, object]:
    """Reduce a report to a JSON-able summary: per-op latency percentiles +
    throughput + the Prometheus snapshot."""
    by_op: dict[str, list[Sample]] = {}
    for s in report.samples:
        by_op.setdefault(s.op, []).append(s)

    ops: dict[str, object] = {}
    for op, samples in by_op.items():
        lat = [s.latency_ms for s in samples]
        ok = sum(1 for s in samples if s.ok)
        ops[op] = {
            "count": len(samples),
            "ok": ok,
            "errors": len(samples) - ok,
            "p50_ms": round(percentile(lat, 0.50), 1),
            "p95_ms": round(percentile(lat, 0.95), 1),
            "p99_ms": round(percentile(lat, 0.99), 1),
        }

    wall = report.wall_seconds
    return {
        "wall_seconds": round(wall, 2),
        "vms_enrolled": len(report.vm_ids),
        "tasks_created": len(report.task_ids),
        "tasks_per_second": round(len(report.task_ids) / wall, 2) if wall > 0 else 0.0,
        "ops": ops,
        "prometheus": report.prometheus,
    }
