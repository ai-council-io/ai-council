"""Which developer VMs are running an agent bundle older than the one Council serves.

## What it does NOT do

It does not judge a VM that is offline, a VM that has never reported a bundle id, or any
VM at all while ``/agent/manifest.json`` cannot be read. Each of those is "we do not know",
and a gauge is a bad place to say that: the only honest form is no series, which is what
``judge_toolkits`` produces. A rule reading the fleet therefore sees nothing for an unknown
VM rather than a healthy zero — and a fleet nobody can measure looks different from a fleet
that is up to date, because the second one still exports ``0`` per VM.

It also says nothing about WHY a VM is behind. A VM whose updater is broken and a VM nobody
has pressed Update on look identical here; the distinguishing detail is
``developer_vm.update_status``, which the Settings page already shows.

## Why the comparison lives in api-gateway rather than agent-gateway

The plan that asked for this named agent-gateway, on the reasoning that it sees connected
VMs. Three measured facts moved it here, and they are recorded so the choice reads as a
decision:

* agent-gateway is not a Prometheus scrape target at all (`infrastructure/configs/
  prometheus.yml`) and carries no `prometheus_client` — it would need a metrics server, a
  scrape job and compose wiring for one gauge;
* api-gateway already reads the manifest, with its own TTL cache, for the Settings badge.
  A second reader in another service would be two implementations of one idea, and the
  project has measured what that costs;
* the question is about the enrolled ROSTER, not about who happens to be connected right
  now — and the roster lives behind state-service, which api-gateway already talks to.

The gauges are defined HERE rather than in ``ai_council_shared.metrics`` for the reason
analysis-worker's ``metrics.py`` records: a gauge defined in the shared package is exported,
as zero, by every service that imports it, and a fleet rule then reads healthy zeros from
services that never measured anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_council_proto.ai_council.state.v1 import ListVmToolkitStatesRequest
from ai_council_shared.tenant_scope import scope_every_company
from prometheus_client import Gauge

if TYPE_CHECKING:  # pragma: no cover - annotation only
    from collections.abc import Iterable, Sequence

logger = logging.getLogger(__name__)

#: 1 when this VM's agent bundle is older than the one Council serves, 0 when it matches.
#: A VM that cannot be judged — offline, no reported bundle, or an unreadable manifest —
#: has NO series here at all, which is the whole point: absence reads as "unknown", a zero
#: would read as "up to date".
VM_AGENT_OUTDATED = Gauge(
    "ai_council_vm_agent_outdated",
    "1 when a developer VM runs an agent bundle older than the one Council serves",
    ["vm_id", "vm_name"],
)

#: Unix time of the last pass that reached a verdict for the fleet. Not advanced when the
#: manifest or the roster could not be read, so a rule can tell "nothing is outdated" from
#: "nobody has looked since the gateway restarted".
VM_AGENT_CHECK_TIMESTAMP = Gauge(
    "ai_council_vm_agent_check_timestamp_seconds",
    "Unix time the developer-VM fleet was last compared against the served agent bundle",
)

#: How often the fleet is re-compared. Far finer than the 24h the rule waits, so a VM that
#: is updated stops paging within one interval rather than at the next page load.
REFRESH_INTERVAL_S = 600

#: Only these count as "could be updated right now". A revoked VM stays in the table for
#: the audit trail for ever (T3.2), so judging it would page until somebody deleted a row.
_UPDATABLE_STATUSES = frozenset({"online"})


@dataclass(frozen=True)
class VmToolkit:
    """One enrolled VM, as state-service reports it for this comparison."""

    vm_id: str
    vm_name: str
    enrollment_status: str
    installed_bundle_id: str


@dataclass(frozen=True)
class ToolkitVerdict:
    vm_id: str
    vm_name: str
    outdated: bool


def judge_toolkits(
    vms: Iterable[VmToolkit], *, latest_bundle_id: str,
) -> list[ToolkitVerdict]:
    """Verdicts for the VMs that CAN be judged, and nothing for the rest.

    An empty ``latest_bundle_id`` means the manifest could not be read, and then no VM is
    judgeable — including the ones that are fine. Saying "up to date" there would be a
    confident answer built on nothing; saying "outdated" would page an operator for our own
    outage.
    """
    if not latest_bundle_id:
        return []
    return [
        ToolkitVerdict(
            vm_id=vm.vm_id,
            vm_name=vm.vm_name,
            outdated=vm.installed_bundle_id != latest_bundle_id,
        )
        for vm in vms
        if vm.installed_bundle_id and vm.enrollment_status in _UPDATABLE_STATUSES
    ]


def publish(verdicts: Sequence[ToolkitVerdict], *, at: float | None = None) -> None:
    """Replace the fleet's series with this pass's verdicts.

    ``clear()`` first, deliberately: a VM that was deleted, revoked or went offline must
    LOSE its series rather than keep the last value it had. A stale 1 would page for ever
    for a machine nobody can act on, and a stale 0 would vouch for a VM nothing has looked
    at since it disappeared.
    """
    VM_AGENT_OUTDATED.clear()
    for v in verdicts:
        VM_AGENT_OUTDATED.labels(vm_id=v.vm_id, vm_name=v.vm_name).set(1 if v.outdated else 0)
    VM_AGENT_CHECK_TIMESTAMP.set(at if at is not None else time.time())


async def refresh_once(grpc_pool: Any, latest_bundle_id: str) -> int:  # noqa: ANN401 — the app's own pool
    """One comparison pass. Returns how many VMs were judged.

    Publishes nothing when the manifest is unreadable or the roster call fails: the previous
    pass's series stay, and the timestamp stops advancing, which is what the staleness half
    of the rule reads. Never raises — a failure here must not take the gateway's lifespan
    down with it.
    """
    if not latest_bundle_id:
        logger.warning(
            "Agent manifest unreadable — the developer-VM fleet is not being compared "
            "against any bundle, so nothing on this pass is judged",
        )
        return 0
    try:
        resp = await grpc_pool.state.list_vm_toolkit_states(
            ListVmToolkitStatesRequest(scope=scope_every_company()),
        )
    except Exception:
        logger.warning("Could not list developer VMs for the toolkit check", exc_info=True)
        return 0

    verdicts = judge_toolkits(
        (
            VmToolkit(
                vm_id=v.vm_id,
                vm_name=v.vm_name,
                enrollment_status=v.enrollment_status,
                installed_bundle_id=v.installed_bundle_id,
            )
            for v in resp.vms
        ),
        latest_bundle_id=latest_bundle_id,
    )
    publish(verdicts)
    return len(verdicts)


async def run_forever(app: Any) -> None:  # noqa: ANN401 — the FastAPI app
    """Re-compare the fleet every ``REFRESH_INTERVAL_S``, for the lifetime of the process.

    The first pass is jittered: several gateway replicas starting together would otherwise
    fetch the manifest in the same instant, and the UI serving it is the same nginx serving
    the page an operator is loading at that moment.
    """
    from api_gateway.routes.vms import _get_latest_bundle  # noqa: PLC0415 — avoids an import cycle

    await asyncio.sleep(random.uniform(0, 30))  # noqa: S311 — jitter, not a secret
    while True:
        with contextlib.suppress(Exception):
            latest, _ = await _get_latest_bundle()
            await refresh_once(app.state.grpc_pool, latest)
        await asyncio.sleep(REFRESH_INTERVAL_S)
