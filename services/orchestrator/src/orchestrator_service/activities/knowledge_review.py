"""The knowledge review's in-stack steps (ADR-195, KC-2.4): the queue, the bodies, the token, the record.

## What it does not do

- It reviews nothing. The reviewer is the host ``run_knowledge_review`` job; these activities give
  it its requests, its material and its read-only token, and take back what it said.
- It applies nothing. An answer is stored on its request; the applier turns it into marks (KC-2.19).
- It stages no body bigger than one review reads (`knowledge_review.ENTRY_MAX_CHARS`): such an entry
  is named by its size, never cut — a part of an entry is not its claim.
- The checkout is not made here: the run stands it up on the review checkout road
  (`stand_up_material`, `stand_up_review_checkout`), the same one the code reviewer uses.

## What it does

- `list_due_knowledge_reviews` — which live projects hold due requests, oldest first, as many as
  one dispatch starts runs for, with the settings each run takes.
- `lease_knowledge_reviews` / `record_knowledge_review` — graph-service's queue: one run's requests
  of one line, and what the run said about each, written only while the run holds them.
- `stage_knowledge_review_bodies` — each entry's body, by name, into the run's material directory
  on the clones volume the host worker reads: bodies travel by name, never in a Temporal message.
- `stage_knowledge_review_evidence` — the diff of each code task (KC-2.19, R-KR-50): the hunks of
  what changed between the commit the entry was last checked on and the line's commit, kept to the
  changed symbols, by name beside the bodies. Here because the review clone and git are here.
- `mint_knowledge_review_token` — the reviewer's token: the project owner's identity, narrowed by
  the signed ``read_only`` claim and reading the reviewed line (``reads_branch``, R-KR-40).
- `report_knowledge_review_impediments` — the searches that failed the reviewer, into the agent
  impediments journal (System Health), as tool defects (R-KR-12).
- `drop_knowledge_review_material` — the run's bodies, gone when the run ends.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from ai_council_proto.ai_council.graph.v1 import (
    ClaimReviewComparison,
    ClaimReviewOutcome,
    GraphServiceStub,
    LeaseClaimReviewsRequest,
    LeasedClaimReview,
    ListDueClaimReviewsRequest,
    ListDueClaimReviewsResponse,
    ProjectEntityRequest,
    RecordClaimReviewOutcomesRequest,
)
from ai_council_proto.ai_council.review.v1 import (
    GetKnowledgeReviewSettingsRequest,
    KnowledgeReviewSettingsResponse,
    ReviewServiceStub,
)
from ai_council_proto.ai_council.state.v1 import ReportAgentImpedimentRequest, StateServiceStub
from ai_council_shared import knowledge_review as shared_knowledge_review
from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_JOB,
    KnowledgeReviewItem,
    KnowledgeReviewSymbol,
    KnowledgeReviewToolFailure,
)
from ai_council_shared.auth import mint_session_token
from ai_council_shared.calibration_fixture import UNMET_CAUSE, FixtureFact, facts_from_json, unmet_facts
from ai_council_shared.code_identity import code_identity, source_snapshot
from ai_council_shared.git_branches.changes import diff_hunks, last_change_base
from ai_council_shared.git_branches.clones import tree_unreadable_reason
from ai_council_shared.git_branches.diff_text import ChangedFile, DiffHunk
from ai_council_shared.grpc_client import (
    DEFAULT_GRPC_TIMEOUT_S,
    close_channel_safely,
    create_stub,
    deadline_for_budget,
    is_upstream_fault_or_connection_error,
)
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS, EVIDENCE_MAX_CHARS, program_status
from ai_council_shared.resilience import retry_with_backoff
from ai_council_shared.staging import (
    KNOWLEDGE_REVIEW_AREA,
    REVIEW_CHECKOUT_AREA,
    REVIEW_MATERIAL_AREA,
    StagingArea,
)
from ai_council_shared.work_budget import BUDGET_RESETS_AT
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from temporalio import activity
from temporalio.client import Client

from orchestrator_service.config import settings
from orchestrator_service.coordinates import repo_relative
from orchestrator_service.health import get_temporal_client
from orchestrator_service.project_listing import every_project

logger = logging.getLogger(__name__)

#: The fifth word of a run's outcome, beside the job contract's four: no worker took the job, or the
#: worker that took it does not have it. graph-service's queue returns such a request to wait
#: without spending an attempt (R-KR-36); the queue reads the same five words.
OUTCOME_UNREACHED = "unreached"

#: The lease's allowance — the run's ``start_to_close`` and, through `deadline_for_budget`, the
#: stub's deadline (case 4 of the budget convention). A lease of ten times the largest queue took
#: 6.2 s (`test_the_review_queue_at_ten_times_the_largest_volume_neo4j.py`, 2026-10-01).
KNOWLEDGE_REVIEW_LEASE_BUDGET_S = 180
#: Reading the bodies: one point read per entry, a few entries per run. Kept UNDER the generic
#: transport default, so the default deadline outlives it and Temporal's clock is the one that
#: fires — a budget at or above 120 s would need its own `deadline_for_budget`.
STAGE_BODIES_TIMEOUT_S = 90
#: Reading the diffs: one `git diff` per code task over the files of its changed symbols, in a clone
#: that already holds both commits. No RPC: the budget is git's.
STAGE_EVIDENCE_TIMEOUT_S = 120
#: One RPC each — the queue's record, the due listing, the journal, the mint, a directory removal.
RECORD_TIMEOUT_S = 60
DUE_TIMEOUT_S = 60
REPORT_TIMEOUT_S = 30
MINT_TIMEOUT_S = 30
#: Asking review-service who reviews a project's knowledge — one plain read (R-KR-38).
REVIEWER_TIMEOUT_S = 30
DROP_TIMEOUT_S = 30

#: Projects asked of the queue per dispatch before the live ones are picked: a project being
#: deleted still holds requests until its graph is purged, and must not take a run's place.
_DUE_ASKED = 100
#: The review runs in flight. The type is `KnowledgeReviewRunWorkflow`'s name, which Temporal uses as
#: its type; the workflow module imports this one, so the name is spelled here and a test holds the
#: two together.
REVIEW_RUN_WORKFLOW_TYPE = "KnowledgeReviewRunWorkflow"
_RUNNING_RUNS_QUERY = f"WorkflowType = '{REVIEW_RUN_WORKFLOW_TYPE}' AND ExecutionStatus = 'Running'"
#: The quoted part of each failed search in the journal: enough to recognise it, not a transcript.
_QUERY_EXCERPT = 200
#: The agent impediments journal's subject column (state-service `agent_impediment_report.subject`,
#: held equal by a test). The store cuts a longer subject to fit; the subject is composed to fit, so
#: every entry stays named.
IMPEDIMENT_SUBJECT_MAX_CHARS = 512


@dataclass
class DueProjectWork:
    """One live project's due work, as the queue counted it."""

    project_id: str = ""
    #: Its due requests: pending, or leased with the lease run out, and past their quiet window.
    due: int = 0


