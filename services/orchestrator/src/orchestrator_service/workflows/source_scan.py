"""Where a source's scan goes, read from the source's own selection.

Step 2.8 of ``AnalyzeProjectWorkflow`` runs a scan for a source that analyses a copy of the
code itself, before the findings are pulled. Everything particular to that scan — the queue its
worker polls, the activity that runs it and the one that probes the worker, the contract version
the worker must speak, where a failed build degrades to, and what to tell a person when the
worker is absent or old — belongs to the source. The source says it in its selection, under
:data:`SCAN_ROUTE_KEY`, as one JSON object; this module reads it into a :class:`ScanRoute`. The
workflow knows only the mechanics: probe, scan, degrade once.

What it does not do: judge whether the route is right. A route naming a queue nobody polls fails
the way any out-of-band dispatch does, with the remedy the route itself supplied.

A selection without :data:`SCAN_ROUTE_KEY` was written by an analysis-worker that predates it, and
eight replay histories hold such selections. :func:`legacy_scan_route` reads them by the rule the
workflow followed before, so their command sequence is the one they were recorded with. It is the
only place that rule lives. Its remedies are general on purpose: what a particular source's worker
is and where it lives is that source's to say, in its route, and the source that wrote an old
selection is not here to say it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from orchestrator_service.workflows.out_of_band import WorkerRemedy

#: The selection key carrying a source's scan route, as a JSON object (see :class:`ScanRoute`).
SCAN_ROUTE_KEY = "scan_route"


@dataclass
class ScanUnitInput:
    """What one scan unit sends its worker. The worker decodes it into its own contract type.

    The fields are the unit's facts the workflow holds — where the code is, which commit, how to
    clone it from another host — plus the three the selection passes through for its source
    (``language``, ``build_command``, ``scan_exclusions``). ``contract_version`` is the version
    the route names, never a constant of this service: the worker compares it with its own and
    refuses work it cannot honour fully.
    """

    project_id: str
    source_id: str
    project_key: str
    project_path: str
    language: str = ""
    build_command: str = ""
    repo_url: str = ""
    branch: str = ""
    commit: str = ""
    clone_username: str = ""
    clone_token: str = ""
    scan_exclusions: str = ""
    contract_version: int = 0


@dataclass
class ScanWorkerAnswer:
    """A scan worker's answer to the route's probe: what it is, and what contract it speaks."""

    flavor: str = ""
    contract_version: int = 0


@dataclass(frozen=True)
class ScanRoute:
    """Where one scan goes and what to say about its worker.

    ``probe_activity`` empty means the source's worker has no probe; ``fallback`` is the route a
    failure of type ``degrade_on`` is re-run on, or ``None`` when nothing degrades.
    ``degraded_note`` is the sentence the job record carries when the fallback did the scan,
    with ``{unit}`` standing for the unit's key; the failure's own words follow it.
    ``heartbeat_seconds`` is the scan's heartbeat allowance, ``0`` for none: a worker that beats
    while it holds a scan asks for one, so that Temporal fails the scan of a worker that stopped
    instead of holding it for the whole ``start_to_close``.
    """

    queue: str
    activity: str
    contract_version: int
    remedy: WorkerRemedy
    probe_activity: str = ""
    degrade_on: str = ""
    degraded_note: str = ""
    fallback: ScanRoute | None = field(default=None)
    heartbeat_seconds: int = 0

    @property
    def heartbeat_timeout(self) -> timedelta | None:
        """What Temporal allows between two beats of the scan, or ``None`` when it hears none."""
        return timedelta(seconds=self.heartbeat_seconds) if self.heartbeat_seconds else None


def scan_route(selection: dict[str, str]) -> ScanRoute:
    """The route of a selection's scan; a selection from before :data:`SCAN_ROUTE_KEY` by the old rule.

    Raises ``ValueError`` naming the selection's source when the route is present but unreadable:
    a scan with nowhere to go is a failure of that source's step, not a reason to guess a queue.
    """
    raw = selection.get(SCAN_ROUTE_KEY)
    if raw is None:
        return legacy_scan_route(selection)
    try:
        return _route_from(json.loads(raw))
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError(
            f"the scan route of source '{selection.get('source_id', '')}' is unreadable ({exc})"
        ) from exc


def _route_from(data: dict[str, Any]) -> ScanRoute:
    fallback = data.get("fallback")
    return ScanRoute(
        queue=str(data["queue"]),
        activity=str(data["activity"]),
        contract_version=int(data["contract_version"]),
        remedy=WorkerRemedy(
            worker="scan worker",
            not_polling=str(data["worker_not_polling"]),
            out_of_date=str(data["worker_out_of_date"]),
        ),
        probe_activity=str(data.get("probe_activity", "")),
        degrade_on=str(data.get("degrade_on", "")),
        degraded_note=str(
            data.get("degraded_note") or "The scan of {unit} failed and was re-run on its fallback."
        ),
        fallback=_route_from(fallback) if isinstance(fallback, dict) else None,
        heartbeat_seconds=int(data.get("heartbeat_seconds", 0)),
    )


#: The rule the workflow followed before sources named their routes — kept only for selections
#: recorded then (see the module docstring).
_LEGACY_QUEUE_PREFIX = "ai-council-scan-"
_LEGACY_SOURCE_TEXT_FLAVOR = "cli"
_LEGACY_CONTRACT_VERSION = 1


def legacy_scan_route(selection: dict[str, str]) -> ScanRoute:
    """A route for a selection that carries only ``flavor``, by the rule it was recorded under."""
    flavor = selection.get("flavor") or _LEGACY_SOURCE_TEXT_FLAVOR
    route = _legacy_flavor_route(flavor)
    if flavor == _LEGACY_SOURCE_TEXT_FLAVOR:
        return route
    # A failed .NET build re-runs the unit as source text, which every flavor's worker set has.
    return replace(
        route,
        degrade_on="ScanBuildError",
        degraded_note=(
            ".NET build failed for {unit}, so its C#/VB.NET findings are missing; the rest of "
            "the repository was scanned as source text. Fix the build, or set a build command / "
            "scan exclusions for this project, and analyze again."
        ),
        fallback=_legacy_flavor_route(_LEGACY_SOURCE_TEXT_FLAVOR),
    )


def _legacy_flavor_route(flavor: str) -> ScanRoute:
    return ScanRoute(
        queue=f"{_LEGACY_QUEUE_PREFIX}{flavor}",
        activity="run_sonarqube_scan",
        contract_version=_LEGACY_CONTRACT_VERSION,
        remedy=_legacy_remedy(flavor),
        probe_activity="describe_scan_worker",
    )


def _legacy_remedy(flavor: str) -> WorkerRemedy:
    return WorkerRemedy(
        worker="scan worker",
        not_polling=(
            f"the worker for the '{flavor}' flavor is not running, or cannot reach this host's "
            "Temporal. Start it, check that it connects, then analyze again"
        ),
        out_of_date=(
            f"Update the worker for the '{flavor}' flavor to this release, then analyze again."
        ),
    )
