from __future__ import annotations

from pydantic import BaseModel


class DashboardOverviewResponse(BaseModel):
    """Aggregate counters surfaced on the / dashboard hero strip.

    Single round-trip for the UI so the four tiles never disagree
    with each other in time. The gateway fans out to state-service +
    graph-service per project; tile values are summed.

    A project that errors during the fan-out is silently skipped — the
    dashboard prefers a slightly-low count over a 500. Errors are
    logged at WARNING so operators can spot a chronically-broken
    project.

    ``major_smells`` is the count of ``:ArchSmell`` rows with
    ``severity IN ('high', 'medium')`` — the practical "smells worth
    surfacing" set. ``low`` is excluded as borderline noise; L8 never
    emits ``critical``.
    """

    total_projects: int = 0
    total_loc: int = 0
    active_analyses: int = 0
    major_smells: int = 0
