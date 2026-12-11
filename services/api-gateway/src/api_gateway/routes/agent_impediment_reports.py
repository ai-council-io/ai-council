"""An agent reports, in its own words, something it could not do (ADR-055).

The ACTIVE half of the impediments feature. `refused_tools` — the passive half,
read by `routes/agent_impediments.py` — is what the RUNNER observed: a tool an
unattended agent reached for and did not get. That proves an attempt and is
silent about the two things an operator must know before acting: WHY the agent
wanted it, and WHAT it did instead. Only the agent can answer either.

## Why this route is not admin-gated when its sibling is

The read is platform-admin only: it is a view of the whole deployment's health.
This write is open to any authenticated caller on purpose. The population it has
to reach is "every agent that got stuck", and an agent stuck badly enough to be
worth hearing from is the one least likely to hold an admin token. Gating the
complaint on privilege would filter out precisely the reports the feature exists
to collect.

What that costs, stated rather than left implicit: any authenticated caller can
write a row an admin will read. The row is inert — free text on a page, no side
effect anywhere — and it carries `reported_by`, so the operator weighs the source
along with the sentence. A flood is the realistic abuse, and it would be visible
on the same page rather than silent.

## The condition under which this posture must be revisited

The population argument above ("a stuck agent holds no admin token") is not the
load-bearing one. The load-bearing one is that **no automated consumer believes a
report**: a human reads it, weighs it, and acts or does not. Nothing counts it —
reports are deliberately kept out of `runs_examined` and `examined_since`, gated
by `test_a_report_joins_the_listing_without_joining_the_denominator` — nothing
routes on it, nothing silences an alert with it, nothing feeds a profile from it.

The day something downstream ACTS on these rows, the open write stops being a
question about privilege and becomes one about provenance: an input the writer
controls, believed by a machine. The fix then is not "gate it on admin" — that
would filter out the very population the feature exists for — but attestation:
recording who witnessed that the complaint is real. Whoever adds the first such
consumer owns that question, and this paragraph is here so they meet it before
the consumer ships rather than after.

Thin proxy: no logic here beyond REST-to-gRPC translation and the status mapping
below. Whether a report is worth keeping is state-service's business.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import ReportAgentImpedimentRequest
from fastapi import APIRouter, HTTPException, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.agent_impediment_reports import (
    ReportImpedimentRequest,
    ReportImpedimentResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/agent-impediments", tags=["agents"])


def _speaker(request: Request, claimed: str) -> str:
    """Who to show on the page as the author of this report.

    The agent's own words win when it supplies them, because they are the more
    useful of the two: one VM token runs many jobs, and "ticket-distill for
    AF-345" locates the run where an email only locates the machine. It is a
    CLAIM, not an identity — the field is free text an agent typed, and the page
    that renders it must not present it as verified.

    The authenticated principal is the fallback rather than the default for the
    same reason the route is unauthenticated-friendly elsewhere: an agent that
    cannot say who it is must still be able to complain.

    A host job authenticates AS the person it works for — its token is that
    owner's — so the fallback alone signed every report a distillation job filed
    with the owner's id: "SAID BY 41A10E93-…" on ten rows no person wrote (local
    stand, 2026-09-28). A job's token therefore names the job (the signed ``job``
    claim, or at least ``treeless``), and the signature says both halves: which
    job spoke, and for whom.
    """
    if claimed.strip():
        return claimed
    person = (
        getattr(request.state, "user_email", "")
        or getattr(request.state, "user_id", "")
        or ""
    )
    job = getattr(request.state, "job", "") or ""
    if job:
        return f"{job} job for {person}"
    if getattr(request.state, "treeless", False) is True:
        return f"host job for {person}"
    return person


@router.post("/reports", status_code=201)
async def report_impediment(
    request: Request, body: ReportImpedimentRequest,
) -> ReportImpedimentResponse:
    """Record what an agent says it could not do, and hand back the id."""
    try:
        resp = await request.app.state.grpc_pool.state.report_agent_impediment(
            ReportAgentImpedimentRequest(
                reported_by=_speaker(request, body.reported_by),
                project_id=body.project_id,
                subject=body.subject,
                could_not=body.could_not,
                worked_around=body.worked_around,
                would_unblock=body.would_unblock,
            ),
        )
    except GRPCError as exc:
        # INVALID_ARGUMENT is mapped even though state-service refuses nothing
        # today. A caller-fixable status that falls through to 500 reads as "the
        # server is broken" and invites a retry — the shape that cost this project
        # two dead projects when ALREADY_EXISTS fell through on create. If
        # validation is ever added downstream, its own sentence arrives here.
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=400,
                detail=str(exc.message) or "the impediment report was rejected",
            ) from exc
        logger.exception("report_impediment: state-service refused the report")
        raise grpc_error_to_http_text(exc) from exc
    return ReportImpedimentResponse(id=resp.id)
