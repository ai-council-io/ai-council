"""Knowledge review runs and their dispatch (ADR-195, KC-2.4).

## What it does not do

- It applies nothing. Every answer lands on its request; the applier turns it into marks (KC-2.19).
- It asks no open question: the reviewer is given TASKS — a code task with the diff of what changed,
  a pair task with both entries (R-KR-50). Which tasks are due is graph-service's.
- It makes no pass independent of another: the opinions come from one vendor's models (owner's
  decision Q-KR-04), which err together more often than two vendors' would.
- It reviews no entry bigger than one review reads (`ENTRY_MAX_CHARS`): such a request is closed
  by its size before anything is staged, and no model is spent on it.
- It does not decide what is due or in which order — graph-service's queue does
  (`ListDueClaimReviews`, `LeaseClaimReviews`): a change still inside the target before a backlog
  past it (KC-2.0). How many runs the substrate takes at once is the `runs_in_flight` setting,
  chosen from the substrate's measured capacity (KC-2.0).
- A request never fails for the substrate's sake: a job nobody took, or one the host worker is too
  old to have, returns the request to wait without spending an attempt (R-KR-36).

## What it does

`KnowledgeReviewDispatchWorkflow` fires on a schedule (ON by default, R-KR-37), asks which live
projects hold due requests — most urgent first — and which review runs are in flight, and starts
`KnowledgeReviewRunWorkflow` runs into the free slots, round the projects, up to `runs_in_flight`.
It does not wait for them: a slow run does not hold the next firing back. A run's id names its
project and its slot, so a project may have several runs at once; the queue's lease, a
compare-and-set per request, keeps their requests apart.

One run:

0. **read how the project is reviewed** (`knowledge_reviewer_of`, KC-2.18): switched off, the run
   takes nothing; otherwise the reviewer, the second opinion and the daily budget come from here;
1. **lease** one line's requests for this run, for as long as everything below can take, and no
   more than what is left of the project's daily budget;
2. **stand the line's tree up** on the review checkout road — the code reviewer's
   (`stand_up_material`, `stand_up_review_checkout`), at the commit the queue names;
3. **stage** the evidence by name into the run's material directory: the diff of each code task —
   the review clone first fetches every commit the run's entries were last checked on, in one call
   (`resolve_commits`) — and the bodies, a pair's other entry's too (KC-2.19);
4. **mint** the reviewer's token: the owner's identity, read-only, reading this line (R-KR-40);
5. **dispatch** ``run_knowledge_review`` to the host worker;
6. **ask again** about every verdict that marks its entry (`marks_of`) when the project names a
   second opinion (KC-2.18, R-KR-51): the same tasks, texts and tree, a model of another family,
   nothing of the first verdict in the job, one pass. The same marks confirm it; anything else, or
   a second opinion that could not be asked, leaves the first verdict standing HELD for a person
   (`unconfirmed_hold`). With no second opinion named, the marks apply on their own (KC-2.19). Every
   second pass set beside the first is recorded, whatever came of it;
7. **record** an outcome for every request it took — what the reviewer said, at which commit and
   after how many passes, or why nothing could be said — and journal the searches that failed the
   reviewer (R-KR-12);
8. **drop** the bodies, whatever happened above.

Each step that cannot stand fails every request it would have served, with the sentence that says
why; the queue retries a failure after a wait and keeps the last cause after `MAX_ATTEMPTS`.

## Failure mode

Both workflows fail fast on a replay mismatch (ADR-047 rule 4): they hold no durable state — the
lease is the queue's, it runs out by itself, and the next fire takes the requests again — and a
zombie retrying a nondeterministic task forever would stop every later fire without a word.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ActivityError, WorkflowAlreadyStartedError
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_budgets import (
        KNOWLEDGE_REVIEW_ENTRIES_PER_RUN,
        KNOWLEDGE_REVIEW_RUN_SECONDS,
    )
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        FAILED_BY_INSTRUMENT,
        FAILED_BY_REVIEWER,
        FAILED_IN_ORCHESTRATOR,
        FAILED_IN_WORKER,
        KNOWLEDGE_REVIEW_ANSWERED,
        KNOWLEDGE_REVIEW_COULD_NOT_REVIEW,
        KNOWLEDGE_REVIEW_FAILED,
        KNOWLEDGE_REVIEW_REFUSED,
        KNOWLEDGE_REVIEW_TASK_PAIR,
        KnowledgeReviewInput,
        KnowledgeReviewItem,
        KnowledgeReviewOutcome,
        KnowledgeReviewToolFailure,
        KnowledgeReviewVerdict,
    )
    from ai_council_shared.knowledge_review import (
        ENTRY_MAX_CHARS,
        PassReading,
        confirmation_models,
        is_old_base,
        marks_of,
        oversized_reason,
        settle,
        unconfirmed_hold,
    )
    from ai_council_shared.workflows.review_groups import ReviewMaterialAddress

    from orchestrator_service.activities.knowledge_review import (
        DROP_TIMEOUT_S,
        DUE_TIMEOUT_S,
        EVIDENCE_FIRST_CHECK,
        EVIDENCE_GIT_UNREADABLE,
        EVIDENCE_STAGING_FAILED,
        KNOWLEDGE_REVIEW_LEASE_BUDGET_S,
        MINT_TIMEOUT_S,
        OUTCOME_UNREACHED,
        RECORD_TIMEOUT_S,
        REPORT_TIMEOUT_S,
        REVIEWER_TIMEOUT_S,
        STAGE_BODIES_TIMEOUT_S,
        STAGE_EVIDENCE_TIMEOUT_S,
        DueCalibrationWork,
        DueKnowledgeReviews,
        DueProjectWork,
        EvidenceAsk,
        EvidenceFile,
        KnowledgeReviewComparison,
        KnowledgeReviewer,
        KnowledgeReviewImpediments,
        KnowledgeReviewLease,
        KnowledgeReviewOutcomeRecord,
        KnowledgeReviewRecordReport,
        StagedBodies,
        StagedBody,
        StagedEvidence,
        StagedEvidences,
        drop_knowledge_review_material,
        evidence_note,
        knowledge_reviewer_of,
        lease_knowledge_review_probes,
        lease_knowledge_reviews,
        list_due_knowledge_reviews,
        mint_blind_knowledge_review_token,
        mint_knowledge_review_token,
        record_knowledge_review,
        record_knowledge_review_probes,
        report_knowledge_review_impediments,
        stage_knowledge_review_bodies,
        stage_knowledge_review_evidence,
    )
    from orchestrator_service.activities.review_identity import REVIEW_IDENTITY_BUDGET_S
    from orchestrator_service.activities.review_material import (
        RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS,
        REVIEW_CHECKOUT_START_TO_CLOSE_SECONDS,
    )
    from orchestrator_service.coordinates import repo_relative
    from orchestrator_service.failure_messages import activity_reason, human_reason
    from orchestrator_service.workflows.out_of_band import (
        JOB_TOKEN_MARGIN,
        OUT_OF_BAND_PICKUP_BUDGET,
        account_limit_lifts_at,
        dispatch_worst_case,
        execute_out_of_band_activity,
        is_account_limit,
        is_out_of_date,
        is_unreached,
        is_worker_shutdown,
        job_token_ttl_seconds,
    )
    from orchestrator_service.workflows.review_prologue import (
        MATERIAL_RETRY,
        resolve_commits,
        stand_up_material,
    )

#: Types the workflow decodes from activity results, named so the sandbox imports their modules —
#: a nested field's type is resolved against its defining module, and a module the sandbox has not
#: imported leaves the workflow task failing forever (knowledge/note/abfd4e62…).
_DECODED = (
    KnowledgeReviewItem, KnowledgeReviewOutcome, KnowledgeReviewToolFailure, KnowledgeReviewVerdict,
    DueKnowledgeReviews, KnowledgeReviewLease, KnowledgeReviewRecordReport, StagedBodies, StagedBody,
    KnowledgeReviewer, StagedEvidence, StagedEvidences,
)

#: The queue's RPCs and the material are retried through a graph-service or state-service restart.
_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
_LEASE_TIMEOUT = timedelta(seconds=KNOWLEDGE_REVIEW_LEASE_BUDGET_S)
_DUE_TIMEOUT = timedelta(seconds=DUE_TIMEOUT_S)
_STAGE_TIMEOUT = timedelta(seconds=STAGE_BODIES_TIMEOUT_S)
_EVIDENCE_TIMEOUT = timedelta(seconds=STAGE_EVIDENCE_TIMEOUT_S)
_MINT_TIMEOUT = timedelta(seconds=MINT_TIMEOUT_S)
_REVIEWER_TIMEOUT = timedelta(seconds=REVIEWER_TIMEOUT_S)
_RECORD_TIMEOUT = timedelta(seconds=RECORD_TIMEOUT_S)
_REPORT_TIMEOUT = timedelta(seconds=REPORT_TIMEOUT_S)
_DROP_TIMEOUT = timedelta(seconds=DROP_TIMEOUT_S)
_CHECKOUT_TIMEOUT = timedelta(seconds=REVIEW_CHECKOUT_START_TO_CLOSE_SECONDS)
#: The checkout is written from a clone the step before has just made sure holds the commit; a
#: second attempt covers a blip, a third would only repeat a disk or git failure.
_CHECKOUT_RETRY = RetryPolicy(maximum_attempts=2)

#: The job's own budget and a margin above it, so the job's clock fires first and the run records
#: the job's own reason instead of Temporal's. The job's budget is the SUM of its two tiers (KR-8):
#: `run_knowledge_review` spends the short call and then the agent inside one activity, and a cap
#: derived from the agent alone would cut a run that had just moved from one to the other — with the
#: record saying "cancelled" where it should name the model that ran out of time (ADR-115). Held by
#: `tests/unit/test_contracts/test_the_two_tiers_of_a_knowledge_review_share_one_ceiling.py`.
_REVIEW_TIMEOUT = timedelta(seconds=KNOWLEDGE_REVIEW_RUN_SECONDS + 30)
#: One attempt: a second would spend another model run on the same entries, and the queue retries a
#: failed request itself, after a wait (`RETRY_WAITS` in graph-service).
_REVIEW_RETRY = RetryPolicy(maximum_attempts=1)
#: The passes a verdict that sets a mark may take after the first: the project's second opinion,
#: once (KC-2.18, R-KR-51, KC-2.19). The lease and the tree's hold are derived from it.
SECOND_OPINION_PASSES = 1
#: The reviewer's token outlives its job — derived from the same two objects the dispatch carries.
_REVIEW_TOKEN_TTL_S = job_token_ttl_seconds(
    start_to_close=_REVIEW_TIMEOUT, retry_policy=_REVIEW_RETRY,
)


def knowledge_review_lease_seconds() -> int:
    """How long a run holds its requests: the worst case of every step between lease and record.

    Derived from the objects each step is dispatched with — the prologue's own (identity, clone),
    the checkout's, the staging's, the mint's and the job's, its queue wait included — plus one
    `JOB_TOKEN_MARGIN` for the workflow tasks between them. A lease that ran out before the record
    has the run's answers dropped as lost; held by
    ``test_the_lease_outlives_everything_the_run_spends_before_it_records``, which reads the
    steps off a run's own history.
    """
    steps = (
        dispatch_worst_case(
            start_to_close=timedelta(seconds=REVIEW_IDENTITY_BUDGET_S), retry_policy=MATERIAL_RETRY,
        ),
        dispatch_worst_case(
            start_to_close=timedelta(seconds=RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS),
            retry_policy=MATERIAL_RETRY,
        ),
        dispatch_worst_case(start_to_close=_CHECKOUT_TIMEOUT, retry_policy=_CHECKOUT_RETRY),
        *_steps_reading_the_tree(),
    )
    return int((sum(steps, timedelta()) + JOB_TOKEN_MARGIN).total_seconds())


def _evidence_steps() -> tuple[timedelta, ...]:
    """A code task's evidence (KC-2.19): one fetch of every commit the run's entries were last
    checked on, and the diffs read from it."""
    return (
        dispatch_worst_case(
            start_to_close=timedelta(seconds=RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS),
            retry_policy=MATERIAL_RETRY,
        ),
        dispatch_worst_case(start_to_close=_EVIDENCE_TIMEOUT, retry_policy=_STATE_RETRY),
    )


def knowledge_review_tree_hold_seconds() -> int:
    """How long a run's tree is held: the worst case of every step after it stands, to the record.

    The run releases its tree itself when it is done (`release_review_checkout`); the hold is what
    ends it when the run died first. Held by ``test_the_tree_is_held_for_everything_that_reads_it``.
    """
    return int((sum(_steps_reading_the_tree(), timedelta()) + JOB_TOKEN_MARGIN).total_seconds())


def _steps_reading_the_tree() -> tuple[timedelta, ...]:
    """The steps between the tree standing up and the record: the evidence of the code tasks and
    the bodies, then every pass — its token and its job — the first and the second opinion (KC-2.6,
    KC-2.18, KC-2.19)."""
    one_pass = (
        dispatch_worst_case(start_to_close=_MINT_TIMEOUT, retry_policy=_STATE_RETRY),
        dispatch_worst_case(
            start_to_close=_REVIEW_TIMEOUT, retry_policy=_REVIEW_RETRY,
            pickup=OUT_OF_BAND_PICKUP_BUDGET,
        ),
    )
    return (
        *_evidence_steps(),
        dispatch_worst_case(start_to_close=_STAGE_TIMEOUT, retry_policy=_STATE_RETRY),
        *one_pass * (1 + SECOND_OPINION_PASSES),
    )


#: The sentence for a run whose token could not be minted — a property of the deployment.
NO_TOKEN_REASON = (
    "Council could not mint the knowledge reviewer's token, so the reviewer could not read the "
    "knowledge base. Nothing was reviewed. Next step: check that this deployment has a signing "
    "key configured"
)


#: KC-2.0: the dispatch fills free slots and returns. Firings recorded before it waited for its
#: runs, one per project, under the slotless id; they replay down that road.
SLOTS_PATCH = "knowledge-review-slots"
#: The dispatch starts a calibration's run (R-KR-20) before it fills the live slots.
CALIBRATION_PATCH = "knowledge-review-calibration"
#: The run's one road since KC-2.19, its patches deprecated with KC-2.21 (no run recorded before them
#: is open, and the knowledge review was never released): the run reads how its project is reviewed
#: before it takes anything (KC-2.18), gives the reviewer TASKS — a code task with the diff of what
#: changed since its entry was checked, a pair task with the other entry's body — and asks the
#: project's second opinion about every verdict that sets a mark (KC-2.6, KC-2.19). The roads of
#: runs recorded before — one pass, the installation's models asked twice, hiding actions weighed —
#: are gone with their requirements (R-KR-17…20).
CONFIRMATION_PATCH = "knowledge-review-confirmation"
PROJECT_CONTROLS_PATCH = "knowledge-review-project-controls"
TASK_EVIDENCE_PATCH = "knowledge-review-task-evidence"


def knowledge_review_run_id(project_id: str, slot: int = 0) -> str:
    """The run of one slot of a project: a slot runs one review at a time, a project several."""
    return f"knowledge-review-{project_id}-{slot}"


def knowledge_review_calibration_run_id(project_id: str) -> str:
    """The run that answers a calibration's probes (R-KR-20) — one at a time, over every project."""
    return f"{CALIBRATION_RUN_PREFIX}{project_id}"


