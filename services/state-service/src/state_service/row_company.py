"""Which company a project's row belongs to at the moment it is written (ADR-121)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from state_service.canonical_ids import _canonical_uuid
from state_service.models import (
    Project,
)


async def _companies_of_projects(
    session: AsyncSession, project_ids: Sequence[str | None],
) -> dict[str, str | None]:
    """Each project's company as of NOW, keyed by the id exactly as the caller wrote it.

    What this does NOT do: say which company a project belonged to before it was moved. It
    reads the present on purpose — a row owned by a project takes the project's company at the
    moment the row is written, and a later move leaves that row where it was (owner's decision
    2026-09-21, ADR-121). An id that is not a UUID, or names no project, maps to ``None``:
    no guess, and in particular never the default company.

    Why it exists: until 2026-09-21 no writer of a project-owned row named a company at all,
    and the startup pass filed every such row under the default company — 607 audit rows and
    962 analysis jobs of another company's projects on the local stand.
    """
    wanted: dict[str, str | None] = {}
    for raw in project_ids:
        if not raw or raw in wanted:
            continue
        try:
            wanted[raw] = _canonical_uuid(raw)
        except ValueError:
            wanted[raw] = None
    canonical = {pid for pid in wanted.values() if pid}
    if not canonical:
        return dict.fromkeys(wanted)
    rows = await session.execute(
        select(Project.id, Project.company_id).where(Project.id.in_(canonical)),
    )
    found = {str(pid): (str(company) if company else None) for pid, company in rows.all()}
    return {raw: found.get(pid) if pid else None for raw, pid in wanted.items()}


async def _company_of_project(session: AsyncSession, project_id: str | None) -> str | None:
    """One project's company as of now, or ``None`` — see :func:`_companies_of_projects`."""
    if not project_id:
        return None
    return (await _companies_of_projects(session, [project_id])).get(project_id)


def _project_company_column(project_id_column: Any) -> Any:  # noqa: ANN401 — a SQL expression
    """The owning project's company as a correlated scalar subquery.

    For writers that already read their parent row under ``FOR UPDATE``: the company rides the
    same round trip, and — being a subquery in the select list rather than a join — it does not
    extend the row lock to the project, which would queue every chat of a project behind one
    another.
    """
    return (
        select(Project.company_id)
        .where(Project.id == project_id_column)
        .scalar_subquery()
    )
