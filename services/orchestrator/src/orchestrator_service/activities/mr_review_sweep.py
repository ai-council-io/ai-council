"""Temporal activities for the MR-review sweep (step 6 of the review plan).

Eight narrow activities so the workflow can give each its own retry policy, the
same shape as ``activities/task_mr_poll.py``. The sixth, `record_mr_sweep`, writes
what each look saw for the review page (ADR-147) — the sweep's output used to live
only in Temporal's history, where no administrator reads it. The last two serve the
review requests people left (ADR-184): `list_open_review_requests` reads them, oldest
first and bounded, and `settle_review_request` writes down what became of each.

**What this sweep is NOT.** ``task_mr_poll`` walks Council's own TASKS and asks
what happened to the merge requests they created. This one walks watched
PROJECTS and asks what merge requests exist at all — including ones a colleague
opened from the forge's own UI, which nothing in Council knows about, and which
are exactly the population a watcher wants reviewed. The two share a forge and
nothing else.

## What this module does NOT do

* It does not decide WHETHER a merge request needs reviewing. Every one of these
  activities answers one question and returns; the comparison against the
  watermark, the window on `mr_watch_enabled_at` and the ordering live in the
  workflow, where they are replayable and visible in one place.
* It does not observe the run it dispatches. `dispatch_mr_review` returns the
  moment review-service has a handle; whether the review found anything is that
  run's own business, and waiting here would make one tick's length depend on a
  model.
* It cannot tell an EXPIRED forge credential from a repository with no open
  merge requests when the forge answers normally to both. What it can and does
  separate is "we could not ask" from "we asked and there are none" — see
  `OpenMrsResult`.

## The error model, and why two counts rather than one

A sweep that found no open merge requests and a sweep whose forge call failed
are DIFFERENT facts and must not share a channel. `branch_sync_run` paid for
that lesson: 196 of ~200 of its error rows turned out to be "this project has no
repositories" — a project's state filed as a failed pass, so the operator
surface would have opened on a list of false alarms with the two real failures
buried under them.

So:

* state-service calls are the sweep's source of truth — failures propagate and
  Temporal retries;
* forge and review failures degrade PER REPOSITORY / PER MERGE REQUEST and carry
  their cause, never an empty list. `OpenMrsResult.error` non-empty means "we
  could not ask"; an empty `mrs` with an empty `error` means "we asked and there
  are none".

## Transport deadlines: case 1 of the budgeted-RPC rule, deliberately

Every call here is a single unary round trip under a caller allowance SHORTER
than the generic 120 s default (the workflow's `start_to_close_timeout`s are
15-60 s), so the four-case rule lands on case 1 and `create_stub` takes the
default. Declaring a `*_BUDGET_S` for these would be decorative —
`deadline_for_budget` never goes BELOW the default, so the number would change
nothing — and Temporal's own cap already fires first, which is the ordering the
rule is after.

This holds because `ReviewBranch` DISPATCHES: it answers the two questions that
cost a round trip each (is this deployment wired, does the graph know this line)
and hands back a handle, leaving the clone and the model inside the run. If that
ever becomes a call that waits, this paragraph is wrong and the module needs a
budget.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ai_council_proto.ai_council.forge.v1 import (
    ForgeServiceStub,
    ListOpenMRsRequest,
)
from ai_council_proto.ai_council.review.v1 import (
    ReviewBranchRequest,
    ReviewNotStarted,
    ReviewServiceStub,
)
from ai_council_proto.ai_council.state.v1 import (
    ListMrReviewWatermarksRequest,
    ListOpenReviewRequestsRequest,
    ListProjectsForMrWatchRequest,
    MrSweepMergeRequest,
    MrSweepOutcome,
    MrSweepRepository,
    MrSweepRepositoryState,
    RecordMrSweepRequest,
    ReviewRequestClosure,
    SettleReviewRequestRequest,
    StampMrReviewDispatchedRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: How many open merge requests one repository may contribute to a single tick.
#: A bound rather than a page loop, so a pathological repository cannot make one
#: tick unbounded. The forge lists the most recently UPDATED first, so a merge
#: request that received a push — the one with a new head to judge — surfaces
#: within the bound; an untouched one beyond it is not seen at all. That is why a
#: listing that reached the bound says so (`OpenMrsResult.capped`) rather than
#: passing for the whole set.
_OPEN_MR_LIMIT = 100


@dataclass
class RepoToSweep:
    """One repository of a watched project, as the forge needs to be asked."""

    repo_id: str = ""
    provider: str = ""
    provider_repo_id: str = ""


@dataclass
class WatchedProjectToSweep:
    """One project somebody explicitly asked to have its merge requests watched."""

    project_id: str = ""
    name: str = ""
    #: Whose forge credential the sweep acts under. Empty means the sweep cannot
    #: ask the forge anything about this project, and the workflow must say so
    #: rather than report "no merge requests".
    owner_id: str = ""
    #: The moment watching began, on the SERVER's clock. Merge requests opened
    #: before it are not this watcher's business — that is what makes enabling
    #: the switch cheap on a repository with a hundred open merge requests.
    mr_watch_enabled_at: int = 0
    repositories: list[RepoToSweep] = field(default_factory=list)


@dataclass
class OpenMr:
    """One open merge request, with the head the watermark is compared against."""

    provider_mr_id: str = ""
    number: int = 0
    source_branch: str = ""
    head_sha: str = ""
    created_at: int = 0
    web_url: str = ""
    title: str = ""
    #: The line the forge-service says this merge request is reviewed on, and whether it was
    #: opened from a fork (ADR-181) — carried as the forge-service sent them. The workflow picks
    #: the line with `ai_council_shared.merge_request_lines.listed_line`, which reads a history
    #: recorded before these fields (both empty) as the source branch it always was.
    line: str = ""
    source_is_fork: bool = False


@dataclass
class OpenMrsResult:
    """What one repository answered, and — if it did not — why.

    `error` non-empty means the forge could not be asked. An empty `mrs` with an
    empty `error` means it was asked and there are none. Collapsing the two would
    make an expired credential read as a quiet repository.
    """

    repo_id: str = ""
    mrs: list[OpenMr] = field(default_factory=list)
    error: str = ""
    #: The forge returned as many as the sweep asks for, so there may be more open
    #: than `mrs` holds. False on a history recorded before the field existed.
    capped: bool = False


@dataclass
class MrWatermark:
    """A head that has already cost model time."""

    repo_id: str = ""
    provider_mr_id: str = ""
    reviewed_head_sha: str = ""


@dataclass
class DispatchResult:
    """What the review service said when asked to review one line."""

    run_id: str = ""
    #: The DOER's own negative: the review service ANSWERED, with a handle
    #: carrying no run id and a reason of its own. STABLE — the next tick asks
    #: the same question and is told the same thing until the LINE's state
    #: changes, so a sweep that keeps trying spends a call to learn nothing.
    #:
    #: Not hypothetical. Measured on this deployment 2026-09-11: a review's base
    #: comes from the branch OVERLAY (`overlay_base_sha`), which exists only
    #: after an analysis — 24 of 74 branches carry one — and the single branch
    #: with an open merge request did not. That line is refused every 300 s.
    refused: str = ""
    #: We could not TELL: the call itself did not complete. Transient by nature,
    #: so the next tick may well succeed.
    #:
    #: Split from `refused` rather than folded into it because the project's
    #: delivery-verdict rule requires it: only the doer's own negative is
    #: proven. One counter for both makes a permanent state — a line nobody has
    #: analysed — read exactly like a minute of runner downtime.
    error: str = ""
    #: The refusal is "this line has not been analysed yet" (ADR-146), read off
    #: the doer's `not_started` VALUE, never off its sentence. Such a line clears
    #: by itself — its analysis was ordered with the refusal — so the workflow
    #: files it apart from a refusal that needs a person. False on a review-service
    #: older than the value: a plain refusal, not a guess.
    awaiting_analysis: bool = False
    #: The doer's refusal VALUE, by name (``LINE_NOT_ANALYSED``…) — what a person's review
    #: request is kept open or closed by (ADR-184, `ai_council_shared.review_requests`).
    #: Empty on a run, on a broken call, and on a history recorded before the field.
    not_started: str = ""


#: The three things a look can do with a repository, in the sweep's own words.
REPO_READ = "read"
REPO_UNREADABLE = "unreadable"
REPO_NO_FORGE = "no_forge"

#: The words above as the record's vocabulary. Held equal to the proto enum by
#: `test_the_mr_sweep_leaves_what_it_saw.py`, in both directions.
_STATE_BY_KIND: dict[str, MrSweepRepositoryState] = {
    REPO_READ: MrSweepRepositoryState.READ,
    REPO_UNREADABLE: MrSweepRepositoryState.UNREADABLE,
    REPO_NO_FORGE: MrSweepRepositoryState.NO_FORGE,
}

#: Each per-merge-request count of `MrReviewSweepOutput` as the outcome it records.
#: Keyed by the FIELD NAME, which is what the workflow files a merge request under;
#: the gate holds the keys equal to the fields marked `per_mr_bucket` and the values
#: equal to the enum, so a count added without an outcome — or an outcome without a
#: count — fails the build instead of recording nothing.
_OUTCOME_BY_BUCKET: dict[str, MrSweepOutcome] = {
    "mrs_before_watch_started": MrSweepOutcome.OPENED_BEFORE_WATCH,
    "mrs_without_a_head": MrSweepOutcome.NO_HEAD,
    "mrs_already_at_reviewed_head": MrSweepOutcome.ALREADY_REVIEWED,
    "reviews_dispatched": MrSweepOutcome.REVIEW_DISPATCHED,
    "dispatch_refused": MrSweepOutcome.REFUSED,
    "mrs_awaiting_analysis": MrSweepOutcome.AWAITING_ANALYSIS,
    "dispatch_failures": MrSweepOutcome.DISPATCH_FAILED,
}


@dataclass
class SweptRepo:
    """One repository as this look left it: read, could not be read, or has no forge."""

    repo_id: str = ""
    #: `REPO_READ`, `REPO_UNREADABLE` or `REPO_NO_FORGE`.
    kind: str = ""
    #: Why the forge could not be asked; empty otherwise.
    cause: str = ""
    #: How many open merge requests the forge returned — meaningful only when read.
    open_mrs: int = 0
    capped: bool = False


@dataclass
class SweptMr:
    """One open merge request, and the per-merge-request count it was filed under."""

    repo_id: str = ""
    provider_mr_id: str = ""
    number: int = 0
    title: str = ""
    source_branch: str = ""
    head_sha: str = ""
    web_url: str = ""
    opened_at: int = 0
    #: The name of the `per_mr_bucket` field of `MrReviewSweepOutput` it was counted in.
    bucket: str = ""
    #: The doer's sentence for a refusal or a wait, the broken call's for a failure.
    cause: str = ""


@dataclass
class ReviewRequestToServe:
    """A person's press of Review that could not start a run yet, still open (ADR-184)."""

    project_id: str = ""
    repo_id: str = ""
    #: The line, as the person pressed it — a branch, or a merge request's own line.
    branch: str = ""
    requested_by: str = ""
    #: When the person last pressed, unix seconds on state-service's clock.
    requested_at: int = 0
    attempts: int = 0