@dataclass
class DueCalibrationWork:
    """A live project's calibration whose probes wait for a run (R-KR-20)."""

    project_id: str = ""
    calibration_fqn: str = ""
    due: int = 0
    #: Of ``due``, the probes a person asked for (R-KR-53): they run past a spent daily budget.
    requested: int = 0


@dataclass
class DueKnowledgeReviews:
    """What one dispatch knows: the projects with due work, most urgent first, and the runs in
    flight (KC-2.0)."""

    #: The projects' ids in the queue's order — what firings recorded before slots read.
    projects: list[str] = field(default_factory=list)
    #: Requests one run takes at most.
    entries_per_run: int = 0
    #: The live projects holding due requests, most urgent first, and how many each holds.
    work: list[DueProjectWork] = field(default_factory=list)
    #: Ids of the review runs in flight, read from Temporal.
    running: list[str] = field(default_factory=list)
    #: Why the runs in flight could not be read; "" when they were. Unknown is not "none": the
    #: dispatch then starts nothing rather than go past the cap.
    running_unknown: str = ""
    #: Runs kept in flight at most, over every project.
    runs_in_flight: int = 0
    #: Calibrations of live projects whose probes wait for a run (R-KR-20) — never in ``work``.
    calibrations: list[DueCalibrationWork] = field(default_factory=list)
    #: ``<project>: <why>`` for every project with due work that gets no run this firing: its review
    #: is switched off, its daily budget is spent, or its settings could not be read (KC-2.18).
    held_back: list[str] = field(default_factory=list)
    #: The host's Claude account is at its limit until this moment (ISO-8601 UTC): no run starts
    #: anywhere before it, and ``held_back`` opens with why. "" — nothing holds the queue.
    held_until: str = ""


@dataclass
class KnowledgeReviewLease:
    """What one run holds: one line, the commit to check out, its requests. Empty ``items`` —
    nothing was due."""

    run_id: str = ""
    line_fqn: str = ""
    repo_id: str = ""
    branch: str = ""
    checkout_sha: str = ""
    lease_until: str = ""
    #: Gone requests the lease closed on the way: their entry or their line went away.
    closed: int = 0
    items: list[KnowledgeReviewItem] = field(default_factory=list)
    #: When ``checkout_sha`` was made, as the line's record knows it; "" — unknown.
    checkout_committed_at: str = ""
    #: What is left of the project's daily budget after this lease; None — it set none (KC-2.18).
    budget_left: int | None = None


@dataclass
class StagedBody:
    """One entry's body as staged for the run — or why it was not."""

    entry_fqn: str = ""
    #: The file's name in the run's material directory; "" when nothing was written.
    body_ref: str = ""
    #: The ``content_hash`` of the body written — what the reviewer's verdict is about.
    content_hash: str = ""
    chars: int = 0
    #: Why the body could not be read; "" when it was (a body over the limit is read and not
    #: written: ``chars`` says so).
    unreadable: str = ""
    #: When the entry was last written — a claim newer than the commit it is checked at may
    #: describe work not committed yet (KC-2.6).
    written_at: str = ""
    #: A calibration fixture whose facts do not hold in this run's checkout (KC-2.36): why — its probe
    #: is closed with it, unanswered and scored nothing. "" for an entry, or a fixture that holds.
    known_answer_lost: str = ""
    #: The entry's status when it is a program's, read off the tags of the text staged (ADR-236,
    #: decision 13): the reviewer is told it, and a plan is not marked outdated. "" for any other entry.
    program_status: str = ""


@dataclass
class StagedBodies:
    bodies: list[StagedBody] = field(default_factory=list)


@dataclass
class EvidenceFile:
    """A file of a code task's changed symbols, and where they stand on the line's commit."""

    path: str = ""
    #: ``[start, end]`` line ranges of the changed symbols on the line's commit; empty — a symbol
    #: gone from the line, or one with no place: every hunk of the file is evidence.
    ranges: list[list[int]] = field(default_factory=list)


@dataclass
class EvidenceAsk:
    """One code task's diff to stage."""

    request_fqn: str = ""
    #: The commit the entry was last checked on — the diff runs from it to the run's commit.
    from_commit: str = ""
    #: In its place, for a probe asked with a diff whose entry holds (R-KR-08): the commit the entry was
    #: written over — the diff runs from the parent of the last change of its files at or before it.
    diff_before: str = ""
    files: list[EvidenceFile] = field(default_factory=list)


@dataclass
class StagedEvidence:
    """One code task's diff as staged — or why there is none (KR-15)."""

    request_fqn: str = ""
    #: The diff's name in the run's material directory; "" — none was written.
    evidence_ref: str = ""
    #: The commit the written diff runs from — the task names it as the commit the entry was last
    #: checked at, so a probe asked with a diff (R-KR-08) reads as a live change does; "" — no diff.
    from_commit: str = ""
    #: What the diff leaves out, or why there is no diff — told to the reviewer as it stands.
    note: str = ""
    #: Why the diff is absent or shortened — one of ``EVIDENCE_*``, written on the request
    #: (``r.evidence_kind``) so the distribution of reasons is measurable; "" — not said.
    kind: str = ""


@dataclass
class StagedEvidences:
    evidence: list[StagedEvidence] = field(default_factory=list)


@dataclass
class KnowledgeReviewComparison:
    """An independent second pass set beside the first: the marks each named (R-KR-19, KC-2.19)."""

    first_by: list[str] = field(default_factory=list)
    second_by: list[str] = field(default_factory=list)
    first_actions: list[str] = field(default_factory=list)
    second_actions: list[str] = field(default_factory=list)
    agreed: bool = False