#: Every calibration run's id starts so — how a dispatch tells one in flight from a live run.
CALIBRATION_RUN_PREFIX = "knowledge-review-calibration-"


def _slotless_run_id(project_id: str) -> str:
    """The run id of firings recorded before slots — replays must start what they started."""
    return f"knowledge-review-{project_id}"


def allocate_runs(
    work: Sequence[DueProjectWork], running: Collection[str], *, cap: int, entries_per_run: int,
) -> list[tuple[str, int]]:
    """The (project, slot) runs to start: free slots round the projects, most urgent first.

    Every run in flight counts against the cap, whatever its project or id scheme. A round gives
    each project one more run while it has due requests to fill it; a slot already running is not
    started again.
    """
    free = cap - len(running)
    if free <= 0 or entries_per_run < 1:
        return []
    held = {
        w.project_id: {s for s in range(cap) if knowledge_review_run_id(w.project_id, s) in running}
        for w in work
    }
    wanted = {w.project_id: min(cap, -(-w.due // entries_per_run)) for w in work}
    starts: list[tuple[str, int]] = []
    for depth in range(cap):
        for w in work:
            if free == 0:
                return starts
            slots = held[w.project_id]
            if len(slots) > depth or len(slots) >= wanted[w.project_id]:
                continue
            slot = next(s for s in range(cap) if s not in slots)
            slots.add(slot)
            starts.append((w.project_id, slot))
            free -= 1
    return starts


@dataclass
class KnowledgeReviewRunInput:
    project_id: str = ""
    #: Requests one run takes at most.
    limit: int = KNOWLEDGE_REVIEW_ENTRIES_PER_RUN
    #: Answer a calibration's probes instead of requests (R-KR-20): the same run over the other
    #: label, its reviewer reading blind to the supersessions the set is built from.
    probes: bool = False


@dataclass
class KnowledgeReviewRunResult:
    """What one run did. The per-request truth is on the requests; these are its counts."""

    run_id: str = ""
    line_fqn: str = ""
    taken: int = 0
    #: Gone requests the lease closed on the way.
    closed_gone: int = 0
    answered: int = 0
    #: Refused, or could not be reviewed.
    closed: int = 0
    retried: int = 0
    failed: int = 0
    waiting: int = 0
    #: Requests the run's lease no longer covered when it recorded: their outcomes were dropped.
    lost: int = 0
    #: The project's knowledge review is switched off: the run asked the queue for nothing (KC-2.18).
    switched_off: bool = False
    #: What is left of the project's daily budget after the lease; None — no limit.
    budget_left: int | None = None


@dataclass
class _Review:
    """What a run decided for each request it took, filled step by step."""

    outcomes: list[KnowledgeReviewOutcomeRecord] = field(default_factory=list)
    impediments: KnowledgeReviewImpediments | None = None
    #: ``(repo_id, name)`` of the tree this run asked for, once it asked — what it releases.
    tree: tuple[str, str] | None = None
    #: The fingerprint of the prompt the first pass was given, as its worker reported it (R-KR-20).
    prompt_identity: str = ""
    #: The model the first pass asks for — the project's knowledge reviewer, read for this run.
    model: str = ""
    #: The host worker's review code that answered this run, as it reported it ("" until it did).
    worker_identity: str = ""
    #: Why each code task has no diff, or a shortened one — ``EVIDENCE_*`` by request (KR-15). Kept
    #: beside the items rather than on them: the job contract the host worker reads is not changed.
    evidence_kinds: dict[str, str] = field(default_factory=dict)

    def put(  # noqa: PLR0913 — one keyword per field of the record
        self, item: KnowledgeReviewItem, kind: str, *, reading: PassReading | None = None, cause: str = "",
        reviewed_hash: str = "", checked_sha: str = "", checked_committed_at: str = "", passes: int = 0,
        confirmed_by: list[str] | None = None, comparison: KnowledgeReviewComparison | None = None,
        first_answered_by: list[str] | None = None, held_because: list[str] | None = None,
        other_reviewed_hash: str = "", resume_at: str = "", failure_kind: str = "", failed_in: str = "",
    ) -> None:
        """Record what the run decided for ``item``. ``reading`` is the pass whose word this is — its
        answer, the model asked, the models that answered and the tier (KR-8) — or None for none."""
        said = reading or PassReading()
        self.outcomes.append(KnowledgeReviewOutcomeRecord(
            request_fqn=item.request_fqn, kind=kind, answer_json=said.answer_json, cause=cause, tier=said.tier,
            model=said.model, answered_by=list(said.answered_by), reviewed_hash=reviewed_hash,
            checked_sha=checked_sha, checked_committed_at=checked_committed_at, passes=passes,
            confirmed_by=list(confirmed_by or []), comparison=comparison,
            first_answered_by=list(first_answered_by or []),
            prompt_identity=self.prompt_identity if first_answered_by is not None else "",
            held_because=list(held_because or []), other_reviewed_hash=other_reviewed_hash,
            resume_at=resume_at, failure_kind=failure_kind, failed_in=failed_in,
            worker_identity=self.worker_identity,
            diff_shown=kind == KNOWLEDGE_REVIEW_ANSWERED and bool(item.evidence_ref),
            evidence_kind=self.evidence_kinds.get(item.request_fqn, ""),
        ))

    def fail(
        self, items: list[KnowledgeReviewItem], cause: str, *,
        comparison: KnowledgeReviewComparison | None = None,
        failure_kind: str = FAILED_BY_INSTRUMENT, failed_in: str = FAILED_IN_ORCHESTRATOR,
    ) -> None:
        """Fail ``items`` — by default for Council's own reason, found here in the orchestrator: a tree
        that would not stand, bodies that were not staged, a run that came back without a verdict."""
        for item in items:
            self.put(
                item, KNOWLEDGE_REVIEW_FAILED, cause=cause, comparison=comparison,
                failure_kind=failure_kind, failed_in=failed_in,
            )

    def note_impediments(
        self, inp: KnowledgeReviewRunInput, lease: KnowledgeReviewLease, run_id: str,
        items: list[KnowledgeReviewItem], outcome: KnowledgeReviewOutcome,
    ) -> None:
        """The searches that failed a pass, and the tools it was refused — every pass's, journaled once."""
        if not (outcome.tool_failures or outcome.refused_tools):
            return
        if self.impediments is None:
            self.impediments = KnowledgeReviewImpediments(
                project_id=inp.project_id, run_id=run_id, branch=lease.branch,
                entry_titles=[item.entry_title for item in items],
            )
        self.impediments.failures.extend(outcome.tool_failures)
        self.impediments.refused_tools.extend(
            tool for tool in outcome.refused_tools if tool not in self.impediments.refused_tools
        )


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class KnowledgeReviewRunWorkflow:
    """Review one line's due requests of one project, and record an outcome for each."""

    @workflow.run
    async def run(self, inp: KnowledgeReviewRunInput) -> KnowledgeReviewRunResult:
        run_id = workflow.info().run_id
        workflow.deprecate_patch(PROJECT_CONTROLS_PATCH)
        controls = await _project_controls(inp.project_id)
        if not controls.enabled:
            return KnowledgeReviewRunResult(run_id=run_id, switched_off=True)
        # A calibration's run takes probes through activities of their own; a live run's calls are
        # what they always were (see `lease_knowledge_review_probes`).
        lease_args: list[object] = [
            inp.project_id, run_id, inp.limit, knowledge_review_lease_seconds(), controls.daily_budget,
        ]
        lease: KnowledgeReviewLease
        if inp.probes:
            lease = await workflow.execute_activity(
                lease_knowledge_review_probes, args=lease_args, start_to_close_timeout=_LEASE_TIMEOUT,
                retry_policy=_STATE_RETRY,
            )
        else:
            lease = await workflow.execute_activity(
                lease_knowledge_reviews, args=lease_args, start_to_close_timeout=_LEASE_TIMEOUT,
                retry_policy=_STATE_RETRY,
            )
        result = KnowledgeReviewRunResult(
            run_id=run_id, line_fqn=lease.line_fqn, taken=len(lease.items),
            closed_gone=lease.closed, budget_left=lease.budget_left,
        )
        if not lease.items:
            return result
        review = _Review()
        try:
            await _review(review, inp, lease, run_id, controls)
            record_args = [inp.project_id, run_id, review.outcomes]
            report: KnowledgeReviewRecordReport
            if inp.probes:
                report = await workflow.execute_activity(
                    record_knowledge_review_probes, args=record_args,
                    start_to_close_timeout=_RECORD_TIMEOUT, retry_policy=_STATE_RETRY,
                )
            else:
                report = await workflow.execute_activity(
                    record_knowledge_review, args=record_args,
                    start_to_close_timeout=_RECORD_TIMEOUT, retry_policy=_STATE_RETRY,
                )
            result.answered, result.closed, result.retried = (
                report.answered, report.closed, report.retried,
            )
            result.failed, result.waiting, result.lost = (
                report.failed, report.waiting, len(report.lost),
            )
            if review.impediments is not None:
                await _journal(review.impediments)
        finally:
            await workflow.execute_activity(
                drop_knowledge_review_material,
                args=[inp.project_id, run_id],
                start_to_close_timeout=_DROP_TIMEOUT,
                retry_policy=_STATE_RETRY,
            )
            if review.tree is not None:
                await workflow.execute_activity(
                    "release_review_checkout",
                    args=[inp.project_id, *review.tree],
                    start_to_close_timeout=_DROP_TIMEOUT,
                    retry_policy=_STATE_RETRY,
                )
        workflow.logger.info(
            "Knowledge review %s %s of %s on %s: taken=%d answered=%d closed=%d retried=%d "
            "failed=%d waiting=%d lost=%d budget_left=%s",
            "calibration run" if inp.probes else "run", run_id, inp.project_id, lease.line_fqn,
            result.taken, result.answered, result.closed, result.retried, result.failed,
            result.waiting, result.lost, result.budget_left,
        )
        return result


async def _review(
    review: _Review, inp: KnowledgeReviewRunInput, lease: KnowledgeReviewLease, run_id: str,
    controls: KnowledgeReviewer,
) -> None:
    """Every request the run took, decided: answered, closed, failed, or waiting for a worker."""
    asked: list[KnowledgeReviewItem] = []
    for item in lease.items:
        biggest = max(item.content_chars, item.other_content_chars)
        if biggest > ENTRY_MAX_CHARS:
            review.put(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, cause=oversized_reason(biggest))
        else:
            asked.append(item)
    if not asked:
        return

    if controls.unusable:
        for item in asked:
            review.put(item, OUTCOME_UNREACHED, cause=controls.unusable)
        return
    review.model = controls.model

    refusal, identity = await _stand_up_tree(review, inp.project_id, lease, run_id)
    if refusal:
        review.fail(asked, refusal)
        return

    workflow.deprecate_patch(TASK_EVIDENCE_PATCH)
    _to_the_checkout(asked, identity.get("repo_name", ""))
    review.evidence_kinds.update(await _stage_evidence(inp, lease, run_id, identity, asked))
    wanted = [item.entry_fqn for item in asked]
    wanted += [item.other_entry_fqn for item in asked if item.task == KNOWLEDGE_REVIEW_TASK_PAIR]
    try:
        # The checkout and its repository: a calibration fixture is staged only while its facts are
        # in the commit the reviewer reads (KC-2.36). Arguments only — the command is the same, so a
        # history recorded before replays unchanged.
        staged: StagedBodies = await workflow.execute_activity(
            stage_knowledge_review_bodies,
            args=[
                inp.project_id, run_id, list(dict.fromkeys(wanted)), [inp.project_id, lease.repo_id, run_id],
                identity.get("repo_name", ""), lease.repo_id, lease.branch,
            ],
            start_to_close_timeout=_STAGE_TIMEOUT,
            retry_policy=_STATE_RETRY,
        )
    except ActivityError as exc:
        review.fail(asked, (
            f"Council could not read the entries' bodies from the knowledge base: "
            f"{activity_reason(exc)}. Nothing was reviewed"
        ))
        return
    bodies = {body.entry_fqn: body for body in staged.bodies}
    sent = [item for item in asked if _place_bodies(review, item, bodies)]
    if not sent:
        return

    first = await _ask(inp, lease, run_id, identity, sent, review.model)
    if first.outcome is None:
        for item in sent:
            review.put(
                item, OUTCOME_UNREACHED if first.waiting else KNOWLEDGE_REVIEW_FAILED,
                cause=first.failure, resume_at=first.resume_at,
                # The worker's job itself failed (no outcome came back): Council's instrument.
                failure_kind="" if first.waiting else FAILED_BY_INSTRUMENT,
                failed_in="" if first.waiting else FAILED_IN_WORKER,
            )
        return
    review.note_impediments(inp, lease, run_id, sent, first.outcome)
    review.prompt_identity = first.outcome.prompt_identity
    review.worker_identity = first.outcome.worker_identity
    pending = _first_readings(review, sent, bodies, first.outcome)
    workflow.deprecate_patch(CONFIRMATION_PATCH)
    if any(settle(readings).needs_another for _, readings in pending.values()):
        await _confirm(review, inp, lease, run_id, identity, pending, controls)
    _record_settled(review, lease, bodies, pending, second_opinion=controls.second_opinion)


def _place_bodies(review: _Review, item: KnowledgeReviewItem, bodies: dict[str, StagedBody]) -> bool:
    """Point ``item`` at its staged texts — False after its request was decided instead."""
    names = [item.entry_fqn]
    if item.task == KNOWLEDGE_REVIEW_TASK_PAIR:
        names.append(item.other_entry_fqn)
    for fqn in names:
        body = bodies.get(fqn)
        if body is None:
            review.fail([item], f"the body of {fqn} was not staged, and nothing said why")
            return False
        if body.unreadable:
            review.fail([item], body.unreadable)
            return False
        if body.known_answer_lost:
            # A calibration fixture no longer true at this checkout (KC-2.36): closed with the reason,
            # never asked — an answer about it would be scored against a known answer that is not one.
            review.put(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, cause=body.known_answer_lost)
            return False
        if body.chars > ENTRY_MAX_CHARS:
            review.put(item, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, cause=oversized_reason(body.chars))
            return False
    entry, other = bodies[item.entry_fqn], bodies.get(item.other_entry_fqn, StagedBody())
    item.body_ref, item.entry_program_status = entry.body_ref, entry.program_status
    item.other_body_ref, item.other_entry_program_status = other.body_ref, other.program_status
    return True


def _to_the_checkout(items: Sequence[KnowledgeReviewItem], repo_name: str) -> None:
    """Name the code tasks' files as the run's checkout holds them (`coordinates.repo_relative`).

    The graph stores a path from the project root (`ai-council/setup.sh`); the reviewer's checkout
    and the clone the diff is read from hold one repository (`setup.sh`). Done once, before the
    diff is staged, so the diff and the task's list of symbols name the same file. Without it git
    finds no change to a path the clone does not have, and the reviewer is pointed at a file its
    checkout does not hold — every code task went without a diff until 2026-10-08.
    """
    for item in items:
        for symbol in item.symbols:
            symbol.file_path = repo_relative(symbol.file_path, repo_name)


def _evidence_files(item: KnowledgeReviewItem) -> list[EvidenceFile]:
    """The files a code task's diff reads: those of its changed symbols — or, when no symbol shows
    a change (a divergence found on older code, asked again at newer code), of every bound symbol.
    A file holding a symbol with no place on the line is read whole."""
    symbols = [s for s in item.symbols if s.changed] or list(item.symbols)
    files: dict[str, list[list[int]] | None] = {}
    for symbol in symbols:
        if not symbol.file_path:
            continue
        placed = symbol.present and symbol.start_line
        place = [symbol.start_line, symbol.end_line or symbol.start_line] if placed else None
        held = files.setdefault(symbol.file_path, [])
        if place is None or held is None:
            files[symbol.file_path] = None
        else:
            held.append(place)
    return [EvidenceFile(path=path, ranges=ranges or []) for path, ranges in sorted(files.items())]


def _unfetched_note(what: str, refusal: str) -> str:
    """Why a commit a diff needed is not in the clone — the clone's own words when it gave any."""
    return f"{what} could not be fetched{': ' + refusal if refusal else ' within the clone depth'}"


async def _stage_evidence(
    inp: KnowledgeReviewRunInput, lease: KnowledgeReviewLease, run_id: str,
    identity: dict[str, str], asked: list[KnowledgeReviewItem],
) -> dict[str, str]:
    """Stage the diff of every code task beside the bodies, or say on the task why there is none
    (KC-2.19, R-KR-50): the review clone is made to hold every commit the entries were last checked
    on — one fetch — and the diffs are read from it. The old base has no diff to stage: nothing
    changed under it, and the history since it was written is not what it is asked about (KC-3.1,
    KC-D7) — its task says so instead. A probe asked with a diff whose entry holds (R-KR-08) names the
    commit its entry was written over instead (``diff_before``): that commit is fetched, and the diff
    runs from the parent of the last change of the entry's files at or before it. Returns the reason
    each code task has no diff, or a shortened one (``EVIDENCE_*``), by request (KR-15)."""
    kinds: dict[str, str] = {}
    code = []
    for item in asked:
        if item.task == KNOWLEDGE_REVIEW_TASK_PAIR:
            continue
        if is_old_base(item.reasons):
            kinds[item.request_fqn] = EVIDENCE_FIRST_CHECK
            item.evidence_note = evidence_note(EVIDENCE_FIRST_CHECK)
            continue
        code.append(item)
    if not code:
        return kinds
    older = sorted({
        commit for i in code for commit in (i.diff_before or i.from_commit,)
        if commit and commit != lease.checkout_sha
    })
    resolvable, refusal = await resolve_commits(inp.project_id, lease.repo_id, identity, older)
    asks: list[EvidenceAsk] = []
    for item in code:
        if item.diff_before:
            if item.diff_before != lease.checkout_sha and item.diff_before not in resolvable:
                kinds[item.request_fqn] = EVIDENCE_GIT_UNREADABLE
                item.evidence_note = evidence_note(EVIDENCE_GIT_UNREADABLE, _unfetched_note(
                    "the commit the diff starts from", refusal))
                continue
            asks.append(EvidenceAsk(
                request_fqn=item.request_fqn, diff_before=item.diff_before, files=_evidence_files(item),
            ))
            continue
        if item.from_commit and item.from_commit != lease.checkout_sha and item.from_commit not in resolvable:
            kinds[item.request_fqn] = EVIDENCE_GIT_UNREADABLE
            item.evidence_note = evidence_note(EVIDENCE_GIT_UNREADABLE, _unfetched_note(
                f"the commit it was last checked on, {item.from_commit[:12]}", refusal))
            continue
        asks.append(EvidenceAsk(
            request_fqn=item.request_fqn, from_commit=item.from_commit, files=_evidence_files(item),
        ))
    if not asks:
        return kinds
    try:
        staged: StagedEvidences = await workflow.execute_activity(
            stage_knowledge_review_evidence,
            args=[inp.project_id, run_id, lease.repo_id, lease.checkout_sha, asks],
            start_to_close_timeout=_EVIDENCE_TIMEOUT,
            retry_policy=_STATE_RETRY,
        )
    except ActivityError as exc:
        for item in code:
            if not item.evidence_note:
                kinds[item.request_fqn] = EVIDENCE_STAGING_FAILED
                item.evidence_note = evidence_note(EVIDENCE_STAGING_FAILED,
                                                   f"Council could not stage the diff: {activity_reason(exc)}")
        return kinds
    by_request = {e.request_fqn: e for e in staged.evidence}
    for item in code:
        evidence = by_request.get(item.request_fqn)
        if evidence is not None:
            item.evidence_ref, item.evidence_note = evidence.evidence_ref, evidence.note
            kinds[item.request_fqn] = evidence.kind
            if item.diff_before and evidence.from_commit:
                item.from_commit = evidence.from_commit
    return kinds




async def _project_controls(project_id: str) -> KnowledgeReviewer:
    """How the project's knowledge is reviewed, read before the run takes anything (KC-2.18).

    Settings that could not be read come back as a reviewer nobody can use, with the reason: the
    run still takes its requests — without a budget, which only a read could give — and sets each
    to wait with that reason, so the queue shows why and no attempt is spent. A wait gives back
    what the take spent of the day's budget.
    """
    try:
        return await workflow.execute_activity(
            knowledge_reviewer_of, args=[project_id], start_to_close_timeout=_REVIEWER_TIMEOUT,
            retry_policy=_STATE_RETRY,
        )
    except ActivityError as exc:
        return KnowledgeReviewer(unusable=(
            f"Council could not read this project's knowledge reviewer: {activity_reason(exc)}"
        ))


@dataclass
class _Pass:
    """One pass of the reviewer: its outcome, or why there is none."""

    outcome: KnowledgeReviewOutcome | None = None
    failure: str = ""
    #: The job did not run — no worker took it, the one that did is too old to have it, the
    #: Claude account it runs under is at its limit, or the worker was stopped under it: its
    #: requests wait, attempts unspent.
    waiting: bool = False
    #: When the account's limit lifts, as the client named it — the requests wait until then.
    resume_at: str = ""


async def _ask(
    inp: KnowledgeReviewRunInput, lease: KnowledgeReviewLease, run_id: str,
    identity: dict[str, str], items: list[KnowledgeReviewItem], model: str,
) -> _Pass:
    """Mint the reviewer's token and run one pass over ``items`` with ``model``."""
    try:
        mint_args = [
            str(identity.get("owner_id", "")), str(identity.get("company_id", "")), lease.branch,
            _REVIEW_TOKEN_TTL_S,
        ]
        token: str
        if inp.probes:
            token = await workflow.execute_activity(
                mint_blind_knowledge_review_token, args=mint_args,
                start_to_close_timeout=_MINT_TIMEOUT, retry_policy=_STATE_RETRY,
            )
        else:
            token = await workflow.execute_activity(
                mint_knowledge_review_token, args=mint_args,
                start_to_close_timeout=_MINT_TIMEOUT, retry_policy=_STATE_RETRY,
            )
    except ActivityError as exc:
        return _Pass(failure=f"{NO_TOKEN_REASON} ({activity_reason(exc)})")
    if not token:
        return _Pass(failure=NO_TOKEN_REASON)
    job = KnowledgeReviewInput(
        project_id=inp.project_id, run_id=run_id, repo_id=lease.repo_id, branch=lease.branch,
        commit=lease.checkout_sha, checkout_segments=[inp.project_id, lease.repo_id, run_id],
        material_segments=[inp.project_id, run_id], items=items, model=model, mcp_token=token,
    )
    try:
        outcome: KnowledgeReviewOutcome = await execute_out_of_band_activity(
            "run_knowledge_review",
            args=[job],
            task_queue=AGENT_JOB_QUEUE,
            start_to_close_timeout=_REVIEW_TIMEOUT,
            retry_policy=_REVIEW_RETRY,
            result_type=KnowledgeReviewOutcome,
        )
    except Exception as exc:  # noqa: BLE001 — every failure becomes each request's recorded cause
        return _Pass(failure=activity_reason(exc), waiting=(
            is_unreached(exc) or is_out_of_date(exc) or is_account_limit(exc)
            or is_worker_shutdown(exc)
        ), resume_at=account_limit_lifts_at(exc))
    return _Pass(outcome=outcome)


#: The requests a run is still deciding — by request: the item and what each pass said of it.
_Pending = dict[str, tuple[KnowledgeReviewItem, list[PassReading]]]


def _first_readings(
    review: _Review,
    sent: list[KnowledgeReviewItem],
    bodies: dict[str, StagedBody],
    outcome: KnowledgeReviewOutcome,
) -> _Pending:
    """The reviewer's word on each task it was sent; a task it said nothing about failed.

    A refusal or a "could not review" closes its request here. An answer is held as the first
    reading: whether it stands alone or needs another model's opinion is `settle`'s to say.
    """
    by_request = {v.request_fqn: v for v in outcome.verdicts}
    pending: _Pending = {}
    for item in sent:
        verdict = by_request.get(item.request_fqn)
        if verdict is None:
            why = f": {outcome.problem}" if outcome.problem else ""
            review.fail([item], f"the reviewer's run returned no verdict for this entry{why}")
            continue
        said = PassReading(model=review.model, answered_by=tuple(outcome.answered_by), tier=verdict.tier)
        if verdict.outcome == KNOWLEDGE_REVIEW_ANSWERED:
            answer = verdict.answer_json
            pending[item.request_fqn] = (item, [replace(said, answer_json=answer, marks=marks_of(answer))])
        elif verdict.outcome in (KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, KNOWLEDGE_REVIEW_REFUSED):
            review.put(
                item, verdict.outcome, cause=verdict.cause, reading=said,
                reviewed_hash=bodies[item.entry_fqn].content_hash,
            )
        else:
            review.fail(
                [item], verdict.cause or "the reviewer's run failed it and gave no reason",
                failure_kind=verdict.failure_kind, failed_in=FAILED_IN_WORKER,
            )
    return pending


async def _confirm(
    review: _Review,
    inp: KnowledgeReviewRunInput,
    lease: KnowledgeReviewLease,
    run_id: str,
    identity: dict[str, str],
    pending: _Pending,
    controls: KnowledgeReviewer,
) -> None:
    """Ask the project's second opinion about each verdict that marks its entry (KC-2.18, R-KR-51).

    The same entries, bodies and tree, under the same question — nothing of the earlier verdicts
    is in the job, so the pass is blind to them by construction. One pass at most: with none named
    nothing is asked and the marks apply on their own (KC-2.19); with one of the family that already
    answered nothing is asked either, and the marks wait for a person (`unconfirmed_hold`) rather
    than fail and be asked again at the same cost; a second opinion that disagrees calls no third.
    """
    asked = [item for item, readings in pending.values() if settle(readings).needs_another]
    if not asked:
        return
    used = sorted({
        model for item in asked for reading in pending[item.request_fqn][1]
        for model in reading.answered_by
    })
    candidates = confirmation_models(
        [controls.second_opinion] if controls.second_opinion else [], used,
    )
    if not candidates:
        return
    model = candidates[0]
    result = await _ask(inp, lease, run_id, identity, asked, model)
    if result.waiting:
        for item in asked:
            review.put(item, OUTCOME_UNREACHED, cause=result.failure, resume_at=result.resume_at)
            del pending[item.request_fqn]
        return
    if result.outcome is not None:
        review.note_impediments(inp, lease, run_id, asked, result.outcome)
    for item in asked:
        pending[item.request_fqn][1].append(_reading(result, model, item))


def _reading(result: _Pass, model: str, item: KnowledgeReviewItem) -> PassReading:
    """What the second opinion said of one task — its verdict, or why it gave none."""
    if result.outcome is None:
        return PassReading(model=model, problem=f"failed: {result.failure}")
    by = tuple(result.outcome.answered_by)
    verdict = next((v for v in result.outcome.verdicts if v.request_fqn == item.request_fqn), None)
    if verdict is None:
        why = f": {result.outcome.problem}" if result.outcome.problem else ""
        return PassReading(model=model, answered_by=by, problem=f"returned no verdict for it{why}")
    if verdict.outcome != KNOWLEDGE_REVIEW_ANSWERED:
        said = verdict.outcome.replace("_", " ")
        return PassReading(
            model=model, answered_by=by,
            problem=f"answered {said}: {verdict.cause or 'no reason given'}",
        )
    return PassReading(
        model=model, answered_by=by, answer_json=verdict.answer_json,
        marks=marks_of(verdict.answer_json), tier=verdict.tier,
    )


def _record_settled(
    review: _Review, lease: KnowledgeReviewLease, bodies: dict[str, StagedBody], pending: _Pending,
    *, second_opinion: str,
) -> None:
    """Each request still being decided: the verdict that stands, or why none does.

    ``second_opinion`` is the project's (KC-2.18): a verdict it did not confirm stands held for a
    person (`unconfirmed_hold`).
    """
    for item, readings in pending.values():
        settled = settle(readings)
        comparison = (
            KnowledgeReviewComparison(
                first_by=list(readings[0].answered_by), second_by=list(readings[1].answered_by),
                first_actions=sorted(readings[0].marks), second_actions=sorted(readings[1].marks),
                agreed=settled.agreed,
            )
            if settled.agreed is not None else None
        )
        # Still wanting another opinion — none was asked (a project that names none, or one of the
        # family that answered), or the one asked disagreed and no third is called (KC-2.18): the
        # first verdict stands, held for a person when a named second opinion did not confirm it.
        stands = 0 if settled.needs_another else settled.stands
        if stands is None:
            # The passes' answers could not be settled: the reviewers' doing, not the instrument's.
            review.fail([item], settled.cause, comparison=comparison, failure_kind=FAILED_BY_REVIEWER)
            continue
        chosen = readings[stands]
        held = unconfirmed_hold(readings, second_opinion=second_opinion)
        other = bodies.get(item.other_entry_fqn) if item.task == KNOWLEDGE_REVIEW_TASK_PAIR else None
        review.put(
            item, KNOWLEDGE_REVIEW_ANSWERED, reading=chosen,
            reviewed_hash=bodies[item.entry_fqn].content_hash, checked_sha=lease.checkout_sha,
            checked_committed_at=lease.checkout_committed_at, passes=len(readings),
            confirmed_by=list(settled.confirmed_by), comparison=comparison,
            first_answered_by=list(readings[0].answered_by),
            held_because=[held] if held else [],
            other_reviewed_hash=other.content_hash if other is not None else "",
        )


async def _stand_up_tree(
    review: _Review, project_id: str, lease: KnowledgeReviewLease, run_id: str,
) -> tuple[str, dict[str, str]]:
    """The line's tree at the queue's commit, on the code reviewer's road — or why there is none."""
    if not lease.checkout_sha:
        return (
            f"the line {lease.branch or lease.line_fqn} has no commit Council knows, so there is "
            f"no code to check its entries against. Nothing was reviewed. Next step: let the "
            f"branch sweep record the line's tip, then the requests are taken again"
        ), {}
    refusal, identity = await stand_up_material(ReviewMaterialAddress(
        project_id=project_id, repo_id=lease.repo_id,
        base_sha=lease.checkout_sha, head_sha=lease.checkout_sha,
    ))
    if refusal:
        return refusal, {}
    review.tree = (lease.repo_id, run_id)
    try:
        answer = await workflow.execute_activity(
            "stand_up_review_checkout",
            args=[project_id, lease.repo_id, lease.checkout_sha, run_id,
                  float(knowledge_review_tree_hold_seconds())],
            start_to_close_timeout=_CHECKOUT_TIMEOUT,
            retry_policy=_CHECKOUT_RETRY,
        )
    except ActivityError as exc:
        return (
            f"Council could not write out the commit the entries are checked at, so the reviewer "
            f"would have had no files to read: {activity_reason(exc)}. Nothing was reviewed"
        ), {}
    reason = str(answer.get("reason", ""))
    if reason:
        return (
            f"Council could not write out the commit the entries are checked at: {reason}. "
            f"Nothing was reviewed"
        ), {}
    return "", {key: str(value) for key, value in identity.items()}


async def _journal(impediments: KnowledgeReviewImpediments) -> None:
    """Best-effort: a run whose answers are recorded is not failed for its diary entry."""
    try:
        await workflow.execute_activity(
            report_knowledge_review_impediments,
            args=[impediments],
            start_to_close_timeout=_REPORT_TIMEOUT,
            retry_policy=_STATE_RETRY,
        )
    except ActivityError:
        workflow.logger.warning(
            "Could not journal the tool defects of knowledge review run %s", impediments.run_id,
            exc_info=True,
        )


# --- the dispatch --------------------------------------------------------------------------------


@dataclass
class KnowledgeReviewDispatchInput:
    """Input of every scheduled firing — static: the settings are read by the listing activity."""


@dataclass
class KnowledgeReviewDispatchResult:
    """What one firing started and what its runs did, in counts."""

    started: int = 0
    #: Slots whose run was still going — started by an earlier firing.
    already_running: int = 0
    #: Review runs in flight when the firing looked (KC-2.0).
    running: int = 0
    #: Taken and answered by the runs a firing waited for — firings recorded before slots only; a
    #: slotted firing does not wait, and each run reports its own counts.
    taken: int = 0
    answered: int = 0
    #: ``<project>: <why>`` for every run that could not start or failed, and a listing that failed.
    errors: list[str] = field(default_factory=list)
    #: Calibration runs started (R-KR-20) — counted apart from ``started``.
    calibrations_started: int = 0
    #: ``<project>: <why>`` for every project with due work that got no run: its review switched off,
    #: its daily budget spent, or its settings unread (KC-2.18). Not an error — the project's choice.
    held_back: list[str] = field(default_factory=list)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class KnowledgeReviewDispatchWorkflow:
    """Fill the free review slots, most urgent project first, and return without waiting (KC-2.0).

    The cap is the backpressure: every firing reads the runs in flight from Temporal and starts
    only into the slots left free. When it cannot read them it starts nothing — unknown is not
    "none running".
    """

    @workflow.run
    async def run(self, inp: KnowledgeReviewDispatchInput) -> KnowledgeReviewDispatchResult:
        del inp
        result = KnowledgeReviewDispatchResult()
        try:
            due: DueKnowledgeReviews = await workflow.execute_activity(
                list_due_knowledge_reviews,
                start_to_close_timeout=_DUE_TIMEOUT,
                retry_policy=_STATE_RETRY,
            )
        except ActivityError as exc:
            # Unknown is not empty: said, and the next firing asks again.
            result.errors.append(f"could not read which projects have due reviews: "
                                 f"{activity_reason(exc)}")
            return result
        if workflow.patched(SLOTS_PATCH):
            await self._fill_slots(due, result)
            workflow.logger.info("Knowledge review dispatch: %s", result)
            return result
        runs = await asyncio.gather(*(self._one(project_id, due, result)
                                      for project_id in due.projects))
        for run in runs:
            if run is not None:
                result.taken += run.taken
                result.answered += run.answered
        workflow.logger.info("Knowledge review dispatch: %s", result)
        return result

    async def _fill_slots(
        self, due: DueKnowledgeReviews, result: KnowledgeReviewDispatchResult,
    ) -> None:
        if due.running_unknown:
            result.errors.append(f"started no review run: {due.running_unknown}")
            return
        result.running = len(due.running)
        result.held_back = list(due.held_back)
        running = set(due.running)
        # A calibration takes the first slot that is free, before the live projects divide the
        # rest: one at a time over every project, so it never holds more than one slot (R-KR-20).
        if due.calibrations and workflow.patched(CALIBRATION_PATCH):
            await self._start_calibration(due, running, result)
        starts = allocate_runs(
            due.work, running, cap=due.runs_in_flight, entries_per_run=due.entries_per_run,
        )
        for project_id, slot in starts:
            try:
                await workflow.start_child_workflow(
                    KnowledgeReviewRunWorkflow.run,
                    KnowledgeReviewRunInput(project_id=project_id, limit=due.entries_per_run),
                    id=knowledge_review_run_id(project_id, slot),
                    task_queue=workflow.info().task_queue,
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                    # The firing returns while its runs go on; the next firing counts them.
                    parent_close_policy=ParentClosePolicy.ABANDON,
                )
            except WorkflowAlreadyStartedError:
                result.already_running += 1
                continue
            except Exception as exc:  # noqa: BLE001 — one project's start must not cost the others
                workflow.logger.warning("Knowledge review run of %s did not start: %s", project_id, exc)
                result.errors.append(f"{project_id}: {human_reason(exc)}")
                continue
            result.started += 1

    async def _start_calibration(
        self, due: DueKnowledgeReviews, running: set[str], result: KnowledgeReviewDispatchResult,
    ) -> None:
        if any(run.startswith(CALIBRATION_RUN_PREFIX) for run in running):
            return
        if len(running) >= due.runs_in_flight:
            return
        calibration: DueCalibrationWork = due.calibrations[0]
        run_id = knowledge_review_calibration_run_id(calibration.project_id)
        try:
            await workflow.start_child_workflow(
                KnowledgeReviewRunWorkflow.run,
                KnowledgeReviewRunInput(
                    project_id=calibration.project_id, limit=due.entries_per_run, probes=True,
                ),
                id=run_id,
                task_queue=workflow.info().task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                parent_close_policy=ParentClosePolicy.ABANDON,
            )
        except WorkflowAlreadyStartedError:
            result.already_running += 1
            return
        except Exception as exc:  # noqa: BLE001 — a calibration that cannot start costs no live run
            workflow.logger.warning(
                "Knowledge review calibration run of %s did not start: %s", calibration.project_id, exc,
            )
            result.errors.append(f"{calibration.project_id} (calibration): {human_reason(exc)}")
            return
        running.add(run_id)
        result.calibrations_started += 1

    async def _one(
        self, project_id: str, due: DueKnowledgeReviews, result: KnowledgeReviewDispatchResult,
    ) -> KnowledgeReviewRunResult | None:
        try:
            handle = await workflow.start_child_workflow(
                KnowledgeReviewRunWorkflow.run,
                KnowledgeReviewRunInput(
                    project_id=project_id, limit=due.entries_per_run,
                ),
                id=_slotless_run_id(project_id),
                task_queue=workflow.info().task_queue,
                # One run per project at a time; a later firing may run it again.
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            )
        except WorkflowAlreadyStartedError:
            result.already_running += 1
            return None
        result.started += 1
        try:
            return await handle
        except Exception as exc:  # noqa: BLE001 — one project's run must not cost the others
            workflow.logger.warning("Knowledge review run of %s failed: %s", project_id, exc)
            result.errors.append(f"{project_id}: {human_reason(exc)}")
            return None


__all__ = [
    "CALIBRATION_PATCH",
    "CALIBRATION_RUN_PREFIX",
    "NO_TOKEN_REASON",
    "KnowledgeReviewDispatchInput",
    "KnowledgeReviewDispatchResult",
    "KnowledgeReviewDispatchWorkflow",
    "KnowledgeReviewRunInput",
    "KnowledgeReviewRunResult",
    "KnowledgeReviewRunWorkflow",
    "SLOTS_PATCH",
    "allocate_runs",
    "knowledge_review_calibration_run_id",
    "knowledge_review_lease_seconds",
    "knowledge_review_run_id",
    "knowledge_review_tree_hold_seconds",
]
