"""The agent impediment RPCs: list, dismiss and report (ADR-055, ADR-091).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.state.v1 import (
    AgentImpediment as ProtoAgentImpediment,
)
from ai_council_proto.ai_council.state.v1 import (
    DismissAgentImpedimentRequest,
    DismissAgentImpedimentResponse,
    ListAgentImpedimentsRequest,
    ListAgentImpedimentsResponse,
    ReportAgentImpedimentRequest,
    ReportAgentImpedimentResponse,
)

from state_service.wire_time import _ts_or_empty

if TYPE_CHECKING:
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)


class ImpedimentRpcs:
    """``ListAgentImpediments``, ``DismissAgentImpediment`` and ``ReportAgentImpediment``."""

    _repo: StateRepository

    async def list_agent_impediments(
        self, list_agent_impediments_request: ListAgentImpedimentsRequest,
    ) -> ListAgentImpedimentsResponse:
        """What unattended host jobs reached for and did not get (ADR-055).

        Reads both ingest journals so the admin System Health page asks one question
        and gets one answer. `runs_examined` rides along because an empty list is two
        different facts — nothing was refused, or nothing has run — and a health screen
        that renders them the same way reports health it never measured.

        `examined_since` rides along for the same reason one level up: a count with no
        horizon reads as "in all our history", and the runs that predate the
        measurement are precisely the ones nobody looked at.
        """
        req = list_agent_impediments_request
        rows, examined, since = await self._repo.list_agent_impediments(req.limit)
        return ListAgentImpedimentsResponse(
            impediments=[
                ProtoAgentImpediment(
                    job=row.job,
                    source_id=row.source_id,
                    subject=row.subject,
                    refused_tools=list(row.refused_tools),
                    started_at=_ts_or_empty(row.started_at),
                    # The reported half rides the same message. `reported_by` is
                    # what tells the two apart downstream, so it must not be
                    # dropped here: without it a sentence an agent wrote and an
                    # observation nobody wrote arrive in the same shape.
                    reported_by=row.reported_by,
                    could_not=row.could_not,
                    worked_around=row.worked_around,
                    would_unblock=row.would_unblock,
                    # What a dismissal addresses. Empty on an observation, which is
                    # how the screen knows that row cannot be taken off the page.
                    report_id=row.report_id,
                )
                for row in rows
            ],
            runs_examined=examined,
            # `_ts_or_empty` renders None as an UNSET Timestamp, whose `seconds` is 0.
            # The reader must take that zero as absence: "no measured run" and "a run
            # on 1 Jan 1970" are otherwise the same bytes.
            examined_since=_ts_or_empty(since),
        )

    async def dismiss_agent_impediment(
        self, dismiss_agent_impediment_request: DismissAgentImpedimentRequest,
    ) -> DismissAgentImpedimentResponse:
        """An operator has dealt with a report and takes it off the page (ADR-055).

        `dismissed=False` for an id nothing holds — the doer's own answer, not an
        assumption by the caller. An operator clearing a page somebody else already
        cleared gets a truthful "there was nothing there", never an error.
        """
        dismissed = await self._repo.dismiss_agent_impediment(
            dismiss_agent_impediment_request.id,
        )
        logger.info(
            "dismiss_agent_impediment: %s -> dismissed=%s",
            dismiss_agent_impediment_request.id or "(no id)",
            dismissed,
        )
        return DismissAgentImpedimentResponse(dismissed=dismissed)

    async def report_agent_impediment(
        self, report_agent_impediment_request: ReportAgentImpedimentRequest,
    ) -> ReportAgentImpedimentResponse:
        """An agent's own account of something it could not do (ADR-055).

        Nothing is refused. An empty `project_id` is legal because the report that
        matters most is from an agent that could not resolve its project, and an
        empty body is legal because the agent least able to describe its problem
        is the one whose complaint must not be dropped. Validation here would
        filter out exactly the population the feature exists for.
        """
        req = report_agent_impediment_request
        report_id = await self._repo.report_agent_impediment(
            reported_by=req.reported_by,
            project_id=req.project_id,
            subject=req.subject,
            could_not=req.could_not,
            worked_around=req.worked_around,
            would_unblock=req.would_unblock,
        )
        logger.info(
            "report_agent_impediment: %s said it could not %r",
            req.reported_by or "(unnamed agent)",
            (req.could_not or "")[:120],
        )
        return ReportAgentImpedimentResponse(id=report_id)
