"""The replay history of a scan that goes where its source's route says (OC-5.7 v2).

A module of `gen-replay-history.py`, which stands at its recorded size: the scenario, its
selection, the scan workers it needs and the check that the recorded history is the one its name
says.

``routed-scan`` — an analysis whose source names its own scan route in the selection
(``scan_route``, read by ``orchestrator_service.workflows.source_scan``): probe and scan on the
route's queue, the build fails with the route's ``degrade_on`` type, probe and scan again on the
route's fallback, then the pull. The route uses names no real source uses, so the history pins the
mechanism of step 2.8 and not one source's queues.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

SCENARIO = "routed-scan"
SCENARIOS = (SCENARIO,)

QUEUE = "replay-scan-routed"
FALLBACK_QUEUE = "replay-scan-routed-text"
SCAN_ACTIVITY = "run_routed_scan"
PROBE_ACTIVITY = "describe_routed_scan_worker"


def _worker_route(queue: str) -> dict[str, object]:
    return {
        "queue": queue, "activity": SCAN_ACTIVITY, "probe_activity": PROBE_ACTIVITY,
        "contract_version": 1, "worker_not_polling": "start the routed worker",
        "worker_out_of_date": "update the routed worker",
    }


SELECTIONS = [
    {
        "source_id": "src-1", "project_key": "proj-key", "scan": "true",
        "language": "csharp", "build_command": "", "scan_exclusions": "",
        "scan_route": json.dumps({
            **_worker_route(QUEUE),
            "degrade_on": "RoutedBuildError",
            "degraded_note": "The build of {unit} failed; scanned as text.",
            "fallback": _worker_route(FALLBACK_QUEUE),
        }),
    },
]


@activity.defn(name=SCAN_ACTIVITY)
async def _scan_whose_build_fails(*args: object) -> dict[str, Any]:
    raise ApplicationError("build exited 1", type="RoutedBuildError", non_retryable=True)


@activity.defn(name=SCAN_ACTIVITY)
async def _scan(*args: object) -> dict[str, Any]:
    return {"success": True}


@activity.defn(name=PROBE_ACTIVITY)
async def _probe() -> dict[str, object]:
    return {"flavor": "routed", "contract_version": 1}


def workers(client: Any) -> list[Worker]:  # noqa: ANN401
    """The route's two queues: its build fails, its fallback succeeds."""
    return [
        Worker(client, task_queue=QUEUE, activities=[_scan_whose_build_fails, _probe]),
        Worker(client, task_queue=FALLBACK_QUEUE, activities=[_scan, _probe]),
    ]


def check(scenario: str, scheduled: list[str]) -> None:
    """The routed history holds the route's scan and its fallback, and nothing built from a flavor."""
    if scenario not in SCENARIOS:
        return
    if scheduled.count(SCAN_ACTIVITY) != 2 or "run_sonarqube_scan" in scheduled:
        print(f"scheduled: {scheduled}", file=sys.stderr)
        raise SystemExit(
            "the routed scan did not go where its route said: expected the route's scan and its "
            "fallback, and no scan built from a flavor",
        )


def selections(scenario: str, otherwise: list[dict[str, str]]) -> list[dict[str, str]]:
    """What the selection fake answers: the routed selection here, ``otherwise`` elsewhere."""
    return list(SELECTIONS if scenario in SCENARIOS else otherwise)


def status(scenario: str, *, degraded: bool) -> str:
    """How the analyze run must finish: a degraded run, the routed one included, with errors."""
    return "completed_with_errors" if degraded or scenario in SCENARIOS else "completed"