@dataclass
class KnowledgeReviewOutcomeRecord:
    """What the run says about one request — `ClaimReviewOutcome` on the wire, field for field."""

    request_fqn: str = ""
    kind: str = ""
    answer_json: str = ""
    cause: str = ""
    model: str = ""
    answered_by: list[str] = field(default_factory=list)
    reviewed_hash: str = ""
    #: The commit the answer was checked at, and when that commit was made.
    checked_sha: str = ""
    checked_committed_at: str = ""
    #: How many passes the verdict took, and the models whose pass confirmed what it hides.
    passes: int = 0
    confirmed_by: list[str] = field(default_factory=list)
    #: An independent second pass compared with the first — kept whatever the outcome.
    comparison: KnowledgeReviewComparison | None = None
    #: Who gave the first pass, and the fingerprint of the prompt it was given (R-KR-20).
    first_answered_by: list[str] = field(default_factory=list)
    prompt_identity: str = ""
    #: Why the answer waits for a person — the project's second opinion did not confirm its marks.
    held_because: list[str] = field(default_factory=list)
    #: A pair task: the content_hash of the other entry's body the reviewer read.
    other_reviewed_hash: str = ""
    #: An unreached request: when the account's limit lifts, as the client named it (ISO-8601 UTC).
    #: "" — the queue's own wait.
    resume_at: str = ""
    #: A failed request: whose failure (`FAILED_BY_INSTRUMENT` / `FAILED_BY_REVIEWER`, "" — not said)
    #: and where it happened ("worker" / "orchestrator").
    failure_kind: str = ""
    failed_in: str = ""
    #: The host worker's review code that ran this request (`code_identity`); "" — it did not run.
    worker_identity: str = ""
    #: An answer to a code task given with a diff staged beside it (R-KR-08).
    diff_shown: bool = False
    #: Which tier of the run answered it — "short" or "agent" (KR-8); "" from a worker older than
    #: the field, which asked the agent for everything.
    tier: str = ""
    #: Why a code task had no diff, or a shortened one — one of ``EVIDENCE_*`` (KR-15); "" — none was
    #: staged for it (a pair task) or the field is older than this code.
    evidence_kind: str = ""


@dataclass
class KnowledgeReviewRecordReport:
    """What the queue wrote. ``lost`` — requests the run no longer held; nothing was written for them."""

    answered: int = 0
    closed: int = 0
    retried: int = 0
    failed: int = 0
    waiting: int = 0
    lost: list[str] = field(default_factory=list)


@dataclass
class KnowledgeReviewImpediments:
    """The searches that failed one run's reviewer, and the tools it reached for and was refused."""

    project_id: str = ""
    run_id: str = ""
    branch: str = ""
    entry_titles: list[str] = field(default_factory=list)
    failures: list[KnowledgeReviewToolFailure] = field(default_factory=list)
    refused_tools: list[str] = field(default_factory=list)


# --- the queue -------------------------------------------------------------------------------


@activity.defn
async def list_due_knowledge_reviews() -> DueKnowledgeReviews:
    """The live projects holding due requests, most urgent first, and the review runs in flight."""
    answer = await _due_projects()
    state, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        live = {p.id for p in await every_project(state, include_deleting=False)}
    finally:
        await close_channel_safely(channel)
    due = [p for p in answer.projects if p.project_id in live]
    skipped = len(answer.projects) - len(due)
    if skipped:
        logger.info(
            "list_due_knowledge_reviews: %d project(s) with due requests are gone or being "
            "deleted; no run is started for them", skipped,
        )
    calibrations = [c for c in answer.calibrations if c.project_id in live]
    held, spent = await _held_back(
        {c.project_id: 0 for c in calibrations} | {p.project_id: p.taken_today for p in due},
    )
    # A spent budget holds a project's probes and its ordinary requests, never what a person asked
    # for (R-KR-53): the lease takes those outside the budget, so the run is sized to them alone.
    asked = {p.project_id: p.requested for p in due if p.project_id in spent and p.requested > 0}
    asked_probes = {c.project_id: c.requested for c in calibrations if c.project_id in spent and c.requested > 0}
    work = [
        DueProjectWork(project_id=p.project_id, due=asked.get(p.project_id, p.due))
        for p in due if p.project_id not in held or p.project_id in asked
    ]
    live, calibrating = {p.project_id for p in due}, {c.project_id for c in calibrations}
    held_back = {
        project_id: line for project_id, why in held.items()
        if (line := _what_waits(
            why, spent=project_id in spent, live=project_id in live, live_asked=project_id in asked,
            calibrating=project_id in calibrating, calibration_asked=project_id in asked_probes,
        ))
    }
    running, running_unknown = await _review_runs_in_flight()
    due_calibrations = [
        DueCalibrationWork(
            project_id=c.project_id, calibration_fqn=c.calibration_fqn,
            due=asked_probes.get(c.project_id, c.due), requested=c.requested,
        )
        for c in calibrations if c.project_id not in held or c.project_id in asked_probes
    ]
    held_lines = [f"{project_id}: {why}" for project_id, why in sorted(held_back.items())]
    if answer.held_until:
        # Every run meets the same account: one that starts before the lift learns the limit again
        # in 0.6 s, after a lease and a checkout (2026-10-13). Nothing starts — live, asked-for and
        # calibration work alike — and the firing says why, until when.
        work, due_calibrations = [], []
        held_lines.insert(0, f"every project: {answer.held_because} — no review run starts before "
                             f"{answer.held_until}")
    return DueKnowledgeReviews(
        projects=[w.project_id for w in work],
        entries_per_run=settings.knowledge_review_entries_per_run,
        work=work,
        running=running,
        running_unknown=running_unknown,
        runs_in_flight=max(0, settings.knowledge_review_runs_in_flight),
        calibrations=due_calibrations,
        held_back=held_lines,
        held_until=answer.held_until,
    )


def _what_waits(  # noqa: PLR0913 — one flag per kind of work a project holds
    why: str, *, spent: bool, live: bool, live_asked: bool, calibrating: bool, calibration_asked: bool,
) -> str:
    """The held-back line of a project held this firing — "" when nothing of it waits.

    A project held for anything but a spent budget runs nothing. One held by a spent budget still
    runs what a person asked for (R-KR-53); the line then names what waits rather than the whole
    project, because "everything waits" would be false while part of it runs.
    """
    if not spent or not (live_asked or calibration_asked):
        return why
    if calibrating and not calibration_asked:
        return f"its calibration waits: {why}"
    if live and not live_asked:
        return f"its live reviews wait: {why}"
    return ""


async def _held_back(taken_today: dict[str, int]) -> tuple[dict[str, str], set[str]]:
    """Per project that gets no run this firing, why: its review switched off, its daily budget
    spent, or its settings unread (KC-2.18) — and, apart, the projects held ONLY by a spent budget,
    whose asked-for requests still run (R-KR-53). A project held back holds no slot another could use.

    The lease enforces the budget on its own; this only keeps a project that cannot take anything
    from starting a run that would take nothing. A calibration's project missing from the due
    listing counts as nothing spent here: its lease still holds the budget.
    """
    ids = sorted(taken_today)
    answers = await asyncio.gather(
        *(knowledge_review_controls(project_id) for project_id in ids), return_exceptions=True,
    )
    held: dict[str, str] = {}
    spent: set[str] = set()
    for project_id, answer in zip(ids, answers, strict=True):
        if isinstance(answer, BaseException):
            logger.warning("Reading the knowledge review settings of %s failed", project_id, exc_info=answer)
            held[project_id] = f"its knowledge review settings could not be read: {answer}"
        elif not answer.enabled:
            held[project_id] = "its knowledge review is switched off"
        elif answer.daily_budget is not None and taken_today[project_id] >= answer.daily_budget:
            held[project_id] = (
                f"its daily budget of {answer.daily_budget} entries is spent; it starts again at "
                f"{BUDGET_RESETS_AT}"
            )
            spent.add(project_id)
    return held, spent


