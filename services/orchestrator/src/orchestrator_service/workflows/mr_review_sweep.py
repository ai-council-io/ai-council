"""Temporal workflow for the MR-review sweep (step 6 of the review plan).

One schedule, one pass over every project whose owner switched merge-request
watching on. For each open merge request the forge reports, the sweep asks one
question — *has a review already been dispatched for THIS head?* — and if not,
dispatches one and records that it did.

## Why one sweep rather than a workflow per merge request

The same reasoning as ``TaskMrPollSweepWorkflow`` and
``ProjectMainPollSweepWorkflow``: one schedule surface, a small Temporal history
per fire, and no long-lived workflow whose id has to be reconciled against a
forge object that can disappear. A merge request nobody is watching leaves no
trace here at all.

## The order of the two writes is the whole protection

    dispatch, then stamp   a crash between them re-dispatches next tick —
                           wasteful, self-correcting, safe
    stamp, then dispatch   this head is NEVER reviewed, silently, for as long
                           as it stays the head

Re-dispatching is cheap in a way worth naming: `ReviewRunHandle.run_id` is a
digest of the ADDRESS, so a re-dispatch landing while the identical run is still
going re-attaches to it rather than paying for a second.

## The four reasons a merge request is passed over, and why each is its own count

An `open_mrs_seen` that shrinks to `reviews_dispatched` through one anonymous
"skipped" number would make these indistinguishable, and they call for different
actions:

* **opened before watching began** — by design. `mr_watch_enabled_at` is what
  makes turning the switch on cheap for a repository carrying a hundred old
  merge requests; without the window the first tick would dispatch all of them.
* **the forge reported no head** — we cannot compare, so we do not dispatch. NOT
  "already reviewed": nothing is known about this merge request, and a zero here
  would read as health.
* **already at the reviewed head** — the steady state, and the only one that
  should dominate a quiet tick.
* **the dispatch failed** — carried with its cause. No watermark is stamped, so
  the next tick tries again.

## What each look leaves behind (ADR-147)

After every project's pass — finished or stopped — one `record_mr_sweep` writes what
the look saw: each repository (read / could not be read, with the cause / no forge)
and each open merge request under the count it was filed in, with the cause for a
refusal, a wait or a failure. That record is what the review page shows under the
watch switch; before it, these counts lived only in this workflow's result, which no
administrator reads. A merge request is counted and recorded by ONE call (`_land`),
so the page and the counts cannot tell two stories. The record is gated on
`RECORDS_STATUS_PATCH`: a tick recorded before it replays without it.

## It also serves the review requests people left (ADR-184)

A press of Review that cannot start a run yet — the line is not analysed — is kept by
review-service as that person's request, because what the page used to do next ("run the
branch pass, then ask again") lived in the browser tab and died with it: keycloak !53279,
2026-09-29, analysed three minutes after the person moved on and never reviewed. After every
watched project's pass, one bounded page of the open requests — every project's, oldest
first, `REVIEW_REQUESTS_PER_TICK` of them — is asked about again with the same dispatch the
merge requests use:

    a run started                 closed as dispatched, with the run
    refused, waiting repairs it   kept open, the attempt and the refusal written down
    refused otherwise             closed as refused, with review-service's sentence
    older than a day              closed as expired, nobody asked
    review-service not reached    kept open; the pass over requests stops here

Each listed request lands in exactly one `per_request_bucket` count; the rest of a full page
is named in `review_requests_deferred`, never dropped. The first failure of review-service or
of our own store ends the pass over requests: one unreachable peer would otherwise cost a
dispatch allowance per request, and the next tick asks again five minutes later.

## What this sweep does NOT do

It does not watch the runs it starts. A dispatched review reports through its
own run state; making the sweep wait would put a model's latency inside a
scheduled pass and turn one slow review into a tick that overlaps the next.

It does not bound how many reviews one tick may dispatch for MERGE REQUESTS. The
window above is the bound, and a cap would silently defer work with nothing recording
that it had been deferred — the deferral would then be invisible in exactly the way an
empty count is. A repository that opens more merge requests per tick than a deployment
wants reviewed is a real possibility and it is not handled here. Review REQUESTS are
bounded, and their deferral is counted: nothing like the window bounds them.

It does not serve a request the moment its analysis lands. A request is asked about once a
tick, so a review a person asked for and left starts up to one interval after the pass that
analysed its line. With the page open it starts at once, as before: the page asks itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError
from temporalio.exceptions import TimeoutError as TemporalTimeoutError

from orchestrator_service.failure_messages import human_reason

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.merge_request_lines import listed_line
    from ai_council_shared.review_requests import REPAIRED_BY_WAITING

    from orchestrator_service.activities.mr_review_sweep import (
        REPO_NO_FORGE,
        REPO_READ,
        REPO_UNREADABLE,
        REQUEST_DISPATCHED,
        REQUEST_EXPIRED,
        REQUEST_KEPT_OPEN,
        REQUEST_REFUSED,
        DispatchResult,
        MrSweepRecord,
        MrWatermark,
        OpenMr,
        OpenMrsResult,
        OpenReviewRequestsPage,
        RepoToSweep,
        RequestSettlement,
        ReviewRequestToServe,
        SweptMr,
        SweptRepo,
        WatchedProjectToSweep,
        dispatch_mr_review,
        list_mr_review_watermarks,
        list_open_mrs_for_repo,
        list_open_review_requests,
        list_projects_for_mr_watch,
        record_mr_sweep,
        settle_review_request,
        stamp_mr_review_dispatched,
    )


# state-service is our own storage: a failure there is worth several attempts.
_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
# The forge is somebody else's server and the activity already degrades with a
# cause. Two attempts, then let this repository wait for the next tick.
_FORGE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_attempts=2,
)
# A dispatch is idempotent under its address digest, so retrying is safe; it is
# also the step whose failure the sweep reports rather than swallows.
_DISPATCH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=15),
    backoff_coefficient=2.0,
    maximum_attempts=2,
)


#: Providers with no forge behind them. `""` is included because a repository
#: whose provider never arrived cannot be asked either, and guessing one would
#: send a request nobody can answer.
#:
#: Filtered HERE rather than in state-service's SQL — unlike `ListTasksForPoll`,
#: which filters `provider != 'local'` server-side. The difference is what an
#: empty answer would mean: a project whose repositories are all local would
#: come back looking like a project with no repositories at all, and "watched
#: but unwatchable" is precisely what an operator needs to see.
_NO_FORGE_PROVIDERS = frozenset({"local", ""})


#: Each project's pass writes what it saw (ADR-147) — a new command on the sweep's
#: only path, so a tick recorded before it must replay without it. Read once per
#: project, after the pass whether it finished or stopped: one read site, so the one
#: legacy history (`mr_review_sweep_legacy.json`, which holds both a finished and a
#: failed project) guards it.
RECORDS_STATUS_PATCH = "mr-sweep-records-status"

#: How long writing one project's record may take — a single write to our own store.
_RECORD_ALLOWANCE = timedelta(seconds=30)

#: The sweep serves the review requests people left (ADR-184): new commands after every
#: project's pass, so a tick recorded before them must replay without them. One read site,
#: after the projects, so the two older histories (`mr_review_sweep_legacy.json`,
#: `mr_review_sweep_recorded.json`) are its legacy half.
SERVES_REVIEW_REQUESTS_PATCH = "mr-sweep-serves-review-requests"

#: How many open requests one tick asks about, oldest first. Each costs a dispatch and a
#: write, so the page bounds the tick's length and its history whatever is waiting; the rest
#: are counted in `review_requests_deferred` and served by the next tick. Measured when this
#: was written: one open request on the stand (keycloak, 2026-09-29).
REVIEW_REQUESTS_PER_TICK = 50

#: A request nobody could serve for this long is closed as expired without asking. Counted
#: from the person's LAST press — pressing again keeps it alive — and long enough for any
#: analysis the refusal ordered: the largest pass measured runs in minutes, not hours.
REVIEW_REQUEST_TTL = timedelta(hours=24)

#: Marks a field of `MrReviewSweepOutput` as one of the mutually exclusive outcomes a listed
#: review request can have — the same device as `PER_MR_BUCKET`, for the same reason.
PER_REQUEST_BUCKET = "per_request_bucket"

#: What each step of a project's pass was doing, in the words the review page shows
#: when the pass stopped there. A step missing here falls back to its activity name —
#: true, if less readable — and `test_the_mr_sweep_leaves_what_it_saw.py` derives the
#: steps from this module's own dispatches so none goes missing unnoticed.
_STEP_WORDS: dict[str, str] = {
    "list_mr_review_watermarks": "reading which heads were already reviewed",
    "list_open_mrs_for_repo": "asking the forge for open merge requests",
    "dispatch_mr_review": "asking review to review a merge request",
    "stamp_mr_review_dispatched": "recording a dispatched review",
}


def _line_of(request: ReviewRequestToServe) -> str:
    return f"{request.project_id}/{request.repo_id}@{request.branch}"


def pass_stopped_reason(exc: BaseException) -> str:
    """Why a project's pass stopped before it looked at everything, for a person.

    What it does NOT do: say what the pass saw before it stopped — the record carries
    that beside this sentence. It names the step from the failed activity itself
    (`ActivityError.activity_type`) and says "did not finish in time" for a timeout,
    because Temporal's own words ("activity StartToClose timeout") name the mechanism
    rather than what stopped.
    """
    if isinstance(exc, ActivityError):
        step = _STEP_WORDS.get(exc.activity_type, exc.activity_type)
        if isinstance(exc.cause, TemporalTimeoutError):
            return f"The pass over this project stopped while {step}: it did not finish in time."
        return f"The pass over this project stopped while {step}: {human_reason(exc)}"
    return f"The pass over this project stopped: {human_reason(exc)}"


#: Marks a field of `MrReviewSweepOutput` as one of the mutually exclusive
#: outcomes an open merge request can have. The acceptance test imports this
#: NAME rather than repeating the string, so the mark and the test that reads it
#: cannot drift apart into two spellings that each look right alone.
PER_MR_BUCKET = "per_mr_bucket"


def _request_bucket() -> int:
    """One per-request outcome count, discoverable by the arithmetic gate."""
    return field(default=0, metadata={PER_REQUEST_BUCKET: True})


def _bucket() -> int:
    """One per-merge-request outcome count, discoverable by the arithmetic gate.

    What it does NOT do: it cannot tell whether the code that increments this
    field is actually mutually exclusive with its neighbours. It only makes the
    field VISIBLE to the identity test, which is what turns "somebody remembered
    to extend a list in a test file" into "the sum stops adding up".
    """
    return field(default=0, metadata={PER_MR_BUCKET: True})


@dataclass
class MrReviewSweepInput:
    """Reserved for future per-run options (e.g. a project allowlist)."""


@dataclass
class MrReviewSweepOutput:
    """What one tick saw and did.

    Every merge request counted in `open_mrs_seen` lands in exactly one of the
    fields marked `per_mr_bucket` below. The acceptance test DERIVES that set
    from this dataclass rather than listing it: a reason added later without its
    own count would otherwise be absorbed into the arithmetic and disappear, and
    a hand-written list in the test is exactly the thing the next author forgets
    to extend. Marking the field is the only step, and skipping it fails the
    identity rather than passing quietly.
    """

    projects_considered: int = 0
    #: Repositories the forge answered about. NOT the same as "repositories".
    repositories_read: int = 0
    #: Repositories we could not ask. Their merge requests are absent from every
    #: count below, which is why this one has to be read alongside them.
    repositories_unreadable: int = 0
    #: Repositories that have no forge to ask — `provider="local"`. Its OWN
    #: count, never `repositories_unreadable`: a local repository cannot have a
    #: merge request, so filing it as a failed read would put project state in
    #: the channel meant for failures, which is the exact shape that made 196 of
    #: `branch_sync_run`'s ~200 error rows false alarms.
    repositories_without_a_forge: int = 0

    open_mrs_seen: int = 0
    mrs_before_watch_started: int = _bucket()
    mrs_without_a_head: int = _bucket()
    mrs_already_at_reviewed_head: int = _bucket()
    reviews_dispatched: int = _bucket()
    #: The doer ANSWERED and refused this line — it will not review it yet. Its
    #: own count because it is STABLE: the refusal repeats every tick until the
    #: line changes, while a broken call may clear on the next one. Folded
    #: together, a branch nobody has analysed is indistinguishable from a runner
    #: blip, and the operator reading these counts acts on the difference.
    dispatch_refused: int = _bucket()
    #: The doer refused because nobody has analysed the line yet, and ordered its
    #: analysis in the same answer (ADR-146). Its own count because it clears BY
    #: ITSELF — a later tick reviews it once the overlay sweep lands — while a
    #: `dispatch_refused` line waits for a person; folded together, the first
    #: review of every new branch read as a broken one.
    mrs_awaiting_analysis: int = _bucket()
    #: We could not tell whether this line would be reviewed: the call itself
    #: failed. Transient, and the next tick retries it.
    dispatch_failures: int = _bucket()

    #: `<repo_id>: <cause>` — why a repository could not be asked. Carried, not
    #: merely counted: "the owner's token expired" and "the forge is down" are
    #: different actions for different people.
    unreadable_causes: list[str] = field(default_factory=list)
    #: `<repo_id>#<provider_mr_id>: <cause>` for each dispatch whose CALL broke.
    dispatch_causes: list[str] = field(default_factory=list)
    #: The same shape for a line the doer refused — what it said no to, in its
    #: own words, so an operator reads "this branch has no analysis yet" rather
    #: than a bare count.
    refusal_causes: list[str] = field(default_factory=list)
    #: `<repo_id>#<provider_mr_id>: <sentence>` for each line waiting for its
    #: analysis — the sentence says whether the order landed.
    awaiting_analysis_causes: list[str] = field(default_factory=list)
    #: Projects whose pass raised; collected so one bad project cannot hide the
    #: others' results.
    failed_project_ids: list[str] = field(default_factory=list)
    #: `<project_id>: <cause>` for each project whose record could not be written —
    #: its review page keeps the previous look, and its age says so.
    records_not_written: list[str] = field(default_factory=list)

    # --- the review requests people left (ADR-184) -------------------------------------
    #: Open across the installation when the tick looked.
    review_requests_open: int = 0
    #: The page this tick asked about — at most `REVIEW_REQUESTS_PER_TICK`, oldest first.
    #: Each lands in exactly one of the `per_request_bucket` counts below.
    review_requests_listed: int = 0
    #: Open and past this tick's page: they wait for the next tick. Named, never dropped.
    review_requests_deferred: int = 0
    #: A run started; closed as dispatched.
    requests_dispatched: int = _request_bucket()
    #: Refused for now by a refusal waiting repairs; kept open, the attempt written down.
    requests_waiting: int = _request_bucket()
    #: Refused by a refusal waiting does not repair; closed as refused.
    requests_refused: int = _request_bucket()
    #: Nobody could serve it within `REVIEW_REQUEST_TTL`; closed as expired, not asked.
    requests_expired: int = _request_bucket()
    #: review-service could not be asked; kept open, and the pass over requests stopped.
    requests_dispatch_failed: int = _request_bucket()
    #: Listed, and not asked: the pass over requests stopped before reaching them.
    requests_not_reached: int = _request_bucket()
    #: `<project>/<repo>@<line>: <sentence>` for each request closed as refused.
    request_causes: list[str] = field(default_factory=list)
    #: Why the pass over requests could not start or stopped early; empty when it finished.
    review_requests_stopped: str = ""


# Fail-fast on nondeterministic replay — the same reasoning as every other
# scheduled sweep here: a fixed-id schedule fires into ONE workflow id, Temporal
# will not start the next fire while the previous one lives, and the default is
# to retry a workflow task forever. One zombie silently stops the sweep for good,
# and in Temporal it looks like "still running" rather than like a failure. This
# workflow is thin and holds no durable state, so failing is the cheap outcome.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class MrReviewSweepWorkflow:
    """Once per schedule: dispatch a review for every unreviewed open MR head."""

    @workflow.run
    async def run(self, inp: MrReviewSweepInput) -> MrReviewSweepOutput:
        _ = inp  # reserved

        output = MrReviewSweepOutput()

        projects: list[WatchedProjectToSweep] = await workflow.execute_activity(
            list_projects_for_mr_watch,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
        output.projects_considered = len(projects)

        for project in projects:
            record = MrSweepRecord(project_id=project.project_id)
            try:
                await self._sweep_project(project, output, record)
            except Exception as exc:  # noqa: BLE001 — project-level isolation
                workflow.logger.error(
                    "MR review sweep: project %s aborted with %r",
                    project.project_id, exc,
                )
                output.failed_project_ids.append(project.project_id)
                record.failure = pass_stopped_reason(exc)
            if workflow.patched(RECORDS_STATUS_PATCH):
                await self._record(record, output)
        if workflow.patched(SERVES_REVIEW_REQUESTS_PATCH):
            await self._serve_review_requests(output)
        return output

    async def _serve_review_requests(self, output: MrReviewSweepOutput) -> None:
        """Ask again about the oldest page of open review requests (ADR-184).

        Never ends the tick: the watched projects' work is done by now, and a request that
        could not be served stays open for the next tick.
        """
        try:
            page: OpenReviewRequestsPage = await workflow.execute_activity(
                list_open_review_requests,
                REVIEW_REQUESTS_PER_TICK,
                start_to_close_timeout=_RECORD_ALLOWANCE,
                retry_policy=_STATE_RETRY,
            )
        except Exception as exc:  # noqa: BLE001 — the requests wait; the tick is not theirs
            output.review_requests_stopped = (
                f"The open review requests could not be read: {human_reason(exc)}"
            )
            workflow.logger.warning("MR review sweep: %s", output.review_requests_stopped)
            return

        output.review_requests_open = page.open_total
        output.review_requests_listed = len(page.requests)
        output.review_requests_deferred = max(0, page.open_total - len(page.requests))
        if output.review_requests_deferred:
            workflow.logger.info(
                "MR review sweep: %d open review requests wait for the next tick "
                "(%d are asked about per tick, oldest first)",
                output.review_requests_deferred, REVIEW_REQUESTS_PER_TICK,
            )

        now = int(workflow.now().timestamp())
        for position, request in enumerate(page.requests):
            bucket, settlement, stopped = await self._ask_about(request, now, output)
            setattr(output, bucket, getattr(output, bucket) + 1)
            try:
                await workflow.execute_activity(
                    settle_review_request,
                    settlement,
                    start_to_close_timeout=_RECORD_ALLOWANCE,
                    retry_policy=_STATE_RETRY,
                )
            except Exception as exc:  # noqa: BLE001 — our own store; the rest wait a tick
                stopped = (
                    f"What became of the review request for {_line_of(request)} could not be "
                    f"written down: {human_reason(exc)}"
                )
            if stopped:
                output.review_requests_stopped = stopped
                output.requests_not_reached += len(page.requests) - position - 1
                workflow.logger.warning("MR review sweep: %s", stopped)
                return

    async def _ask_about(
        self, request: ReviewRequestToServe, now: int, output: MrReviewSweepOutput,
    ) -> tuple[str, RequestSettlement, str]:
        """Serve one request: its outcome count, what to write down, and why to stop if so."""
        def settle(close_as: str, **written: str) -> RequestSettlement:
            return RequestSettlement(
                project_id=request.project_id, repo_id=request.repo_id, branch=request.branch,
                close_as=close_as, tried_at=now, **written,
            )

        if now - request.requested_at >= REVIEW_REQUEST_TTL.total_seconds():
            # Not asked: a day of waiting has passed, and a review started now would answer a
            # press nobody is waiting on. What it last waited for stays written.
            return "requests_expired", settle(REQUEST_EXPIRED), ""

        try:
            # No head: a person asked for the line, not for a commit of it, so the review is of
            # what Council analysed last — the page's own press asks the same way.
            dispatch: DispatchResult = await workflow.execute_activity(
                dispatch_mr_review,
                args=[request.project_id, request.repo_id, request.branch, ""],
                start_to_close_timeout=timedelta(seconds=60),
                retry_policy=_DISPATCH_RETRY,
            )
        except Exception as exc:  # noqa: BLE001 — the same answer as a call that broke
            dispatch = DispatchResult(error=human_reason(exc))

        if dispatch.run_id:
            return "requests_dispatched", settle(REQUEST_DISPATCHED, run_id=dispatch.run_id), ""
        if dispatch.refused and dispatch.not_started in REPAIRED_BY_WAITING:
            return "requests_waiting", settle(
                REQUEST_KEPT_OPEN,
                last_answer=dispatch.not_started, last_reason=dispatch.refused,
            ), ""
        if dispatch.refused:
            output.request_causes.append(f"{_line_of(request)}: {dispatch.refused}")
            return "requests_refused", settle(
                REQUEST_REFUSED,
                last_answer=dispatch.not_started, last_reason=dispatch.refused,
            ), ""
        reason = f"review-service could not be asked: {dispatch.error}"
        return "requests_dispatch_failed", settle(REQUEST_KEPT_OPEN, last_reason=reason), (
            f"The review request for {_line_of(request)} was not served — {reason}. The rest "
            "wait for the next tick"
        )

    async def _record(self, record: MrSweepRecord, output: MrReviewSweepOutput) -> None:
        """Write this project's look; a failed write is counted, never the sweep's end."""
        try:
            await workflow.execute_activity(
                record_mr_sweep,
                record,
                start_to_close_timeout=_RECORD_ALLOWANCE,
                retry_policy=_STATE_RETRY,
            )
        except Exception as exc:  # noqa: BLE001 — one project's record is not the sweep's
            reason = human_reason(exc)
            workflow.logger.warning(
                "MR review sweep: the record of project %s was not written: %s",
                record.project_id, reason,
            )
            output.records_not_written.append(f"{record.project_id}: {reason}")

    async def _sweep_project(
        self,
        project: WatchedProjectToSweep,
        output: MrReviewSweepOutput,
        record: MrSweepRecord,
    ) -> None:
        watermarks: list[MrWatermark] = await workflow.execute_activity(
            list_mr_review_watermarks,
            project.project_id,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
        # Read once per project and compared in memory: the sweep holds a tick's
        # merge requests anyway, so a per-MR read would be a round trip for an
        # answer the composite key already groups.
        reviewed: dict[tuple[str, str], str] = {
            (w.repo_id, w.provider_mr_id): w.reviewed_head_sha
            for w in watermarks
        }

        for repo in project.repositories:
            await self._sweep_repo(project, repo, reviewed, output, record)

    async def _sweep_repo(
        self,
        project: WatchedProjectToSweep,
        repo: RepoToSweep,
        reviewed: dict[tuple[str, str], str],
        output: MrReviewSweepOutput,
        record: MrSweepRecord,
    ) -> None:
        if repo.provider in _NO_FORGE_PROVIDERS:
            # Not a failure and not an empty repository: a local repository has
            # no forge to hold a merge request. Counted so a project that is
            # watched and can never produce a review is VISIBLE — silence here
            # would read as "watched, nothing open yet" forever.
            output.repositories_without_a_forge += 1
            record.repositories.append(SweptRepo(repo_id=repo.repo_id, kind=REPO_NO_FORGE))
            return

        result: OpenMrsResult = await workflow.execute_activity(
            list_open_mrs_for_repo,
            args=[project.owner_id, repo],
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_FORGE_RETRY,
        )
        if result.error:
            # Its own count and its own cause. Folding this into "no open merge
            # requests" is the shape that filled `branch_sync_run`'s error
            # channel with project state — one channel, two facts.
            output.repositories_unreadable += 1
            output.unreadable_causes.append(f"{repo.repo_id}: {result.error}")
            record.repositories.append(
                SweptRepo(repo_id=repo.repo_id, kind=REPO_UNREADABLE, cause=result.error),
            )
            return

        output.repositories_read += 1
        # This repository's merge requests wait here until every one of them is filed:
        # a pass that stops halfway through leaves the repository — and them — out of the
        # record, so its previous rows stand instead of being replaced by half a list.
        # Recorded without their repository, they would be refused by state-service as
        # rows of a repository the look did not read, and the refusal would take the
        # record of WHY the pass stopped down with it.
        landed: list[SweptMr] = []
        for mr in result.mrs:
            output.open_mrs_seen += 1
            await self._sweep_mr(project, repo, mr, reviewed, output, landed)
        record.repositories.append(
            SweptRepo(
                repo_id=repo.repo_id, kind=REPO_READ,
                open_mrs=len(result.mrs), capped=result.capped,
            ),
        )
        record.merge_requests.extend(landed)

    def _land(
        self,
        output: MrReviewSweepOutput,
        landed: list[SweptMr],
        bucket: str,
        repo: RepoToSweep,
        mr: OpenMr,
        cause: str = "",
    ) -> None:
        """Count a merge request in ONE bucket and record it under the same name.

        The only place either happens, so the review page and the counts cannot tell two
        stories about a merge request: it reaches the record under exactly the count it
        was filed in, by construction rather than by two lists kept in step.
        """
        setattr(output, bucket, getattr(output, bucket) + 1)
        landed.append(
            SweptMr(
                repo_id=repo.repo_id,
                provider_mr_id=mr.provider_mr_id,
                number=mr.number,
                title=mr.title,
                source_branch=mr.source_branch,
                head_sha=mr.head_sha,
                web_url=mr.web_url,
                opened_at=mr.created_at,
                bucket=bucket,
                cause=cause,
            ),
        )

    async def _sweep_mr(
        self,
        project: WatchedProjectToSweep,
        repo: RepoToSweep,
        mr: OpenMr,
        reviewed: dict[tuple[str, str], str],
        output: MrReviewSweepOutput,
        landed: list[SweptMr],
    ) -> None:
        if (
            project.mr_watch_enabled_at
            and mr.created_at
            and mr.created_at < project.mr_watch_enabled_at
        ):
            # Both halves must be present to exclude anything. A forge that
            # reported no creation time would otherwise have every one of its
            # merge requests read as "older than the switch" and silently never
            # reviewed — the window is a bound on cost, not a filter to fail
            # closed on.
            self._land(output, landed, "mrs_before_watch_started", repo, mr)
            return

        # The line it is reviewed on (ADR-181): a merge request from a fork names a branch of
        # ANOTHER repository as its source, and sent by that name, two opened from a fork's
        # `main` both asked for a review of this repository's own main.
        line = listed_line(
            line=mr.line, source_branch=mr.source_branch, source_is_fork=mr.source_is_fork,
        )
        if not mr.head_sha or not line:
            # Nothing is known about this merge request, so nothing is
            # dispatched and no watermark is written. Counting it with
            # "already reviewed" would file an unanswered question as health.
            # A fork with no line is the same case: the forge named no head this
            # repository holds, so there is nothing Council could review.
            self._land(output, landed, "mrs_without_a_head", repo, mr)
            return

        key = (repo.repo_id, mr.provider_mr_id)
        if reviewed.get(key) == mr.head_sha:
            self._land(output, landed, "mrs_already_at_reviewed_head", repo, mr)
            return

        # The head travels with the dispatch because the stamp below claims it:
        # review-service refuses rather than review a commit other than this one
        # (see `dispatch_mr_review`). An argument, not a command — replay compares
        # command types and order, never arguments.
        dispatch: DispatchResult = await workflow.execute_activity(
            dispatch_mr_review,
            args=[project.project_id, repo.repo_id, line, mr.head_sha],
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_DISPATCH_RETRY,
        )
        if dispatch.refused and dispatch.awaiting_analysis:
            # Refused for now, analysis ordered: the next tick after the overlay
            # lands reviews it. No watermark either way — nothing was reviewed.
            self._land(
                output, landed, "mrs_awaiting_analysis", repo, mr, dispatch.refused,
            )
            output.awaiting_analysis_causes.append(
                f"{repo.repo_id}#{mr.provider_mr_id}: {dispatch.refused}",
            )
            return
        if dispatch.refused:
            # The doer answered and said no. Not a failure of ours, and not
            # something a retry moves — see `DispatchResult.refused`.
            self._land(output, landed, "dispatch_refused", repo, mr, dispatch.refused)
            output.refusal_causes.append(
                f"{repo.repo_id}#{mr.provider_mr_id}: {dispatch.refused}",
            )
            return
        if dispatch.error:
            self._land(output, landed, "dispatch_failures", repo, mr, dispatch.error)
            output.dispatch_causes.append(
                f"{repo.repo_id}#{mr.provider_mr_id}: {dispatch.error}",
            )
            return

        # ONLY now. See the module docstring: the reverse order loses the review
        # permanently rather than repeating it.
        await workflow.execute_activity(
            stamp_mr_review_dispatched,
            args=[
                project.project_id,
                repo.repo_id,
                mr.provider_mr_id,
                mr.head_sha,
                dispatch.run_id,
            ],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
        # In memory too, so a second repository entry for the same merge request
        # within one tick cannot dispatch twice.
        reviewed[(repo.repo_id, mr.provider_mr_id)] = mr.head_sha
        self._land(output, landed, "reviews_dispatched", repo, mr)