@dataclass
class OpenReviewRequestsPage:
    """The oldest open requests, at most the page the tick asked for, and how many are open."""

    requests: list[ReviewRequestToServe] = field(default_factory=list)
    #: Across the installation — more than ``requests`` holds when the page was full, and the
    #: rest wait for the next tick.
    open_total: int = 0


#: What becomes of a request, in the sweep's words. ``REQUEST_KEPT_OPEN`` counts the attempt
#: and keeps it open; the others close it.
REQUEST_KEPT_OPEN = ""
REQUEST_DISPATCHED = "dispatched"
REQUEST_REFUSED = "refused"
REQUEST_EXPIRED = "expired"

_CLOSURE_BY_WORD: dict[str, ReviewRequestClosure] = {
    REQUEST_KEPT_OPEN: ReviewRequestClosure.UNSPECIFIED,
    REQUEST_DISPATCHED: ReviewRequestClosure.DISPATCHED,
    REQUEST_REFUSED: ReviewRequestClosure.REFUSED,
    REQUEST_EXPIRED: ReviewRequestClosure.EXPIRED,
}


@dataclass
class RequestSettlement:
    """What the tick did with one request, as state-service is told."""

    project_id: str = ""
    repo_id: str = ""
    branch: str = ""
    #: One of the ``REQUEST_*`` words above.
    close_as: str = REQUEST_KEPT_OPEN
    #: The run a dispatched request started.
    run_id: str = ""
    #: The refusal's name and review-service's own sentence; both empty keeps what was stored.
    last_answer: str = ""
    last_reason: str = ""
    #: When the tick asked, unix seconds on the workflow's clock — the attempt's key, so a
    #: settle retried after a lost acknowledgement counts the ask once.
    tried_at: int = 0


