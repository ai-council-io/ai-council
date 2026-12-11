"""Admin view of what the runtime field-loss detector has observed.

`api_gateway.response_fidelity` wraps every route carrying a `response_model` and
compares the keys a handler returned against the keys the model declares. It has
done so since 2026-08-25 and, until this route existed, said so only in a
container log that nothing read: measured 2026-09-01, the module had three
references in the whole tree — its own import, its startup line, and itself. No
Prometheus rule, no panel, no alert.

That is the defect `admin-observability-lives-in-the-council-ui` names: an
operational fact an admin would act on, reachable only by `docker logs`. It is
also the sharper failure the detector's own docstring warns about one level up —
with no reader, "no route dropped a key" and "nobody opened the log" are the same
silence.

Why the gateway and not a domain service: the subject IS this process's own
responses. No other service can observe them, and operations is nobody's bounded
context — the same reasoning `system_health` records for proxying Prometheus.

**This route returns counts and no verdict.** Whether a dropped key SHOULD cross
the hop is a person's decision: `response_model` is also the boundary keeping
internal fields off the wire, so a drop is sometimes correct and sometimes the
`has_more` bug. The panel names the keys and lets the reader decide.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from api_gateway.dependencies import require_platform_admin
from api_gateway.response_fidelity import fidelity_observations
from api_gateway.schemas.response_fidelity import (
    ResponseFidelityReport,
    RouteFidelityView,
)

router = APIRouter(
    prefix="/api/v1/admin/response-fidelity",
    tags=["admin"],
    dependencies=[Depends(require_platform_admin)],
)


@router.get("")
async def response_fidelity(request: Request) -> ResponseFidelityReport:
    """What this process has inspected, and what it dropped.

    `routes_watched` comes from the app rather than from the registry, so the
    difference between "watched" and "observed" is visible: a wide gap means the
    process is young or the traffic narrow, and it is the reason a clean report
    is not yet a clean bill.
    """
    observed = fidelity_observations()
    return ResponseFidelityReport(
        routes_watched=int(getattr(request.app.state, "response_fidelity_routes", 0)),
        routes_observable=int(
            getattr(request.app.state, "response_fidelity_observable", 0),
        ),
        routes_observed=len(observed),
        routes_with_drops=sum(1 for e in observed if e.dropped_responses),
        responses_observed=sum(e.observed for e in observed),
        since_process_start=True,
        routes=[
            RouteFidelityView(
                path=e.path,
                declared_fields=e.declared_fields,
                observed=e.observed,
                dropped_responses=e.dropped_responses,
                dropped_keys=sorted(e.dropped_keys),
                deliberate_keys=sorted(e.deliberate_keys),
            )
            for e in observed
        ],
    )