async def knowledge_review_controls(
    project_id: str, *, timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
) -> KnowledgeReviewer:
    """How the project's knowledge is reviewed, for a caller that is not a run: the dispatch and
    the hourly sweep (KC-2.18). Raises when review-service cannot answer — each caller decides what
    an unknown setting means for it. ``timeout`` is the transport deadline of a caller whose own
    activity carries a budget."""
    return _reviewer(await _knowledge_reviewer(project_id, timeout=timeout))


def _resolve_temporal_client() -> Client | None:
    """Seam: the worker's process-wide client (patched in tests)."""
    return get_temporal_client()


async def _review_runs_in_flight() -> tuple[list[str], str]:
    """The ids of the review runs Temporal holds as running, or why they could not be read."""
    client = _resolve_temporal_client()
    if client is None:
        return [], (
            "the orchestrator has no Temporal client, so the review runs in flight could not be "
            "read"
        )
    try:
        return [wf.id async for wf in client.list_workflows(_RUNNING_RUNS_QUERY)], ""
    except Exception as exc:  # noqa: BLE001 — unknown is reported, never read as "none running"
        logger.warning("Listing the knowledge review runs in flight failed", exc_info=True)
        return [], f"the review runs in flight could not be read from Temporal: {exc}"


@retry_with_backoff(
    max_attempts=3, min_wait=0.5, max_wait=4.0, retry_if=is_upstream_fault_or_connection_error,
)
async def _due_projects() -> ListDueClaimReviewsResponse:
    graph, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        return await graph.list_due_claim_reviews(ListDueClaimReviewsRequest(limit=_DUE_ASKED))
    finally:
        await close_channel_safely(channel)


@dataclass
class KnowledgeReviewer:
    """Who reviews a project's knowledge, as review-service read the project's setting (R-KR-38)."""

    #: The model the first pass asks for: the project's choice, else the best measured, else the
    #: installation's first (R-KR-39).
    model: str = ""
    #: Why no run can start with the project's setting — a stored model nobody offers; "" otherwise.
    unusable: str = ""
    #: Whether the project's knowledge is reviewed at all (KC-2.18, R-KR-52).
    enabled: bool = True
    #: The model a marking verdict asks for a second opinion; "" — none, the marks apply on their own
    #: (R-KR-51, KC-2.19).
    second_opinion: str = ""
    #: Entries the reviewer is given per UTC day; None — no limit (R-KR-53).
    daily_budget: int | None = None


@activity.defn
async def knowledge_reviewer_of(project_id: str) -> KnowledgeReviewer:
    """How this project's knowledge is reviewed, read before every run (R-KR-38, KC-2.18): the
    model, whether at all, the second opinion and the daily budget.

    The only producer of what a knowledge review run asks for: no dispatcher and no caller names
    it, so a choice saved a second ago applies to the next run, and the model a project measured
    best with is the one it gets when it chose none.
    """
    return _reviewer(await _knowledge_reviewer(project_id))


def _reviewer(answer: KnowledgeReviewSettingsResponse) -> KnowledgeReviewer:
    return KnowledgeReviewer(
        model=answer.model, unusable=answer.unusable_reason, enabled=answer.enabled,
        second_opinion=answer.second_opinion, daily_budget=answer.daily_budget,
    )


@retry_with_backoff(
    max_attempts=3, min_wait=0.5, max_wait=4.0, retry_if=is_upstream_fault_or_connection_error,
)
async def _knowledge_reviewer(
    project_id: str, *, timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
) -> KnowledgeReviewSettingsResponse:
    # A run's and the dispatch's read is a plain unary call with no budget in its path: the generic
    # transport deadline is the liveness guard (case 1 of the budgeted-RPC rule). The sweep reads it
    # inside its own budgeted activity and hands its deadline down (case 4).
    review, channel = create_stub(ReviewServiceStub, settings.review_service_host, timeout=timeout)
    try:
        return await review.get_knowledge_review_settings(
            GetKnowledgeReviewSettingsRequest(project_id=project_id),
        )
    finally:
        await close_channel_safely(channel)


@activity.defn
async def lease_knowledge_reviews(
    project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None = None,
) -> KnowledgeReviewLease:
    """Take the due requests of one line for ``run_id``; asked again, the same run gets the same.
    ``daily_budget`` is the project's (KC-2.18): the lease takes no more than what is left of it."""
    return await _lease(project_id, run_id, limit, lease_seconds, probes=False, daily_budget=daily_budget)


@activity.defn
async def lease_knowledge_review_probes(
    project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None = None,
) -> KnowledgeReviewLease:
    """Take a calibration's due probes (R-KR-20) — the same lease over their label.

    An activity of its own rather than a trailing flag on the live one: Temporal drops an
    activity's type hints when a call passes fewer arguments than it declares, and the live
    run's three-argument record would then decode its outcomes as plain dicts.
    """
    return await _lease(project_id, run_id, limit, lease_seconds, probes=True, daily_budget=daily_budget)


async def _lease(
    project_id: str, run_id: str, limit: int, lease_seconds: int, *, probes: bool,
    daily_budget: int | None = None,
) -> KnowledgeReviewLease:
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(KNOWLEDGE_REVIEW_LEASE_BUDGET_S),
    )
    try:
        answer = await graph.lease_claim_reviews(LeaseClaimReviewsRequest(
            project_id=project_id, run_id=run_id, limit=limit, lease_seconds=lease_seconds,
            probes=probes, daily_budget=daily_budget,
        ))
    finally:
        await close_channel_safely(channel)
    return KnowledgeReviewLease(
        run_id=answer.run_id,
        line_fqn=answer.line_fqn,
        repo_id=answer.repo_id,
        branch=answer.branch,
        checkout_sha=answer.checkout_sha,
        lease_until=answer.lease_until,
        closed=answer.closed,
        items=[_item(leased) for leased in answer.items],
        checkout_committed_at=answer.checkout_committed_at,
        budget_left=answer.budget_left,
    )


def _item(leased: LeasedClaimReview) -> KnowledgeReviewItem:
    return KnowledgeReviewItem(
        request_fqn=leased.request_fqn,
        task=leased.task,
        entry_fqn=leased.entry_fqn,
        entry_title=leased.entry_title,
        entry_type=leased.entry_type,
        entry_hash=leased.entry_hash,
        current_hash=leased.current_hash,
        content_chars=leased.content_chars,
        entry_written_at=leased.entry_written_at,
        reasons=list(leased.reasons),
        from_commit=leased.from_commit,
        diff_before=leased.diff_before,
        symbols=[
            KnowledgeReviewSymbol(
                identity=s.identity, name=s.name, kind=s.kind, file_path=s.file_path,
                start_line=s.start_line, end_line=s.end_line, fingerprint_now=s.fingerprint_now,
                fingerprint_checked=s.fingerprint_checked, present=s.present,
            )
            for s in leased.symbols
        ],
        symbols_total=leased.symbols_total,
        affected_patterns=list(leased.affected_patterns),
        other_entry_fqn=leased.other_entry_fqn,
        other_entry_title=leased.other_entry_title,
        other_entry_type=leased.other_entry_type,
        other_entry_hash=leased.other_entry_hash,
        other_content_chars=leased.other_content_chars,
        other_written_at=leased.other_written_at,
    )


