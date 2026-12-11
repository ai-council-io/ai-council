"""What unattended host jobs could not do, on the store: reported impediments, their dismissal
and markup repair, and the reader that sets them beside observed refusals (ADR-055, ADR-091).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ai_council_shared.agent_job_contract import TICKET_DISTILL_JOB
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.impediment_markup_repair import (
    REPAIR_REASON,
    REPAIRABLE_FIELDS,
    ImpedimentRepairOutcome,
    ReportRepair,
    plan_report_repair,
)
from state_service.models import (
    AgentImpedimentReport,
    AuditLog,
    DocumentIngestRun,
    TicketIngestRun,
)
from state_service.row_company import _companies_of_projects
from state_service.stored_text import _fit_to_columns


@dataclass(frozen=True)
class AgentImpedimentRow:
    """One host-job run that reached for a tool it did not get (ADR-055).

    A projection, not an ORM row: the two ingest journals name "what this run was
    about" differently (`ticket_subject` / `file_name`), and resolving that here keeps
    the difference inside the layer that owns the schemas.
    """

    job: str
    source_id: str
    subject: str
    refused_tools: list[str]
    started_at: datetime
    #: Empty on an OBSERVED refusal; the agent's name on a REPORTED one. This is
    #: the field a reader branches on, and the two kinds are never merged: an
    #: observation nobody wrote and a sentence somebody wrote are different
    #: evidence, and only the second can carry a reason.
    reported_by: str = ""
    could_not: str = ""
    worked_around: str = ""
    would_unblock: str = ""
    #: The stored report's own id, EMPTY on an observation. It is what a dismissal
    #: addresses, so the emptiness also says a row CANNOT be dismissed: an
    #: observation is derived from a journal row and would be recomputed on the next
    #: read, which would look to an operator like a dismissal that did not take.
    report_id: str = ""


class ImpedimentStorage:
    """The agent_impediment_report rows and the impediment reader, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def report_agent_impediment(
        self,
        *,
        reported_by: str,
        project_id: str,
        subject: str,
        could_not: str,
        worked_around: str,
        would_unblock: str,
    ) -> str:
        """Store an agent's own account of something it could not do.

        Append-only and never deduplicated — a decision, not an omission. An agent
        that complains twice about the same wall is reporting something real, that
        it hit it again, and collapsing those would turn a recurring impediment
        into one old row. The cost of this direction is a duplicate line on a
        panel; the cost of the other is losing the frequency, which is the part an
        operator acts on.

        Nothing is refused: a report with every field empty is still a report, and
        refusing it would drop the complaint of the agent least able to describe its
        own problem. A field longer than its column is stored cut to fit and marked
        (`_fit_to_columns`) — before, it failed the whole report with the database's
        own error, and a knowledge review run's searches never reached the panel.
        """
        async with self._session_factory() as session:
            row = AgentImpedimentReport(**_fit_to_columns(AgentImpedimentReport, {
                "reported_by": reported_by,
                "project_id": project_id,
                "subject": subject,
                "could_not": could_not,
                "worked_around": worked_around,
                "would_unblock": would_unblock,
            }))
            session.add(row)
            await session.commit()
            return row.id

    async def dismiss_agent_impediment(self, report_id: str) -> bool:
        """Remove one report an operator has dealt with. False if it was already gone.

        A hard delete rather than a `dismissed_at` column, and that is a decision.
        The row's whole value is that somebody has to look at it; once looked at, a
        retained copy would only make the honest question — "is anything outstanding?"
        — need a filter to answer, and a filter that can be forgotten is how a page
        starts showing handled work again.

        Only REPORTS are dismissible. An observation is derived from an ingest
        journal on every read, so deleting one here would achieve nothing and reappear
        — worse than refusing, because it looks like it worked.

        Returning False rather than raising is deliberate: two operators clearing the
        same page is normal, and an error on the second would teach them the page is
        broken when it is merely already tidy.
        """
        if not report_id:
            return False
        async with self._session_factory() as session:
            row = await session.get(AgentImpedimentReport, report_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def repair_impediment_markup(self) -> ImpedimentRepairOutcome:
        """Take the markup of the call that wrote a report out of its fields (ADR-144).

        What `plan_report_repair` decides — see that module for what is set aside and why. Every
        repaired row gets an audit row in the SAME transaction, carrying the report as it was and
        every value its own columns won over: the pass is reversible from `audit_log`, and a repair
        that cannot be recorded does not happen. Rows are locked for the pass so an operator
        dismissing one meanwhile waits for it instead of racing it.
        """
        fields = [getattr(AgentImpedimentReport, name) for name in REPAIRABLE_FIELDS]
        repaired: list[ReportRepair] = []
        async with self._session_factory() as session:
            rows = (await session.execute(
                select(AgentImpedimentReport)
                .where(or_(*[field.contains("</") for field in fields]))
                .with_for_update(),
            )).scalars().all()
            owners: dict[str, str] = {}
            for row in rows:
                plan = plan_report_repair(
                    {"id": row.id, **{name: getattr(row, name) for name in REPAIRABLE_FIELDS}},
                )
                if plan is None:
                    continue
                for name, value in plan.after.items():
                    if value != plan.before[name]:
                        setattr(row, name, value)
                owners[row.id] = row.project_id
                repaired.append(plan)
            if repaired:
                companies = await _companies_of_projects(session, list(owners.values()))
                session.add_all([
                    AuditLog(
                        entity_type="agent_impediment_report",
                        entity_id=plan.report_id,
                        action="update",
                        project_id=owners[plan.report_id] or None,
                        company_id=companies.get(owners[plan.report_id]),
                        payload_before=plan.before,
                        payload_after={
                            **plan.after, "reason": REPAIR_REASON,
                            # What the report's own column won over, as written — absent when
                            # every value written inside a field landed.
                            **({"discarded": [
                                {"parameter": name, "value": value} for name, value in plan.discarded
                            ]} if plan.discarded else {}),
                        },
                    )
                    for plan in repaired
                ])
            await session.commit()
        return ImpedimentRepairOutcome(repaired=tuple(repaired))

    async def list_agent_impediments(
        self, limit: int,
    ) -> tuple[list[AgentImpedimentRow], int, datetime | None]:
        """Recent host-job runs that were refused a tool, plus what was examined.

        ``runs_examined`` counts only rows that COULD have answered — a run written
        before the column existed carries NULL and is skipped, so an install whose whole
        history predates the measurement reports 0 examined and the panel says
        "unmeasured" instead of "clean".

        The third value is the HORIZON that count covers: the oldest run in the examined
        population, or ``None`` when nothing could answer. It is taken over the same
        rows the denominator counts, never over every row scanned — an unmeasured 2026
        row setting the horizon would date the measurement to a day nothing was
        measured, which is the cell-level lie NULL was introduced to stop, moved up to
        the listing. Nothing downstream can derive it, because the rows that could not
        answer never leave this method.

        Returns ``(rows, runs_examined, examined_since)`` newest first. The rows are projected HERE
        rather than handed on as ORM objects: which column means "what this run was
        about" is a fact about each journal's own schema — ``ticket_subject`` on one,
        ``file_name`` on the other — and the servicer has no business knowing it.

        ## Why the count travels with the list

        An empty list says two different things — every recent run got what it asked
        for, and no job has run at all — and the admin screen reading this renders them
        identically unless it is told the denominator. That is the same failure
        `a-metric-that-cannot-be-computed-says-so` was written for, one hop upstream of
        the surface.

        ## Why the window is per-table and then merged

        Each journal is scanned over its own newest ``limit`` rows (both have an index
        on ``started_at``) and the two are merged afterwards. A SQL UNION with one
        ORDER BY would be tidier and would make ``runs_examined`` a lie: it would count
        the rows the union returned rather than the rows looked at, and those differ
        exactly when one journal is busy and the other is idle — which is the ordinary
        state of a deployment using one of the two integrations.
        """
        window = limit if limit > 0 else 200
        examined = 0
        oldest_examined: datetime | None = None
        found: list[AgentImpedimentRow] = []
        async with self._session_factory() as session:
            ticket_rows = await session.execute(
                select(TicketIngestRun)
                .order_by(TicketIngestRun.started_at.desc())
                .limit(window),
            )
            for row in ticket_rows.scalars().all():
                # NULL is a run that predates the measurement. Counting it would put a
                # row that could never answer into the denominator, and the panel would
                # then report health over rows nothing ever looked at — measured on the
                # first live load, with 104 backfilled rows.
                if row.refused_tools is None:
                    continue
                examined += 1
                if row.started_at is not None and (
                    oldest_examined is None or row.started_at < oldest_examined
                ):
                    oldest_examined = row.started_at
                if row.refused_tools:
                    found.append(
                        AgentImpedimentRow(
                            job=TICKET_DISTILL_JOB,
                            source_id=row.source_id,
                            subject=row.ticket_subject,
                            refused_tools=list(row.refused_tools),
                            started_at=row.started_at,
                        ),
                    )
            doc_rows = await session.execute(
                select(DocumentIngestRun)
                .order_by(DocumentIngestRun.started_at.desc())
                .limit(window),
            )
            for row in doc_rows.scalars().all():
                if row.refused_tools is None:  # see the ticket branch above
                    continue
                examined += 1
                if row.started_at is not None and (
                    oldest_examined is None or row.started_at < oldest_examined
                ):
                    oldest_examined = row.started_at
                if row.refused_tools:
                    found.append(
                        AgentImpedimentRow(
                            job="document_ingest",
                            source_id=row.source_id,
                            subject=row.file_name,
                            refused_tools=list(row.refused_tools),
                            started_at=row.started_at,
                        ),
                    )
            # The REPORTED half. Read in the same session and merged into the same
            # list on purpose: the admin asks one question ("what could the
            # unattended agents not do?") and two lists would make them interleave
            # by hand. What is NOT merged is the meaning — a report keeps
            # `reported_by` non-empty, and the surface branches on that.
            #
            # Reports are NOT counted in `examined`, and that is the load-bearing
            # part. `examined` is the denominator for "how many runs could have
            # shown a refusal", and a report is not a run: adding them would
            # inflate the denominator with rows that were never a chance for the
            # runner to observe anything, which is the exact defect the NULLABLE
            # column was introduced to end. For the same reason a report does not
            # move `examined_since`.
            report_rows = await session.execute(
                select(AgentImpedimentReport)
                .order_by(AgentImpedimentReport.reported_at.desc())
                .limit(window),
            )
            for report in report_rows.scalars().all():
                found.append(
                    AgentImpedimentRow(
                        job=report.reported_by,
                        source_id=report.project_id,
                        subject=report.subject,
                        refused_tools=[],
                        started_at=report.reported_at,
                        reported_by=report.reported_by,
                        could_not=report.could_not,
                        worked_around=report.worked_around,
                        would_unblock=report.would_unblock,
                        report_id=report.id,
                    ),
                )
        found.sort(key=lambda r: r.started_at, reverse=True)
        if limit > 0:
            found = found[:limit]
        return found, examined, oldest_examined