@dataclass
class MrSweepRecord:
    """What one look saw of one project — the review page's answer (ADR-147)."""

    project_id: str = ""
    #: Why the pass over this project stopped before it looked at everything; empty
    #: when it finished. A project with no repositories is a pass that finished.
    failure: str = ""
    repositories: list[SweptRepo] = field(default_factory=list)
    merge_requests: list[SweptMr] = field(default_factory=list)


@activity.defn
async def list_projects_for_mr_watch() -> list[WatchedProjectToSweep]:
    """Every project whose owner switched merge-request watching on.

    Cross-user by design and through its OWN RPC, following `ListTasksForPoll`:
    `ListProjects` requires a user or a project as a UI safety gate, and widening
    it so a sweep could read across every user would weaken that gate everywhere
    it is relied on. Every row here is one somebody explicitly opted into.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_projects_for_mr_watch(
            ListProjectsForMrWatchRequest(),
        )
    finally:
        await close_channel_safely(channel)

    return [
        WatchedProjectToSweep(
            project_id=p.project_id,
            name=p.name,
            owner_id=p.owner_id,
            mr_watch_enabled_at=p.mr_watch_enabled_at,
            repositories=[
                RepoToSweep(
                    repo_id=r.id,
                    provider=r.provider,
                    provider_repo_id=r.provider_repo_id,
                )
                for r in p.repositories
            ],
        )
        for p in resp.projects
    ]


@activity.defn
async def list_mr_review_watermarks(project_id: str) -> list[MrWatermark]:
    """Heads this project has already had a review dispatched for.

    Whole-project in one call: the workflow holds a tick's merge requests in
    memory and compares them all, so a per-MR read would be one round trip for
    an answer the composite key already groups.

    An empty list means no review has been dispatched for this project — NOT
    that the sweep has never run. Nothing here records a look that found nothing
    to do; that is a fact about a SWEEP RUN, and putting it in a table keyed by
    merge request is how "nothing to sweep" and "the pass failed" came to share
    one channel in `branch_sync_run`.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_mr_review_watermarks(
            ListMrReviewWatermarksRequest(project_id=project_id),
        )
    finally:
        await close_channel_safely(channel)

    return [
        MrWatermark(
            repo_id=w.repo_id,
            provider_mr_id=w.provider_mr_id,
            reviewed_head_sha=w.reviewed_head_sha,
        )
        for w in resp.watermarks
    ]