@activity.defn
async def record_knowledge_review(
    project_id: str, run_id: str, outcomes: list[KnowledgeReviewOutcomeRecord],
) -> KnowledgeReviewRecordReport:
    """Write what the run said; the queue writes only what the run still holds."""
    return await _record(project_id, run_id, outcomes, probes=False)


@activity.defn
async def record_knowledge_review_probes(
    project_id: str, run_id: str, outcomes: list[KnowledgeReviewOutcomeRecord],
) -> KnowledgeReviewRecordReport:
    """Write what a calibration run said of its probes (R-KR-20); see `lease_knowledge_review_probes`."""
    return await _record(project_id, run_id, outcomes, probes=True)


#: These activities and the shared review module as their files stood when this module was imported —
#: the code the process runs until it starts again. Read at each call instead, an edit of a file under
#: a running orchestrator moved the identity of code that had not changed (KR-46).
_ACTIVITY_CODE_AS_LOADED = (source_snapshot(sys.modules[__name__]), source_snapshot(shared_knowledge_review))


def orchestrator_identity() -> str:
    """The identity of the orchestrator's review code — the run's workflow, these activities and the
    shared review module (`code_identity`). Computed here, in an activity: the workflow sandbox reads
    no files. A request the orchestrator failed for Council's own reason is asked again once this,
    or the worker's, has changed (`reopen_instrument_failures`).

    The activities and the shared module are named as the process loaded them. The workflow module is
    read at each call: the sandbox imports it again for every run, so its file is the code that runs.
    """
    # The workflow module by its name: activities do not import workflows (RF-3.1), and the digest
    # of a named module is the one the imported module would give.
    return code_identity(*_ACTIVITY_CODE_AS_LOADED, "orchestrator_service.workflows.knowledge_review")


def _wire_outcome(o: KnowledgeReviewOutcomeRecord) -> ClaimReviewOutcome:
    """One recorded outcome as the queue reads it — field for field (`ClaimReviewOutcome`)."""
    return ClaimReviewOutcome(
        request_fqn=o.request_fqn, kind=o.kind, answer_json=o.answer_json,
        cause=o.cause, model=o.model, answered_by=list(o.answered_by),
        reviewed_hash=o.reviewed_hash, other_reviewed_hash=o.other_reviewed_hash,
        checked_sha=o.checked_sha, checked_committed_at=o.checked_committed_at,
        passes=o.passes, confirmed_by=list(o.confirmed_by),
        comparison=_comparison(o.comparison), first_answered_by=list(o.first_answered_by),
        prompt_identity=o.prompt_identity, held_because=list(o.held_because),
        resume_at=o.resume_at, failure_kind=o.failure_kind, failed_in=o.failed_in,
        worker_identity=o.worker_identity, diff_shown=o.diff_shown, tier=o.tier,
        evidence_kind=o.evidence_kind,
    )


async def _record(
    project_id: str, run_id: str, outcomes: list[KnowledgeReviewOutcomeRecord], *, probes: bool,
) -> KnowledgeReviewRecordReport:
    graph, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        report = await graph.record_claim_review_outcomes(RecordClaimReviewOutcomesRequest(
            project_id=project_id, run_id=run_id, probes=probes,
            orchestrator_identity=orchestrator_identity(),
            outcomes=[_wire_outcome(o) for o in outcomes],
        ))
    finally:
        await close_channel_safely(channel)
    if report.lost:
        # The run's lease ran out before it recorded: another run may hold these now, and what
        # this one said about them is dropped rather than written over that run's work.
        logger.warning(
            "record_knowledge_review: run %s no longer held %d request(s); their outcomes were "
            "not written", run_id, len(report.lost),
        )
    return KnowledgeReviewRecordReport(
        answered=report.answered, closed=report.closed, retried=report.retried,
        failed=report.failed, waiting=report.waiting, lost=list(report.lost),
    )


def _comparison(comparison: KnowledgeReviewComparison | None) -> ClaimReviewComparison | None:
    if comparison is None:
        return None
    return ClaimReviewComparison(
        first_by=list(comparison.first_by), second_by=list(comparison.second_by),
        first_actions=list(comparison.first_actions),
        second_actions=list(comparison.second_actions), agreed=comparison.agreed,
    )


# --- the material ----------------------------------------------------------------------------


def _material_area() -> StagingArea:
    """The bodies' area on this deployment's volume — read at call time, never at import."""
    return StagingArea(Path(settings.clones_dir), KNOWLEDGE_REVIEW_AREA)


@activity.defn
async def stage_knowledge_review_bodies(  # noqa: PLR0913 — the run, its entries, its checkout and its line
    project_id: str, run_id: str, entry_fqns: list[str], checkout_segments: list[str] | None = None,
    repo_name: str = "", repo_id: str = "", branch: str = "",
) -> StagedBodies:
    """Write each entry's body, as the lease's line reads it (BR-4.4d), under ``<project>/<run>/`` by name.

    ``checkout_segments`` — the run's checkout (``<project>/<repo>/<run>``), and ``repo_name`` its
    repository's directory: a calibration fixture is staged only while the facts it rests on are in
    that checkout, the commit the reviewer reads (KC-2.36). A run that names no checkout stages no
    fixture.
    """
    area = _material_area()
    run_dir = area.contain(area.path(project_id, run_id))
    if run_dir is None:
        msg = f"the material directory for {project_id}/{run_id} resolves outside {area.root}"
        raise ValueError(msg)
    run_dir.mkdir(parents=True, exist_ok=True)
    checkout = _checkout_root(checkout_segments or [])
    graph, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    staged: list[StagedBody] = []
    try:
        for index, fqn in enumerate(entry_fqns):
            ask = ProjectEntityRequest(project_id=project_id, fqn=fqn, repo_id=repo_id, branch=branch)
            staged.append(await _stage_one(graph, ask, run_dir, f"{index}.md", checkout=checkout, repo_name=repo_name))
    finally:
        await close_channel_safely(channel)
    return StagedBodies(bodies=staged)


def _checkout_root(segments: list[str]) -> Path | None:
    """The run's checkout on this deployment's volume — None when it is not named or not there."""
    if not segments:
        return None
    area = StagingArea(Path(settings.clones_dir), REVIEW_CHECKOUT_AREA)
    tree = area.contain(area.path(*segments))
    return tree if tree is not None and tree.is_dir() else None


