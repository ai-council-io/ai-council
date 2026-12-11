"""What unattended host jobs reached for and did not get (ADR-055).

A thin proxy over one state-service RPC. The union of the two ingest journals is
done THERE, not here: composing two services' data in the gateway is what
`no-smart-api-gateway` forbids, and "the last N impediments across every job" is one
question that deserves one answer rather than two lists a screen has to interleave.

## Why this panel exists

Closing a host job's tool surface stops an unattended agent improvising on the
operator's disk — measured 2026-09-08, when a ticket-distill run wrote a scratch file
into an unrelated repository and another hand-built an authenticated request with the
token it had been handed. It does not stop the agent NEEDING something, and an agent
that cannot improvise returns a thinner answer that looks exactly like a good one.
This is where that difference becomes visible to the one person who can act on it.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    DismissAgentImpedimentRequest,
    ListAgentImpedimentsRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.dependencies import require_platform_admin
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.agent_impediments import (
    AgentImpedimentsReport,
    AgentImpedimentView,
    DismissImpedimentResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/admin/agent-impediments",
    tags=["admin"],
    dependencies=[Depends(require_platform_admin)],
)

#: How many runs the panel looks back over, per journal. Large enough that a quiet
#: deployment still has something to say and small enough to stay one indexed scan.
_DEFAULT_LIMIT = 100


@router.get("")
async def agent_impediments(
    request: Request, limit: int = _DEFAULT_LIMIT,
) -> AgentImpedimentsReport:
    """Recent host-job runs that were refused a tool, newest first."""
    try:
        resp = await request.app.state.grpc_pool.state.list_agent_impediments(
            ListAgentImpedimentsRequest(limit=max(0, limit)),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=400,
                detail=str(exc.message) or "invalid impediment listing request",
            ) from exc
        logger.exception("agent_impediments: state-service refused the listing")
        raise grpc_error_to_http_text(exc) from exc
    return AgentImpedimentsReport(
        impediments=[
            AgentImpedimentView(
                job=item.job,
                source_id=item.source_id,
                subject=item.subject,
                refused_tools=list(item.refused_tools),
                # The project's own Timestamp carries seconds only; forwarded as
                # they are, so a row with no time reads 0 and the screen shows it as
                # absent rather than as 1970.
                started_at_seconds=item.started_at.seconds if item.started_at else 0,
                # The agent's own account, when the row is one. Empty on a runner
                # observation, and that emptiness is the discriminator the screen
                # reads — dropping these here would merge two producers into one
                # indistinguishable list, which is precisely the hop this file's
                # sibling schema docstring was written about.
                reported_by=item.reported_by,
                could_not=item.could_not,
                worked_around=item.worked_around,
                would_unblock=item.would_unblock,
                report_id=item.report_id,
            )
            for item in resp.impediments
        ],
        runs_examined=resp.runs_examined,
        # An unset Timestamp arrives as seconds 0, which the screen renders as absent.
        # Forwarded rather than defaulted here: the gateway does not know when this
        # install began measuring and must not invent a horizon for it.
        examined_since_seconds=(
            resp.examined_since.seconds if resp.examined_since else 0
        ),
    )


@router.delete("/reports/{report_id}", status_code=200)
async def dismiss_impediment(
    request: Request, report_id: str,
) -> DismissImpedimentResponse:
    """Take a report an operator has dealt with off the page.

    Admin-gated by the router, unlike the WRITE that creates a report: complaining
    has to be open to every agent, while clearing the page is an operator's act on
    an operator's surface.

    A report that was already gone answers `dismissed: false` with a 200 rather than
    a 404. Two operators tidying the same page is ordinary, and the second one has
    not made a mistake — the row they wanted gone is gone.
    """
    try:
        resp = await request.app.state.grpc_pool.state.dismiss_agent_impediment(
            DismissAgentImpedimentRequest(id=report_id),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=400,
                detail=str(exc.message) or "invalid impediment id",
            ) from exc
        logger.exception("dismiss_impediment: state-service refused the dismissal")
        raise grpc_error_to_http_text(exc) from exc
    return DismissImpedimentResponse(dismissed=resp.dismissed)