@activity.defn
async def list_open_mrs_for_repo(
    owner_id: str, repo: RepoToSweep,
) -> OpenMrsResult:
    """Ask the forge which merge requests are open in one repository.

    The head arrives in this LIST response, so no per-MR detail call is needed.
    `ForgeMergeRequest.head_sha` carries that measurement at its own field: equal
    to the detail response's `diff_refs.head_sha` on 8 of 8, and DIFFERENT from
    `merge_commit_sha` in the same element — which is empty for exactly the open
    population this sweep watches.

    A forge failure returns its cause rather than raising: one unreachable
    repository must not stop the other projects' sweep. The cause travels so the
    workflow can count it apart from "there are none".
    """
    if not owner_id:
        return OpenMrsResult(
            repo_id=repo.repo_id,
            error=(
                "the project has no owner, so there is no forge credential to "
                "ask under — this is not an empty repository. Next step: give "
                "the project an owner who has connected this forge."
            ),
        )

    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        try:
            resp = await stub.list_open_m_rs(
                ListOpenMRsRequest(
                    user_id=owner_id,
                    provider=repo.provider,
                    provider_repo_id=repo.provider_repo_id,
                    limit=_OPEN_MR_LIMIT,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — degrade with the cause, never silently
            logger.warning(
                "ListOpenMRs failed for repo %s (%s/%s): %s",
                repo.repo_id, repo.provider, repo.provider_repo_id, exc,
                exc_info=True,
            )
            return OpenMrsResult(
                repo_id=repo.repo_id,
                error=str(exc) or type(exc).__name__,
            )
    finally:
        await close_channel_safely(channel)

    return OpenMrsResult(
        repo_id=repo.repo_id,
        mrs=[
            OpenMr(
                provider_mr_id=m.provider_mr_id,
                number=m.number,
                source_branch=m.source_branch,
                head_sha=m.head_sha,
                created_at=int(m.created_at.seconds) if m.created_at else 0,
                web_url=m.web_url,
                title=m.title,
                line=m.line,
                source_is_fork=m.source_is_fork,
            )
            for m in resp.mrs
        ],
        capped=len(resp.mrs) >= _OPEN_MR_LIMIT,
    )


@activity.defn
async def dispatch_mr_review(
    project_id: str, repo_id: str, branch: str, head_sha: str = "",
) -> DispatchResult:
    """Ask review-service to review one merge request's LINE (ADR-181).

    ``branch`` is the line the merge request is reviewed on: its source branch when it was
    opened from this repository, the forge's own head ref (``pull/53258``) when from a fork —
    the workflow chooses, with `listed_line`.

    ## The head goes with it, because the watermark written after this claims it

    `ReviewBranch` reviews a line at the commit Council analysed last, and the
    branch pass that moves that commit runs on its own schedule — a push it has
    not read yet is reviewed at the commit BEFORE it. The workflow then records
    `head_sha`, the head the forge reported, and a recorded head is never
    retried. So the head travels, and review-service refuses (LINE_NOT_ANALYSED,
    analysis ordered) when what it analysed is another commit; the next tick
    after the pass reviews the head it names. The default exists for an activity
    scheduled by a worker from before this argument: it asks as it always did.

    ## No model is named, and that is the design (ADR-165)

    Who reviews is the PROJECT's setting: review-service reads it at the start of
    every run, whichever caller started it, and signs the verdicts with it. A model
    named here would be a second answer to "who reviewed this" — the sweep's runs
    signed by one model and the page's by another, with nothing comparing them. A
    stored choice nobody offers any more comes back as a refusal
    (SETTINGS_UNUSABLE), which the workflow does not stamp, like every other one.

    ## What comes back, and what it is not

    `ReviewRunHandle.run_id` is a digest of the ADDRESS (project, repo, branch) and
    the project's reviewer (model, language), so it is the SAME id for every head of
    one merge request while the project keeps its choice, and a
    dispatch landing while an identical run is still going RE-ATTACHES to it
    rather than starting a second. That is what makes dispatch-then-stamp cheap
    here, and it is also why the id stored on a watermark identifies the LINE
    rather than one head's review.

    Nothing that did not run returns empty-handed: a refusal carries the doer's
    own reason, a broken call carries the exception. Either way the workflow must
    not stamp a watermark — a head recorded as reviewed is never retried.
    """
    stub, channel = create_stub(ReviewServiceStub, settings.review_service_host)
    try:
        try:
            handle = await stub.review_branch(
                ReviewBranchRequest(
                    project_id=project_id,
                    repo_id=repo_id,
                    branch=branch,
                    head_sha=head_sha,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — one line's failure is not the sweep's
            logger.warning(
                "ReviewBranch failed for %s@%s: %s",
                branch, repo_id, exc, exc_info=True,
            )
            return DispatchResult(error=str(exc) or type(exc).__name__)
    finally:
        await close_channel_safely(channel)

    if handle.unavailable_reason:
        # Non-empty EXACTLY when `run_id` is empty — the proto says so at the
        # field — so branching on the reason keeps the cause instead of turning
        # it into a bare "nothing started".
        #
        # `refused`, not `error`: the service answered. Reaching this line is
        # proof the call completed, which is the whole difference between the
        # two fields.
        return DispatchResult(
            refused=handle.unavailable_reason,
            awaiting_analysis=handle.not_started == ReviewNotStarted.LINE_NOT_ANALYSED,
            not_started=_refusal_name(handle.not_started),
        )
    return DispatchResult(run_id=handle.run_id)


def _refusal_name(value: int) -> str:
    """The refusal's name, or its number when this build does not know the value.

    A newer review-service can refuse with a value this orchestrator predates. Its number is
    kept rather than raising: no rule names it, so a request refused that way is closed with
    review-service's own sentence, which is the part a person reads.
    """
    try:
        return ReviewNotStarted(value).name or ""
    except ValueError:
        return str(int(value))


@activity.defn
async def stamp_mr_review_dispatched(
    project_id: str,
    repo_id: str,
    provider_mr_id: str,
    reviewed_head_sha: str,
    review_run_id: str,
) -> bool:
    """Record a dispatch that ALREADY happened.

    Called only after `dispatch_mr_review` returned without an error. The
    reverse order — stamp, then dispatch — leaves a head marked reviewed that
    nothing reviewed, silently, for as long as it stays the head::

        dispatch, then stamp   a crash between them re-dispatches next tick —
                               wasteful, self-correcting, safe
        stamp, then dispatch   this head is NEVER reviewed, silently

    The same asymmetry `RunReview` turns on when it reads the overlay watermark
    BEFORE the rules, and the branch sweep when it signals before stamping.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.stamp_mr_review_dispatched(
            StampMrReviewDispatchedRequest(
                project_id=project_id,
                repo_id=repo_id,
                provider_mr_id=provider_mr_id,
                reviewed_head_sha=reviewed_head_sha,
                review_run_id=review_run_id,
            ),
        )
    finally:
        await close_channel_safely(channel)
    return True


@activity.defn
async def record_mr_sweep(record: MrSweepRecord) -> bool:
    """Write what this look saw of one project, for the review page (ADR-147).

    **What it does NOT do: decide anything.** The outcomes are the workflow's — each
    merge request arrives under the count it was filed in — and this activity only
    translates the sweep's words into the record's vocabulary and hands them over.

    The interval is read HERE, from the setting the schedule was built from, and not in
    the workflow: a workflow must not read configuration, and the reader needs the
    sweep's own statement of its cadence to tell a quiet project from a stopped sweep.

    A word with no translation is a code defect — a count added without its outcome —
    and fails without retrying: a retry cannot teach the table a new word. The gate in
    `test_the_mr_sweep_leaves_what_it_saw.py` exists so this never runs.

    Retried by the workflow under `_STATE_RETRY` without a key, and that is safe: the
    write REPLACES the project's record, so a second arrival after a lost
    acknowledgement lands the same state rather than a copy.

    Returns False when the project was deleted underneath the look.
    """
    unknown = sorted(
        {r.kind for r in record.repositories if r.kind not in _STATE_BY_KIND}
        | {m.bucket for m in record.merge_requests if m.bucket not in _OUTCOME_BY_BUCKET},
    )
    if unknown:
        msg = (
            f"the MR sweep's record for project {record.project_id} carries words the "
            f"record has no translation for: {unknown}"
        )
        raise ApplicationError(msg, non_retryable=True)

    request = RecordMrSweepRequest(
        project_id=record.project_id,
        interval_seconds=settings.mr_review_sweep_interval_seconds,
        failure=record.failure,
        repositories=[
            MrSweepRepository(
                repo_id=r.repo_id,
                state=_STATE_BY_KIND[r.kind],
                cause=r.cause,
                open_merge_requests=r.open_mrs,
                capped=r.capped,
            )
            for r in record.repositories
        ],
        merge_requests=[
            MrSweepMergeRequest(
                repo_id=m.repo_id,
                provider_mr_id=m.provider_mr_id,
                number=m.number,
                title=m.title,
                source_branch=m.source_branch,
                head_sha=m.head_sha,
                web_url=m.web_url,
                opened_at=m.opened_at,
                outcome=_OUTCOME_BY_BUCKET[m.bucket],
                cause=m.cause,
            )
            for m in record.merge_requests
        ],
    )
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.record_mr_sweep(request)
    finally:
        await close_channel_safely(channel)
    return resp.recorded


@activity.defn
async def list_open_review_requests(limit: int) -> OpenReviewRequestsPage:
    """The oldest open review requests across the installation, at most ``limit`` (ADR-184).

    Every project's, not the watched ones': a request is a person's own press of Review, and
    watching a project's merge requests is a different switch. Oldest first, so a request
    waiting longest is asked first and a full page defers the newest. The total rides beside
    the page so the tick can say how many wait for the next one.

    Raises on failure: state-service is the sweep's own store, and the workflow names what it
    could not read.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_open_review_requests(
            ListOpenReviewRequestsRequest(project_id="", limit=limit),
        )
    finally:
        await close_channel_safely(channel)
    return OpenReviewRequestsPage(
        requests=[
            ReviewRequestToServe(
                project_id=r.project_id,
                repo_id=r.repo_id,
                branch=r.branch,
                requested_by=r.requested_by,
                requested_at=r.requested_at,
                attempts=r.attempts,
            )
            for r in resp.requests
        ],
        open_total=resp.open_total,
    )


@activity.defn
async def settle_review_request(settlement: RequestSettlement) -> bool:
    """Write down what this tick did with one request: asked and kept, or closed (ADR-184).

    Retried by the workflow under `_STATE_RETRY`, and a second arrival after a lost
    acknowledgement is harmless by construction: a close finds nothing open the second time
    (``settled`` False), and an attempt carries ``tried_at``, the key state-service counts it
    by — the same tick's ask is one attempt however often its write is repeated.

    A word with no closure is a code defect and fails without retrying.

    Returns False when the request was no longer open — review-service closes it itself when
    the run it starts is the line's, whoever asked.
    """
    if settlement.close_as not in _CLOSURE_BY_WORD:
        msg = (
            f"the review request of {settlement.repo_id}@{settlement.branch} was settled as "
            f"{settlement.close_as!r}, which is none of {sorted(_CLOSURE_BY_WORD)}"
        )
        raise ApplicationError(msg, non_retryable=True)
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.settle_review_request(
            SettleReviewRequestRequest(
                project_id=settlement.project_id,
                repo_id=settlement.repo_id,
                branch=settlement.branch,
                close_as=_CLOSURE_BY_WORD[settlement.close_as],
                run_id=settlement.run_id,
                last_answer=settlement.last_answer,
                last_reason=settlement.last_reason,
                tried_at=settlement.tried_at,
            ),
        )
    finally:
        await close_channel_safely(channel)
    return resp.settled