def _checkout_reader(root: Path, repo_name: str) -> Callable[[str], str | None]:
    """A reader of the checkout's files by the path the graph stores — None outside it or unreadable."""
    resolved_root = root.resolve()

    def read(path: str) -> str | None:
        file = (resolved_root / repo_relative(path, repo_name)).resolve()
        if not file.is_relative_to(resolved_root) or not file.is_file():
            return None
        try:
            return file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    return read


def _fixture_lost(facts: tuple[FixtureFact, ...], checkout: Path | None, repo_name: str) -> str:
    """Why a fixture's known answer does not hold in the run's checkout — "" when every fact does."""
    unmet = (
        unmet_facts(facts, _checkout_reader(checkout, repo_name)) if checkout is not None
        else ["the run named no checkout its facts could be checked in"]
    )
    return f"{UNMET_CAUSE}: {'; '.join(unmet)}" if unmet else ""


def _in_checkout_coordinates(content: str, facts: tuple[FixtureFact, ...], repo_name: str) -> str:
    """A fixture's text naming its files as the reviewer's checkout holds them (`repo_relative`)."""
    for path in dict.fromkeys(fact.path for fact in facts):
        content = content.replace(f"`{path}`", f"`{repo_relative(path, repo_name)}`")
    return content


async def _stage_one(
    graph: GraphServiceStub, ask: ProjectEntityRequest, run_dir: Path, name: str, *,
    checkout: Path | None = None, repo_name: str = "",
) -> StagedBody:
    try:
        answer = await graph.get_knowledge(ask)
    except GRPCError as exc:
        if exc.status != GRPCStatus.NOT_FOUND:
            raise
        return StagedBody(
            entry_fqn=ask.fqn,
            unreadable="the entry is no longer in the knowledge base, so there is nothing to review",
        )
    entry = json.loads(answer.json_payload or "{}")
    content = str(entry.get("content") or "")
    if "calibration_facts" in entry:
        facts = facts_from_json(entry.get("calibration_facts"))
        lost = _fixture_lost(facts, checkout, repo_name)
        if lost:
            return StagedBody(entry_fqn=ask.fqn, content_hash=entry.get("content_hash") or "", known_answer_lost=lost)
        content = _in_checkout_coordinates(content, facts, repo_name)
    body = StagedBody(
        entry_fqn=ask.fqn, content_hash=str(entry.get("content_hash") or ""), chars=len(content),
        written_at=str(entry.get("updated_at") or ""), program_status=program_status(entry.get("tags") or []),
    )
    if len(content) > ENTRY_MAX_CHARS:
        return body
    (run_dir / name).write_text(content, encoding="utf-8")
    body.body_ref = name
    return body


@activity.defn
async def stage_knowledge_review_evidence(
    project_id: str, run_id: str, repo_id: str, to_commit: str, asks: list[EvidenceAsk],
) -> StagedEvidences:
    """Write each code task's diff under ``<project>/<run>/`` beside the bodies (KC-2.19, R-KR-50).

    Read from the review clone the run's prologue has made hold both ends (`stand_up_material` per
    commit a task was checked on): the path is composed from the two ids and contained, never
    accepted. A task whose diff cannot be read is still a task — its note says why and what it was
    given instead, and the reason is recorded with the answer (`StagedEvidence.kind`, KR-15).
    Errors are data: a run is not failed over one task's evidence.
    """
    area = _material_area()
    run_dir = area.contain(area.path(project_id, run_id))
    if run_dir is None:
        msg = f"the material directory for {project_id}/{run_id} resolves outside {area.root}"
        raise ValueError(msg)
    run_dir.mkdir(parents=True, exist_ok=True)
    clones = StagingArea(Path(settings.clones_dir), REVIEW_MATERIAL_AREA)
    repo_dir = clones.contain(clones.path(project_id, repo_id))
    unreadable = (
        f"{project_id}/{repo_id} resolves outside {clones.root}" if repo_dir is None
        else tree_unreadable_reason(repo_dir)
    )
    staged = []
    for index, ask in enumerate(asks):
        if unreadable or repo_dir is None:
            staged.append(StagedEvidence(
                request_fqn=ask.request_fqn, kind=EVIDENCE_CLONE_UNREADABLE,
                note=evidence_note(EVIDENCE_CLONE_UNREADABLE, f"the review clone could not be read ({unreadable})"),
            ))
            continue
        staged.append(await _stage_evidence(repo_dir, run_dir, ask, to_commit, f"{index}.diff"))
    return StagedEvidences(evidence=staged)


#: Why a code task has no diff, or a shortened one (KR-15) — a closed set, written on the request
#: (`r.evidence_kind`) so the share of each reason is measurable. `EVIDENCE_SHOWN` is a diff staged
#: whole; `EVIDENCE_CUT` is one the cap shortened.
EVIDENCE_SHOWN: Final = "shown"
EVIDENCE_CUT: Final = "cut"
EVIDENCE_FIRST_CHECK: Final = "first_check"
EVIDENCE_SAME_COMMIT_OTHER_LINE: Final = "same_commit_other_line"
EVIDENCE_NO_LINE_CHANGE: Final = "no_line_change"
EVIDENCE_NO_FILES: Final = "no_files"
EVIDENCE_GIT_UNREADABLE: Final = "git_unreadable"
EVIDENCE_CLONE_UNREADABLE: Final = "clone_unreadable"
#: The staging activity itself failed: Council could not produce the material, and the run reviewed
#: the code task without a diff. Its own reason — naming it a clone failure would misreport a defect.
EVIDENCE_STAGING_FAILED: Final = "staging_failed"

#: The sentence every note about a missing diff ends with: what the reviewer HAS. The short call has
#: no checkout, so a note that only sends it to one is an instruction to escalate (KR-15).
_THE_BODIES: Final = (
    "The symbol bodies printed with the task are the code as it is now — judge the entry against "
    "them; a reviewer with a checkout may also read the files."
)
#: The notes whose reason needs no detail, by kind — one phrase per reason, true for both tiers.
_EVIDENCE_NOTES: Final = {
    EVIDENCE_SHOWN: "",
    EVIDENCE_FIRST_CHECK: (
        "This is the first check of the entry against the code: there is no earlier verdict to diff "
        "from, by design. " + _THE_BODIES
    ),
    EVIDENCE_NO_LINE_CHANGE: (
        "git shows no textual change to the files of these symbols between the two commits. The "
        "bodies printed with the task are the code as it is now; what the graph saw moving is not "
        "in this diff — judge from the bodies."
    ),
    EVIDENCE_NO_FILES: "The changed symbols name no file, so there is no diff to show. " + _THE_BODIES,
    EVIDENCE_SAME_COMMIT_OTHER_LINE: (
        "The entry was last checked on this very commit, on another line, so there is no diff to "
        "show. " + _THE_BODIES
    ),
}
#: The kinds whose note first names what git or Council said, then the same sentence about the bodies.
_EVIDENCE_REASONED: Final = (
    EVIDENCE_CUT, EVIDENCE_GIT_UNREADABLE, EVIDENCE_CLONE_UNREADABLE, EVIDENCE_STAGING_FAILED,
)
EVIDENCE_KINDS: Final = (*_EVIDENCE_NOTES, *_EVIDENCE_REASONED)


