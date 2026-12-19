"""Admin view of what the stack's own watchdog is saying.

Thin proxy to Prometheus's alerts API. It exists because the alert rules had no
reader: `prometheus.yml` carries `rule_files:` and no `alerting:` section, so a
firing rule lived at `:9090/alerts` and reached nobody. The convention
`admin-observability-lives-in-the-council-ui` makes that a defect rather than a
deployment choice — Prometheus may duplicate this for engineers, never own it.

Why the gateway and not a domain service: no service's bounded context is
operations, and this handler makes no decision — it fetches, renames fields and
returns.

Platform-admin, not company-manager: the stack is not a tenant's property.

**This route returns FACTS and no prose.** How many targets Prometheus watches
is something it measured; what that number does NOT cover is a sentence, and a
sentence belongs where it is read. The page renders it.

**It never raises on an unreachable Prometheus.** A 503 renders as an error
banner over an empty list, and an empty list reads as health — the exact
inversion this surface exists to prevent. `reachable=false` plus the cause lets
the page say the one true thing: that it does not know.
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from ai_council_proto.ai_council.forge.v1 import CheckForgeDestinationsRequest
from ai_council_proto.ai_council.orchestrator.v1 import CheckClaudeConnectionRequest
from ai_council_shared.agent_budgets import CONNECTION_CHECK_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from fastapi import APIRouter, Depends, HTTPException, Request
from grpclib.exceptions import GRPCError, StreamTerminatedError

from api_gateway.config import settings
from api_gateway.dependencies import require_platform_admin
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.system_health import (
    AlertView,
    ConnectionCheckResponse,
    ForgePreflightResponse,
    HostProcessesResponse,
    HostProcessView,
    SystemHealthResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/system-health",
    tags=["admin"],
    dependencies=[Depends(require_platform_admin)],
)

#: The page polls this. A watchdog nobody can reach must say so quickly rather
#: than hold the request open until the client's own timeout.
_TIMEOUT_S = 4.0


def _alert_view(raw: dict[str, Any]) -> AlertView:
    labels = {str(k): str(v) for k, v in (raw.get("labels") or {}).items()}
    annotations = raw.get("annotations") or {}
    return AlertView(
        name=labels.get("alertname", ""),
        severity=labels.get("severity", ""),
        state=str(raw.get("state", "")),
        target=labels.get("job", "") or labels.get("instance", ""),
        summary=str(annotations.get("summary", "")),
        description=str(annotations.get("description", "")),
        active_since=str(raw.get("activeAt", "")),
        labels=labels,
    )


@router.get("")
async def system_health() -> SystemHealthResponse:
    """What the alert rules say right now, and whether we could ask at all."""
    base = settings.prometheus_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            alerts_resp = await client.get(f"{base}/api/v1/alerts")
            alerts_resp.raise_for_status()
            targets_resp = await client.get(
                f"{base}/api/v1/query", params={"query": "up"},
            )
            targets_resp.raise_for_status()
    except (httpx.HTTPError, ValueError) as exc:
        # exc_info: degrading without the traceback loses the only record of WHY
        # (DNS, refused, TLS, a 500 from Prometheus). `unreachable_reason` is a
        # sentence for a person, not a diagnosis.
        logger.warning("Prometheus unreachable at %s", base, exc_info=True)
        return SystemHealthResponse(
            reachable=False,
            unreachable_reason=_unreachable(base, exc),
            alerts=[],
            targets_up=0,
            targets_down=0,
        )

    raw_alerts = (alerts_resp.json().get("data") or {}).get("alerts") or []
    series = (targets_resp.json().get("data") or {}).get("result") or []
    up = sum(1 for s in series if (s.get("value") or ["", ""])[1] == "1")
    return SystemHealthResponse(
        reachable=True,
        unreachable_reason="",
        alerts=[_alert_view(a) for a in raw_alerts],
        targets_up=up,
        targets_down=len(series) - up,
    )


def _unreachable(base: str, exc: Exception) -> str:
    """Why Prometheus did not answer, in one sentence a person can act on.

    `str(exc)` is EMPTY for several httpx timeouts — measured live: a stopped Prometheus
    rendered as "ConnectTimeout:", a dangling colon promising a detail that does not exist.
    The class name and the address are the two facts that always exist, so they lead; the
    message joins only when there is one. Unit tests could not catch this: they raise with a
    message.
    """
    detail = str(exc).strip()
    return f"{type(exc).__name__} while contacting {base}" + (f": {detail}" if detail else "")


# ── Host processes (RN-1.0) ─────────────────────────────────────────────────────
#
# claude-bridge and agent-job-worker run on the Council host, not in compose. Their scrape jobs
# carry `runs_on="host"` (prometheus.yml), and each counts how its real claude calls ended
# (ai_council_shared.claude_cli_calls). The population is what Prometheus scrapes there — a job
# removed from prometheus.yml disappears from this list rather than reading as healthy, the same
# limit services.yml names for ServiceDown.

_HOST_UP = 'up{runs_on="host"}'
_CLAUDE_SERIES = '{__name__=~"claude_cli_.+"}'


@router.get("/host-processes")
async def host_processes() -> HostProcessesResponse:
    """Whether each host process answers its scrape, and how its claude calls ended."""
    base = settings.prometheus_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
            up = await _instant(client, base, _HOST_UP)
            series = await _instant(client, base, _CLAUDE_SERIES)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Prometheus unreachable at %s", base, exc_info=True)
        return HostProcessesResponse(reachable=False, unreachable_reason=_unreachable(base, exc))
    return HostProcessesResponse(reachable=True, processes=host_process_views(up, series))


@router.post("/forge-destinations")
async def forge_destinations(request: Request) -> ForgePreflightResponse:
    """Check saved destinations across all companies without connecting to any forge."""
    try:
        answer = await request.app.state.grpc_pool.forge.check_forge_destinations(
            CheckForgeDestinationsRequest(),
        )
    except GRPCError as exc:
        logger.warning("CheckForgeDestinations call to forge-service failed", exc_info=True)
        raise grpc_error_to_http_text(exc) from exc
    except (OSError, RuntimeError, StreamTerminatedError) as exc:
        logger.warning("CheckForgeDestinations call to forge-service failed", exc_info=True)
        raise HTTPException(503, "Forge destination check unavailable. Retry later.") from exc
    return ForgePreflightResponse.model_validate(answer, from_attributes=True)


@router.post("/connection-check")
async def connection_check(request: Request) -> ConnectionCheckResponse:
    """«Check now»: ask the model once through the host worker's ``claude`` (RN-1.0).

    Thin proxy to the orchestrator's ``CheckClaudeConnection``, which waits for the check inline.
    A model that did not answer is a 200 carrying the verdict and its words; a 503 means the check
    itself could not run, and carries the orchestrator's sentence (a job nobody took names the
    worker). Waits past nginx's generic 60 s — its own location in ``ui/nginx-server-common.conf``.
    """
    try:
        answer = await request.app.state.grpc_pool.orchestrator.check_claude_connection(
            CheckClaudeConnectionRequest(
                user_id=getattr(request.state, "user_id", "") or "",
                timeout_seconds=CONNECTION_CHECK_BUDGET_SECONDS,
            ),
            timeout=deadline_for_budget(CONNECTION_CHECK_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return ConnectionCheckResponse(
        verdict=answer.verdict,
        reason=answer.reason,
        answered_by=list(answer.answered_by),
        base_url=answer.base_url,
        cli_version=answer.cli_version,
        cli_version_problem=answer.cli_version_problem,
        seconds=answer.seconds,
        process=answer.process,
    )


async def _instant(client: httpx.AsyncClient, base: str, query: str) -> list[dict[str, Any]]:
    response = await client.get(f"{base}/api/v1/query", params={"query": query})
    response.raise_for_status()
    return list((response.json().get("data") or {}).get("result") or [])


def host_process_views(
    up: list[dict[str, Any]], series: list[dict[str, Any]],
) -> list[HostProcessView]:
    """One view per host scrape job, in name order; counts only for a scrape that answered."""
    by_job: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sample in series:
        by_job[str(sample.get("metric", {}).get("job", ""))].append(sample)
    views: list[HostProcessView] = []
    for row in sorted(up, key=lambda r: str(r.get("metric", {}).get("job", ""))):
        metric = row.get("metric", {})
        job = str(metric.get("job", ""))
        answered = _value(row) == 1.0
        read = _read(by_job.get(job, [])) if answered else _Read()
        views.append(read.view(job, str(metric.get("instance", "")), answered))
    return views


@dataclass
class _Read:
    """What one process's claude series say."""

    calls: dict[str, int] = field(default_factory=dict)
    last_call: dict[str, float] = field(default_factory=dict)
    failure: dict[str, Any] = field(default_factory=dict)
    answer: dict[str, Any] = field(default_factory=dict)

    def view(self, job: str, instance: str, scrape_up: bool) -> HostProcessView:
        latest = max(self.last_call, key=self.last_call.__getitem__) if self.last_call else ""
        return HostProcessView(
            process=job,
            instance=instance,
            scrape_up=scrape_up,
            calls=self.calls,
            latest_call_outcome=latest,
            latest_call_at=_instant_text(self.last_call.get(latest)),
            latest_answer_at=_instant_text(self.last_call.get("answered")),
            latest_failure_at=_instant_text(self.failure.get("at")),
            latest_failure_outcome=str(self.failure.get("outcome", "")),
            latest_failure_reason=str(self.failure.get("reason", "")),
            base_url=str(self.answer.get("base_url", "")),
            answered_by=str(self.answer.get("answered_by", "")),
        )


def _read(samples: list[dict[str, Any]]) -> _Read:
    read = _Read()
    for sample in samples:
        metric = sample.get("metric", {})
        name, value = metric.get("__name__"), _value(sample)
        if math.isnan(value):
            continue
        if name == "claude_cli_calls_total":
            read.calls[str(metric.get("outcome", ""))] = int(value)
        elif name == "claude_cli_last_call_timestamp_seconds" and value > 0:
            read.last_call[str(metric.get("outcome", ""))] = value
        elif name == "claude_cli_last_failure":
            read.failure = {**metric, "at": value}
        elif name == "claude_cli_last_answer":
            read.answer = dict(metric)
    return read


def _value(sample: dict[str, Any]) -> float:
    try:
        return float((sample.get("value") or [0, "nan"])[1])
    except (TypeError, ValueError):
        return float("nan")


def _instant_text(epoch: float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
