"""The journal of branch sweeps — what a pass did, after the sweep stopped waiting (AF-204).

``BranchOverlaySweepWorkflow`` used to await each project's ``SyncBranchesWorkflow``. Not out
of caution: it needed the child's RESULT, because ``overlays_deferred`` and ``overlays_dormant``
are what the per-fire budget held back, and a pass that rebuilt five overlays out of ninety
must not read as "five branches lag".

Measured on the live stand — 19 projects, one of them carrying 777 branches — a fire took
about an hour against an hourly interval, and the schedule's ``SKIP`` policy then dropped the
next fire outright. Every other project's freshness waited on the slowest.

So the sweep starts each project and walks away, the shape the analysis pipeline already uses
for the same child with the same deterministic id. The aggregate then has nowhere to live, and
this is where it goes instead: one append-only row per pass, written by the pass itself,
whatever started it. The branches screen reads the latest one, so "how fresh is this project"
stops being a question only the button can answer.

Sibling of ``seed_runs.record_seed_run`` and ``outcomes``' judging journal, and it follows
their rule: **a failed journal write must not fail the sweep that already did its work.** The
graph is written either way; what is lost is the operator's record, which is worth a log line,
not a rollback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    BranchSyncRun,
    RecordBranchSyncRunRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: Who asked for this sweep. Kept apart from any user id: "a person asked" and "which person"
#: are different questions, and the branches screen answers the first one.
TRIGGER_SWEEP = "sweep"
TRIGGER_ANALYSIS = "analysis"
TRIGGER_MANUAL = "manual"


@dataclass
class BranchSyncRunReport:
    """One pass's outcome, as the workflow measured it."""

    project_id: str = ""
    trigger: str = TRIGGER_SWEEP
    repos_synced: int = 0
    branches_upserted: int = 0
    edges_written: int = 0
    marked_deleted: int = 0
    #: What the pass ORDERED rebuilt, and how many rebuilds finished. Two numbers because
    #: they answer different questions (audit AF-256): a rebuild that failed is named in
    #: `errors` and is NOT subtracted from `ordered`, so the gap is the only place a pass
    #: that asked for ninety and completed five is visible.
    overlays_ordered: int = 0
    overlays_rebuilt: int = 0
    #: The pass had nothing to sweep — no repositories at all. Not an error (AF-255).
    nothing_to_sweep: bool = False
    overlays_deferred: int = 0
    overlays_dormant: int = 0
    #: Stale, but merged or never observed: not work, never ordered (see ``BranchSyncResult``).
    overlays_inactive: int = 0
    #: Branches the inference budget did not reach, and whether every repository was written.
    #: Two fields rather than one, and neither is an error: a pass that converged writes
    #: `converged=true, branches_pending=0`, and one that ran out writes the count it left —
    #: which is how a repository too large for a single pass is visible as PROGRESS rather
    #: than as a silent failure repeating every hour (ADR-107).
    branches_pending: int = 0
    converged: bool = True
    #: ADR-167 / ADR-168 — what the pass repaired and what it declined to conclude: anchors
    #: re-admitted onto their branch's current incarnation, stale anchors it could not decide,
    #: branches it did NOT mark deleted because the mirror could not vouch they were gone, and
    #: content-merge checks it left for the next pass. ``None`` is "not measured" — a failed
    #: pass (``_journal_failed_pass``) never ran the steps, and a 0 would claim it had.
    anchors_readmitted: int | None = None
    anchors_undecided: int | None = None
    deletions_deferred: int | None = None
    content_merges_unchecked: int | None = None
    refused: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""


def _ts(value: str) -> Timestamp | None:
    """ISO-8601 to the wire timestamp, or ``None`` when the caller left it empty."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return Timestamp(seconds=int(moment.timestamp()), nanos=0)


@activity.defn
async def record_branch_sync_run(report: BranchSyncRunReport) -> bool:
    """Append one journal row. Returns whether it landed; never raises."""
    # Case 1 of the deadline convention, decided rather than inherited. The CALLER carries a
    # budget — the workflow's `_JOURNAL_TIMEOUT`, 30 s — but it sits BELOW the generic
    # `DEFAULT_GRPC_TIMEOUT_S` (120 s), and `deadline_for_budget` never returns less than that
    # default. Deriving it would therefore produce the same 120 s, and the shorter bound —
    # Temporal's own `start_to_close` — is the one that fires. That is the right direction: the
    # journal is best-effort and must not hold the sweep open on a slow state-service.
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        run = BranchSyncRun(
            project_id=report.project_id,
            trigger=report.trigger,
            repos_synced=report.repos_synced,
            branches_upserted=report.branches_upserted,
            edges_written=report.edges_written,
            marked_deleted=report.marked_deleted,
            overlays_ordered=report.overlays_ordered,
            overlays_rebuilt=report.overlays_rebuilt,
            nothing_to_sweep=report.nothing_to_sweep,
            overlays_deferred=report.overlays_deferred,
            overlays_dormant=report.overlays_dormant,
            overlays_inactive=report.overlays_inactive,
            branches_pending=report.branches_pending,
            converged=report.converged,
            anchors_readmitted=report.anchors_readmitted,
            anchors_undecided=report.anchors_undecided,
            deletions_deferred=report.deletions_deferred,
            content_merges_unchecked=report.content_merges_unchecked,
            refused=list(report.refused),
            errors=list(report.errors),
        )
        # A missing moment leaves the field unset instead of failing the row: the message
        # refuses ``None``, and a pass lost from the journal is worse than one without a time.
        if (started := _ts(report.started_at)) is not None:
            run.started_at = started
        if (finished := _ts(report.finished_at)) is not None:
            run.finished_at = finished
        await stub.record_branch_sync_run(RecordBranchSyncRunRequest(run=run))
    except Exception as exc:
        logger.warning(
            "Could not journal the branch sweep for project %s: %s",
            report.project_id, exc, exc_info=True,
        )
        return False
    finally:
        await close_channel_safely(channel)
    return True