def evidence_note(kind: str, reason: str = "") -> str:
    """What a code task's note says for ``kind`` — the table above, or ``reason`` then the bodies.

    One sentence per reason, and every one of them says what the reviewer was given: the short call
    reads this note with no checkout beside it (KR-15). ``EVIDENCE_SHOWN`` needs no note.
    """
    if kind in _EVIDENCE_NOTES:
        return _EVIDENCE_NOTES[kind]
    said = reason.strip().rstrip(".")
    return f"{said}. {_THE_BODIES}" if said else _THE_BODIES


async def _stage_evidence(
    repo_dir: Path, run_dir: Path, ask: EvidenceAsk, to_commit: str, name: str,
) -> StagedEvidence:
    if ask.diff_before:
        found = await last_change_base(repo_dir, before=ask.diff_before, paths=[f.path for f in ask.files])
        if not found.base:
            return StagedEvidence(request_fqn=ask.request_fqn, kind=EVIDENCE_GIT_UNREADABLE,
                                  note=evidence_note(EVIDENCE_GIT_UNREADABLE, found.unreadable_reason))
        ask = replace(ask, from_commit=found.base)
    if not ask.from_commit:
        return StagedEvidence(request_fqn=ask.request_fqn, kind=EVIDENCE_FIRST_CHECK,
                              note=evidence_note(EVIDENCE_FIRST_CHECK))
    if ask.from_commit == to_commit:
        return StagedEvidence(request_fqn=ask.request_fqn, kind=EVIDENCE_SAME_COMMIT_OTHER_LINE,
                              note=evidence_note(EVIDENCE_SAME_COMMIT_OTHER_LINE))
    files = [ChangedFile(operation="modified", path=f.path) for f in ask.files if f.path]
    if not files:
        return StagedEvidence(request_fqn=ask.request_fqn, kind=EVIDENCE_NO_FILES,
                              note=evidence_note(EVIDENCE_NO_FILES))
    answer = await diff_hunks(repo_dir, base=ask.from_commit, head=to_commit, files=files)
    if answer.unreadable_reason:
        return StagedEvidence(request_fqn=ask.request_fqn, kind=EVIDENCE_GIT_UNREADABLE,
                              note=evidence_note(EVIDENCE_GIT_UNREADABLE, (
                                  f"git could not diff {ask.from_commit[:12]}..{to_commit[:12]}: "
                                  f"{answer.unreadable_reason}"
                              )))
    text, note = evidence_text(
        answer.hunks, ask.files, from_commit=ask.from_commit, to_commit=to_commit,
        cap=EVIDENCE_MAX_CHARS,
    )
    kind = EVIDENCE_CUT if note else EVIDENCE_NO_LINE_CHANGE if not text else EVIDENCE_SHOWN
    if text:
        (run_dir / name).write_text(text, encoding="utf-8")
    return StagedEvidence(
        request_fqn=ask.request_fqn, evidence_ref=name if text else "",
        from_commit=ask.from_commit if text else "", note=evidence_note(kind, note), kind=kind,
    )


def _overlaps(hunk: DiffHunk, ranges: list[list[int]]) -> bool:
    """A hunk whose new side touches one of the ranges; a hunk adds no lines past a pure removal."""
    new_lines = sum(1 for line in hunk.lines if not line.startswith("-"))
    first, last = hunk.new_start, hunk.new_start + max(new_lines, 1) - 1
    return any(first <= end and last >= start for start, end in ranges)


def evidence_text(
    hunks: tuple[DiffHunk, ...] | list[DiffHunk], files: list[EvidenceFile], *,
    from_commit: str, to_commit: str, cap: int,
) -> tuple[str, str]:
    """A code task's diff as the reviewer reads it, and what it leaves out.

    Per file, the hunks that touch a changed symbol's place on the line's commit; a file whose
    symbols have no place (gone from the line), or none of whose hunks touches them, gives all of
    its hunks. Those hunks come first, so the cap cuts the tail (KR-15). Whole hunks while they fit
    ``cap`` — a hunk is never cut, the rest is named.
    """
    chosen = _chosen_hunks(hunks, files)
    parts: list[str] = []
    used = 0
    left: dict[str, int] = {}
    current = ""
    for hunk in chosen:
        header = (
            f"--- {hunk.file_path} at {from_commit[:12]}\n+++ {hunk.file_path} at {to_commit[:12]}\n"
            if hunk.file_path != current else ""
        )
        piece = f"{header}@@ +{hunk.new_start} @@\n" + "\n".join(hunk.lines) + "\n"
        if used + len(piece) > cap:
            left[hunk.file_path] = left.get(hunk.file_path, 0) + 1
            continue
        parts.append(piece)
        used += len(piece)
        current = hunk.file_path
    note = ""
    if left:
        named = ", ".join(f"{path} ({n})" for path, n in sorted(left.items()))
        note = (
            f"the diff is longer than {cap:,} characters; {sum(left.values())} hunk(s) are left out: "
            f"{named}"
        )
    return "".join(parts), note


def _chosen_hunks(
    hunks: tuple[DiffHunk, ...] | list[DiffHunk], files: list[EvidenceFile],
) -> list[DiffHunk]:
    """The hunks the diff keeps, those touching a changed symbol first — the cap cuts the tail.

    A hunk that touches a changed symbol's place on the line's commit comes before any hunk of a
    file the entry is not about, whatever order git names the files in (KR-15).
    """
    ranges = {f.path: [list(r) for r in f.ranges] for f in files}
    near: list[DiffHunk] = []
    rest: list[DiffHunk] = []
    for path, own in _by_file(hunks).items():
        wanted = ranges.get(path, [])
        touched = [h for h in own if wanted and _overlaps(h, wanted)]
        near.extend(touched)
        if not touched:
            rest.extend(own)
    return near + rest


def _by_file(hunks: tuple[DiffHunk, ...] | list[DiffHunk]) -> dict[str, list[DiffHunk]]:
    grouped: dict[str, list[DiffHunk]] = {}
    for hunk in hunks:
        grouped.setdefault(hunk.file_path, []).append(hunk)
    return grouped


@activity.defn
async def drop_knowledge_review_material(project_id: str, run_id: str) -> None:
    """Remove the run's bodies. Its checkout is reclaimed by its own hold (the review sweep)."""
    area = _material_area()
    if not area.remove(area.path(project_id, run_id)):
        logger.warning(
            "drop_knowledge_review_material: %s/%s resolves outside %s; nothing was removed",
            project_id, run_id, area.root,
        )


