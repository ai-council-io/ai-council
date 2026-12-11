from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    GetProjectGraphRequest,
    ProjectRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    SyncProjectBranchesRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetLastBranchSyncRunRequest,
)
from ai_council_shared.grpc_client import deadline_for_budget
from fastapi import APIRouter, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.graph import GraphDataResponse, SyncBranchesBody

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["graph"])


@router.get(
    "/{project_id}/graph",
    response_model=GraphDataResponse,
)
async def get_project_graph(
    request: Request,
    project_id: str,
    level: str = Query("package", pattern="^(package|module|class|function)$"),
    depth: int = Query(2, ge=1, le=10),
    start_fqn: str | None = Query(None),
    include_tests: bool = Query(False),
) -> dict[str, Any]:
    """Get graph data for visualization."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_project_graph(
            GetProjectGraphRequest(
                project_id=project_id,
                level=level,
                depth=depth,
                start_fqn=start_fqn or "",
                include_tests=include_tests,
            )
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch graph data")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/branches")
async def get_project_branches(
    request: Request, project_id: str,
) -> dict[str, Any]:
    """The project's branch graph — what Council believes about its branches.

    Shows ``deleted`` branches too. Someone opening this screen is checking
    Council's picture against the repository, and a filtered answer cannot be
    checked (ADR-061 B1.6.a).

    Thin proxy, per the no-smart-gateway convention: the shaping lives in
    graph-service, which is the only thing that knows the branch model.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.get_branches(
            ProjectRequest(project_id=project_id),
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch the branch graph")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}/branches/last-sync")
async def get_last_branch_sync(
    request: Request, project_id: str,
) -> dict[str, Any]:
    """What the LAST branch sweep of this project did, whoever started it (audit AF-204).

    The counters below used to exist only as the answer to pressing the button. The scheduled
    sweep computed the same numbers hourly and dropped them in a log line, so a screen could
    say how fresh a project's branch overlays were only if somebody refreshed it by hand — and
    a refresh is exactly what the question was about.

    ``found`` is false for a project nobody has swept yet. That is not the same as a sweep
    that found nothing, and a row of zeros would make the two identical.
    """
    await enforce_project_permission(
        request, project_id, feature="graph", action="view",
    )

    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_last_branch_sync_run(
            GetLastBranchSyncRunRequest(project_id=project_id),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to read the last branch sweep")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    if not resp.found:
        return {"found": False}
    run = resp.run
    return {
        "found": True,
        "trigger": run.trigger,
        "repos_synced": run.repos_synced,
        "branches_upserted": run.branches_upserted,
        "edges_written": run.edges_written,
        "marked_deleted": run.marked_deleted,
        # The same three the button reports, for the same reason: a pass that rebuilt five
        # overlays out of ninety must not read as "five branches lag".
        "overlays_ordered": run.overlays_ordered,
        "overlays_rebuilt": run.overlays_rebuilt,
        "nothing_to_sweep": run.nothing_to_sweep,
        "overlays_deferred": run.overlays_deferred,
        "overlays_dormant": run.overlays_dormant,
        "overlays_inactive": run.overlays_inactive,
        "branches_pending": run.branches_pending,
        "converged": run.converged,
        # ADR-167/168. null, not 0, on a pass that did not measure them (migration 067).
        "anchors_readmitted": run.anchors_readmitted,
        "anchors_undecided": run.anchors_undecided,
        "deletions_deferred": run.deletions_deferred,
        "content_merges_unchecked": run.content_merges_unchecked,
        "refused": list(run.refused),
        "errors": list(run.errors),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
    }


def _iso(ts: object) -> str:
    """A wire timestamp as ISO-8601, or "" when the field never arrived.

    Empty rather than a fabricated epoch: "the pass has not finished" and "it finished in
    1970" are different facts, and the screen renders them differently.
    """
    seconds = getattr(ts, "seconds", 0)
    if not seconds:
        return ""
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


#: How long the sweep may take before the answer becomes "still running"
#: (ADR-061 B1.5.b). Expiring is not an error: the workflow continues, and a second
#: request while it runs joins it rather than starting another — which is how the UI
#: follows a pass to its end (`useSyncBranches`). A pass that rebuilds an overlay
#: takes minutes (2 min 40 s for one on git_test, 2026-09-23), so the answer is
#: usually `still_running`. nginx gives this route its own location
#: (ui/nginx-server-common.conf) above this route's transport deadline; the generic
#: 60 s there raced it.
_BRANCH_SYNC_BUDGET_S = 60


@router.post("/{project_id}/branches/sync")
async def sync_project_branches(
    request: Request, project_id: str, body: SyncBranchesBody | None = None,
) -> dict[str, Any]:
    """Re-read the repositories and update the branch graph now.

    Mutates the project's graph, so it needs ``graph:edit`` — the router already
    gates ``graph:view`` for reading. Same shape as the analysis trigger, which
    requires ``quality:edit`` to start a run that rewrites quality data.

    The caller's identity rides along: merge requests are listed under the
    project OWNER's forge token and this is the fallback (ADR-024 §3).

    Carries its own budget, so the transport deadline is derived from it rather
    than left on the generic default — a budgeted call must outlive its budget,
    or a healthy sweep dies at 120s and looks like a hang.

    Every answer names the run it is about (``run_id``). A caller told ``still_running`` sends it
    back as ``follow_run_id`` and learns how THAT run ended — including ``failed`` with the
    sentence the pass's journal row carries (ADR-168).
    """
    await enforce_project_permission(
        request, project_id, feature="graph", action="edit",
    )

    grpc_pool = request.app.state.grpc_pool
    user_id = getattr(request.state, "user_id", "") or ""
    try:
        resp = await grpc_pool.orchestrator.sync_project_branches(
            SyncProjectBranchesRequest(
                project_id=project_id,
                timeout_seconds=_BRANCH_SYNC_BUDGET_S,
                user_id=user_id,
                follow_run_id=body.follow_run_id if body else "",
            ),
            timeout=deadline_for_budget(_BRANCH_SYNC_BUDGET_S),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to sync the branch graph")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    return {
        "repos_synced": resp.repos_synced,
        "branches_upserted": resp.branches_upserted,
        "edges_written": resp.edges_written,
        "marked_deleted": resp.marked_deleted,
        # Named, never folded into a count: a refusal means the graph protected
        # itself from an empty report, and hiding it behind a zero is what makes
        # a wrong picture look right.
        "refused": list(resp.refused),
        "errors": list(resp.errors),
        "still_running": resp.still_running,
        # How THIS run ended, and which run it is (ADR-168): a failed pass is an answer with
        # its reason, never an HTTP error — the route worked, the pass did not.
        "failed": resp.failed,
        "failure": resp.failure,
        "run_id": resp.run_id,
        "workflow_id": resp.workflow_id,
        # What the refresh took and what it left. A sweep that rebuilt five
        # overlays out of ninety must not report the other eighty-five as
        # nothing — the screen says how many are queued for the next pass and
        # how many branches are dormant enough not to be refreshed at all.
        "overlays_ordered": resp.overlays_ordered,
        "overlays_rebuilt": resp.overlays_rebuilt,
        "nothing_to_sweep": resp.nothing_to_sweep,
        "overlays_deferred": resp.overlays_deferred,
        "overlays_dormant": resp.overlays_dormant,
        "overlays_inactive": resp.overlays_inactive,
        "branches_pending": resp.branches_pending,
        "converged": resp.converged,
        # ADR-167/168: what the pass repaired and left for later. null, not 0, on a pass that
        # did not measure them — still running, failed, or never reached the step.
        "anchors_readmitted": resp.anchors_readmitted,
        "anchors_undecided": resp.anchors_undecided,
        "deletions_deferred": resp.deletions_deferred,
        "content_merges_unchecked": resp.content_merges_unchecked,
    }
