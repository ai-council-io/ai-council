"""The branch-sweep journal, read across the install (audit AF-340).

``GET /projects/{id}/branches/last-sync`` (in ``routes/graph.py``) answers "how fresh is THIS
project's branch overlay". Nothing answered "which passes are failing", and on the live install
that question had an answer: two genuinely failed sweeps sat invisible for 98 runs underneath
196 rows that were not failures at all (AF-255 separated those two channels; this is the reader
the separation was for).

The only place the answer existed was ``workflow.logger.warning`` inside ``sync_branches.py``,
i.e. a container log — which the ``admin-observability-lives-in-the-council-ui`` MUST explicitly
does not accept as a surface, because an administrator cannot reach it.

Thin by construction: the tenant lens, the page arguments and the JSON shape. The join to the
project name, the counting and the "which rows count as failed" rule all live in state-service,
which owns both tables.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ai_council_proto.ai_council.state.v1 import ListBranchSyncRunsRequest
from fastapi import APIRouter, Depends, Query, Request
from grpclib import GRPCError

from api_gateway.dependencies import (
    list_tenant_scope,
    may_list_across_companies,
    require_admin,
)
from api_gateway.grpc_errors import grpc_error_to_http

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ai_council_shared.tenant_scope import TenantScope

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/branch-sweeps",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)

#: Page size ceiling. The journal grows by roughly one row per project per hour, so an
#: unbounded page would eventually be a year of sweeps in one response.
_MAX_LIMIT = 200


def _iso(ts: object) -> str | None:
    """Proto ``Timestamp`` to ISO-8601, or ``None`` when the field was never set.

    A sweep that has not finished carries no ``finished_at``, and ``0`` would render as 1970 —
    a time nobody observed, indistinguishable from a real one.
    """
    seconds = getattr(ts, "seconds", 0) or 0
    if seconds <= 0:
        return None
    from datetime import UTC, datetime

    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


@router.get("")
async def list_branch_sweeps(
    request: Request,
    project_id: str = Query(default=""),
    only_failed: bool = Query(default=False),
    all_companies: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=_MAX_LIMIT),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Sweeps inside the caller's active company, newest first.

    ``all_companies=true`` widens to every tenant and is honoured only for a platform admin who
    asks. The default follows ``GET /projects`` — the active company is the lens — rather than
    the ``/telemetry/*`` shape, which hands an admin the wide lens without asking. That the two
    disagree is a recorded product question (AF-85); a new surface should not deepen it, and
    picking the narrower of the two is the side that cannot leak.

    ``examined`` is returned beside ``total`` on purpose. With ``only_failed=true`` an install
    where nothing is broken and an install nobody has ever swept both answer with an empty
    list, and only the denominator separates them — the same rule the metrics MUST states for
    a rate whose denominator can be zero.
    """
    scope: TenantScope | None
    if all_companies and may_list_across_companies(request):
        # The single visible producer of the cross-tenant lens on this route, guarded by both
        # an explicit request and an explicit authority check — never inside a helper a future
        # caller could inherit it from.
        from ai_council_shared.tenant_scope import scope_every_company

        scope = scope_every_company()
    else:
        scope = list_tenant_scope(request)

    if scope is None:
        # Fail closed: the caller has no active company, so there is no lens. Answering with
        # every tenant's rows is the one thing that must never happen here, and answering with
        # a silent empty list is honest only because the reason is stated.
        return {
            "items": [],
            "total": 0,
            "examined": 0,
            "unscoped": True,
        }

    try:
        resp = await request.app.state.grpc_pool.state.list_branch_sync_runs(
            ListBranchSyncRunsRequest(
                scope=scope,
                project_id=project_id,
                only_failed=only_failed,
                limit=limit,
                offset=offset,
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    return {
        "items": [
            {
                "id": item.run.id,
                "project_id": item.run.project_id,
                "project_name": item.project_name,
                "trigger": item.run.trigger,
                "repos_synced": item.run.repos_synced,
                "branches_upserted": item.run.branches_upserted,
                "edges_written": item.run.edges_written,
                "marked_deleted": item.run.marked_deleted,
                "overlays_ordered": item.run.overlays_ordered,
                "overlays_rebuilt": item.run.overlays_rebuilt,
                "overlays_deferred": item.run.overlays_deferred,
                "overlays_dormant": item.run.overlays_dormant,
                "overlays_inactive": item.run.overlays_inactive,
                "branches_pending": item.run.branches_pending,
                "converged": item.run.converged,
                # ADR-167/168. null, not 0, on a pass that did not measure them (migration 067).
                "anchors_readmitted": item.run.anchors_readmitted,
                "anchors_undecided": item.run.anchors_undecided,
                "deletions_deferred": item.run.deletions_deferred,
                "content_merges_unchecked": item.run.content_merges_unchecked,
                "nothing_to_sweep": item.run.nothing_to_sweep,
                "refused": list(item.run.refused),
                "errors": list(item.run.errors),
                "started_at": _iso(item.run.started_at),
                "finished_at": _iso(item.run.finished_at),
            }
            for item in resp.items
        ],
        "total": resp.total,
        "examined": resp.examined,
        "unscoped": False,
    }