# --- the reviewer's token --------------------------------------------------------------------


@activity.defn
async def mint_knowledge_review_token(
    owner_id: str, company_id: str, branch: str, ttl_seconds: int,
) -> str:
    """The reviewer's token: the owner's identity, read-only, reading ``branch`` (R-KR-40)."""
    return _mint(owner_id, company_id, branch, ttl_seconds, blind=False)


@activity.defn
async def mint_blind_knowledge_review_token(
    owner_id: str, company_id: str, branch: str, ttl_seconds: int,
) -> str:
    """The reviewer's token for a calibration run (R-KR-20): blind besides — shown none of the
    base's declared supersessions the set is built from (`ai_council_shared.blind_reading`)."""
    return _mint(owner_id, company_id, branch, ttl_seconds, blind=True)


def _mint(owner_id: str, company_id: str, branch: str, ttl_seconds: int, *, blind: bool) -> str:
    """The reviewer's token: the owner's identity, read-only, reading ``branch`` (R-KR-40).

    Minted in-stack — the orchestrator holds the deployment's signing secret, the host worker
    never sees it (ADR-055). ``role`` is always ``user``: the reviewer has no platform-admin
    bypass, whatever the owner's own role. "" when the secret or the owner is missing — the run
    then fails every request with the reason rather than reviewing without the base.
    """
    if not settings.jwt_secret or not owner_id:
        logger.error(
            "mint_knowledge_review_token: missing jwt_secret or owner_id (owner=%s)", owner_id,
        )
        return ""
    if ttl_seconds <= 0:
        msg = f"mint_knowledge_review_token: a token lifetime must be positive, got {ttl_seconds}"
        raise ValueError(msg)
    return mint_session_token(
        owner_id,
        settings.jwt_secret,
        role="user",
        company_id=company_id,
        ttl_seconds=ttl_seconds,
        job=KNOWLEDGE_REVIEW_JOB,
        read_only=True,
        reads_branch=branch,
        blind_reading=blind,
    )


# --- the journal -----------------------------------------------------------------------------


@activity.defn
async def report_knowledge_review_impediments(report: KnowledgeReviewImpediments) -> int:
    """Write the run's tool defects to the agent impediments journal; how many rows were written.

    Two rows at most, never merged: what the RUNNER saw (a tool that answered with an error, a tool
    the CLI refused) and what the REVIEWER said (a search that came back empty where it then found
    the data) are different evidence, and a reader must be able to tell which one is speaking.
    """
    observed = [f for f in report.failures if f.observed]
    declared = [f for f in report.failures if not f.observed]
    subject = _impediment_subject(report)
    rows: list[ReportAgentImpedimentRequest] = []
    if observed or report.refused_tools:
        lines = [_failure_line(f) for f in observed]
        if report.refused_tools:
            lines.append(
                "reached for tools it is not given and was refused: "
                + ", ".join(sorted(set(report.refused_tools))),
            )
        rows.append(ReportAgentImpedimentRequest(
            reported_by=f"{KNOWLEDGE_REVIEW_JOB} job (seen by its runner)",
            project_id=report.project_id, subject=subject, could_not="\n".join(lines),
        ))
    if declared:
        rows.append(ReportAgentImpedimentRequest(
            reported_by=f"{KNOWLEDGE_REVIEW_JOB} job",
            project_id=report.project_id, subject=subject,
            could_not="\n".join(_failure_line(f) for f in declared),
        ))
    if not rows:
        return 0
    state, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        for row in rows:
            await state.report_agent_impediment(row)
    finally:
        await close_channel_safely(channel)
    return len(rows)


def _impediment_subject(report: KnowledgeReviewImpediments) -> str:
    """The run and every entry it reviewed, within the journal's subject column.

    Four entry titles of this base do not always fit the column whole, and a subject cut at its end
    would drop the last entries from the panel entirely. So a title is cut only when they do not all
    fit, and then only the longest: each keeps its beginning and the mark that says it was cut. A
    subject whose run alone outgrows the column (a branch name past it) is cut at its end, marked.
    """
    titles = list(report.entry_titles)
    subject = (
        f"knowledge review of {len(titles)} entr{'y' if len(titles) == 1 else 'ies'} on "
        f"{report.branch or 'the base line'} (run {report.run_id})"
    )
    if titles:
        subject += ": "
        room = IMPEDIMENT_SUBJECT_MAX_CHARS - len(subject) - 2 * (len(titles) - 1)
        cap = _longest_title_that_fits([len(t) for t in titles], room)
        subject += "; ".join(t if len(t) <= cap else t[: cap - 1] + "…" for t in titles)
    if len(subject) > IMPEDIMENT_SUBJECT_MAX_CHARS:
        subject = subject[: IMPEDIMENT_SUBJECT_MAX_CHARS - 1] + "…"
    return subject


def _longest_title_that_fits(lengths: list[int], room: int) -> int:
    """How long a title may stay so that all of them fit in ``room`` characters.

    Shorter titles keep every character; the longer ones share what they leave equally, each at
    least two characters (one, and the mark). When everything fits, the longest title's length.
    """
    left, count = room, len(lengths)
    for length in sorted(lengths):
        if length * count > left:
            return max(2, left // count)
        left -= length
        count -= 1
    return max(lengths)


def _failure_line(failure: KnowledgeReviewToolFailure) -> str:
    query = failure.query[:_QUERY_EXCERPT] + ("…" if len(failure.query) > _QUERY_EXCERPT else "")
    return f"{failure.tool}({query}): {failure.why}"


__all__ = [
    "DROP_TIMEOUT_S",
    "DUE_TIMEOUT_S",
    "KNOWLEDGE_REVIEW_LEASE_BUDGET_S",
    "MINT_TIMEOUT_S",
    "OUTCOME_UNREACHED",
    "RECORD_TIMEOUT_S",
    "REPORT_TIMEOUT_S",
    "STAGE_BODIES_TIMEOUT_S",
    "STAGE_EVIDENCE_TIMEOUT_S",
    "DueKnowledgeReviews",
    "KnowledgeReviewImpediments",
    "KnowledgeReviewLease",
    "KnowledgeReviewOutcomeRecord",
    "KnowledgeReviewRecordReport",
    "EvidenceAsk",
    "EvidenceFile",
    "StagedBodies",
    "StagedBody",
    "StagedEvidence",
    "StagedEvidences",
    "drop_knowledge_review_material",
    "lease_knowledge_reviews",
    "list_due_knowledge_reviews",
    "mint_knowledge_review_token",
    "record_knowledge_review",
    "report_knowledge_review_impediments",
    "stage_knowledge_review_bodies",
    "stage_knowledge_review_evidence",
]
