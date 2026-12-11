"""The hourly knowledge-review sweep across every project (ADR-195, KC-2.3).

## What it does not do

- It reviews nothing and dispatches nothing. Each project's sweep RAISES review requests in
  graph-service (`SweepClaimReviews`); taking them is the review queue's (KC-2.4, KC-2.7). Without a
  reviewer running, requests accumulate — that is the honest state, and the panel says so (KC-2.9).
- It does not stop at the first project that fails: one project's graph-service error is named in the
  result and the pass goes on, because a sweep that gives up on the first answer it cannot read sweeps
  nothing for every project after it.
- It sweeps no project being deleted: `every_project(include_deleting=False)`.
- It does not guess a project's switch (KC-2.18). A project whose knowledge review settings
  review-service could not give is not swept this pass and is named in ``failed``: sweeping it as
  on would wake an alarm the project switched off, sweeping it as off would silence one it wants.
  Requests are raised by state, so the next pass raises everything this one skipped.

- It does not decide which entries resemble each other beyond asking: the vector index names the
  nearest neighbours of each entry to compare (KC-2.20), and graph-service keeps the closest few the
  line can see. The index embeds the first 512 characters of an entry with the model of the
  knowledge collection; measured on the largest base, the entry a new one replaces stands among its
  three nearest for a minority of the replacements authors declared (ADR-195, amendment KC-2.20).
- An entry with no vector yet is not compared this pass and is listed again the next. Whether it has
  one is asked of the bulk fetch: a search by a point id answers the point's neighbours without the
  point, and a missing point with nothing, so the search cannot tell "not indexed" from "nothing
  similar".

## What it does

A project whose knowledge review is switched off is swept as paused: graph-service stamps its state
and raises nothing, so its health reads "paused" rather than an alarm nobody will answer (R-KR-52).

Before a project's sweep its delivery counts are read from telemetry's access aggregate and handed
over: graph-service queues the old base — entries no review has given a verdict — the most delivered
first (KC-3.1, R-KR-07). Counts that could not be read queue no old base this pass, and the result
names the project in ``old_base_skipped``; the rest of the sweep runs as before.

After a project's sweep, its new and edited entries are compared with their neighbours (KC-2.20,
R-KR-01, R-KR-03): graph-service lists the entries of each line not yet compared there, the vector
index names each one's nearest neighbours above the model's pair bar, and graph-service raises a pair
task for the closest the line can see and records the comparison.

Before a project's sweep, checks its line outran are completed (KR-14): a verdict recorded after its
line left the commit it was checked on names its code unknown, and graph-service lists those positions
with the two commits; git says once per pair which files changed between them (`changed_paths`), and
graph-service completes each check from the files that did not. So the sweep that follows compares a
completed check — and what stays unknown is raised as a state of its own, which the carry may answer.

After a project's sweep and before its carry, git judges what the graph says moved (KR-17): graph-service
lists the standing code tasks git has not judged, with the commit each one's position was checked on and
the one its line stands on; git says once per pair which files changed, and graph-service keeps a task a
file of whose moved code changed and closes the rest — the graph was read while it was being written, and
the model is not asked. The carry then reads git's answer (graph-service's `claim_carrying`). The window
between the raise and this step is seconds of one activity; a task on a commit older than the code window
is due at once and a dispatcher run may lease it in those seconds — then the model answers it, as before.

A project's sweep serves only the lines somebody works on (KR-16, graph-service's `branches.worked_on` — a
move off the tip the line was first recorded at (KR-19) with a commit inside its activity window, an ask
about the line, or a reader on it inside that window (KR-20); the base line always): nothing is raised on
another, what stands there is closed with its
cause, and the pairing that follows lists only the lines the sweep served — graph-service reads them off the
project's review state, so no window is decided here. The pass's line says how many lines were idle and how
many tasks closed on them, at zero too.

Review is raised by state, not by events (ADR-195, amendment "triggers are state"): for every project,
graph-service compares what each knowledge position was checked on with what is there now and raises
one request per moved state. This activity is the clock that asks — the schedule that runs it is ON by
default, so an install without anyone switching it on still keeps its knowledge under review (R-KR-37).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_proto.ai_council.graph.v1 import (
    CarryCandidate,
    CarryClaimReviewsRequest,
    CarryClaimReviewsResponse,
    CarryVerdict,
    CompletePendingChecksRequest,
    CompletePendingChecksResponse,
    ConfirmRaisesRequest,
    ConfirmRaisesResponse,
    EntryToPair,
    GraphServiceStub,
    KnowledgeDeliveries,
    ListCarryCandidatesRequest,
    ListCarryCandidatesResponse,
    ListEntriesToPairRequest,
    ListPendingChecksRequest,
    ListPendingChecksResponse,
    ListUnconfirmedRaisesRequest,
    ListUnconfirmedRaisesResponse,
    PairAsk,
    PairCandidate,
    PendingCheck,
    PendingCheckResult,
    RaiseFinding,
    RaisePairReviewsRequest,
    RaisePairReviewsResponse,
    SweepClaimReviewsRequest,
    SweepClaimReviewsResponse,
    UnconfirmedRaise,
)
from ai_council_proto.ai_council.state.v1 import Project, StateServiceStub
from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessRequest, TelemetryServiceStub
from ai_council_proto.ai_council.vector.v1 import BulkFetchVectorsRequest, SearchRequest, VectorServiceStub
from ai_council_shared.embedding_model import model_that_answered
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
    is_upstream_fault_or_connection_error,
)
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.knowledge_review import REASON_OLD_BASE
from ai_council_shared.pacing import Paced
from ai_council_shared.resilience import retry_with_backoff
from ai_council_shared.retrieval_floors import pair_candidate_floor_for_model
from ai_council_shared.tenant_scope import scope_every_company
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from temporalio import activity

from orchestrator_service.activities.claim_carry import (
    changed_paths,
    files_at,
    quotes_found,
    repo_dir_for,
    wanted_files,
)
from orchestrator_service.activities.knowledge_review import knowledge_review_controls
from orchestrator_service.config import settings
from orchestrator_service.coordinates import project_relative
from orchestrator_service.project_listing import every_project

logger = logging.getLogger(__name__)

#: The allowance of one pass — the workflow's ``start_to_close`` and, through `deadline_for_budget`,
#: every stub's deadline (case 4 of the budget convention). Half the hourly interval: a pass that
#: cannot finish in half an hour must say so rather than run into the next one.
CLAIM_REVIEW_SWEEP_BUDGET_S = 1_800
CLAIM_REVIEW_SWEEP_HEARTBEAT_S = 120
_BEAT_EVERY_S = 10.0
#: A project's sweep is asked again on a transport failure or a server fault — a graph-service
#: restart — and the asking is safe: requests are keyed by the state they describe, so a sweep that
#: ran and lost its answer raises nothing the second time. Waits 0.5 and 1 s, inside the budget.
_SWEEP_ATTEMPTS = 3
#: Nearest neighbours asked of the vector index per entry: graph-service keeps the closest few a
#: reader of the line can see, so the index is asked for more than are kept.
PAIR_SEARCH_LIMIT = 20
#: Entries per RaisePairReviews call — each carries at most `PAIR_SEARCH_LIMIT` candidates.
PAIR_RAISE_BATCH = 100
#: Candidates one pass carries for one project — graph-service's own bound
#: (`claim_carry.CARRY_CANDIDATES_PER_PASS`); the rest stand for the next pass.
CARRY_CANDIDATES_PER_PASS = 2_500


@dataclass
class ClaimReviewSweepResult:
    """What one pass did across every project."""

    projects: int = 0
    raised: int = 0
    already: int = 0
    obsoleted: int = 0
    #: Pending requests review no longer takes, closed with their cause (KC-D7): ticket history, or
    #: raised only by the retired "saved and never checked" detection.
    closed_out_of_scope: int = 0
    #: Projects swept as paused: their knowledge review is switched off (KC-2.18).
    paused: int = 0
    #: ``<project_id>: <what went wrong>`` for every project whose sweep did not answer.
    failed: list[str] = field(default_factory=list)
    #: Measurements of the reviewer drawn in this pass (R-KR-20): ``<calibration>: <probes> probes``,
    #: or ``<project_id>: <why nothing can be measured>``.
    calibrations_drawn: list[str] = field(default_factory=list)
    #: Calibrations closed in this pass, none of whose probes waited any more.
    calibrations_closed: list[str] = field(default_factory=list)
    #: The code entries were written on, kept as positions (KC-2.20): new, and taken again.
    baselined: int = 0
    baselines_retaken: int = 0
    #: Entries compared with their neighbours, the pair tasks that raised, entries listed with no
    #: vector yet (compared next pass), and entries whose text moved between listing and raise.
    pairs_compared: int = 0
    pairs_raised: int = 0
    pairs_unindexed: int = 0
    pairs_moved: int = 0
    #: The old base (KC-3.1, R-KR-07): entries queued in this pass, left for the next passes by the
    #: per-pass bound, and waiting for line code as new as their last edit; ``<project_id>: <why>``
    #: for every project whose old base was not queued at all.
    old_base_queued: int = 0
    old_base_left: int = 0
    old_base_waiting: int = 0
    #: Failed requests asked again because the code that failed them for Council's own reason changed.
    instrument_failures_reopened: int = 0
    #: Pending pair tasks asked about the older of their two entries, raised again about the newer.
    pairs_reoriented: int = 0
    #: Positions the detections passed over because the code does not check their kind (R-KR-58).
    kind_exempt: int = 0
    old_base_skipped: list[str] = field(default_factory=list)
    #: KR-12: verdicts carried to a new commit without a model; carries refused (the model answers
    #: them); candidates no longer to carry (taken by a run, or their line moved on); shifts the sweeps
    #: offered, and those held out for the model; projects whose holdouts paused carrying; and
    #: candidates left standing because their clone could not be read.
    carried: int = 0
    carry_refused: int = 0
    carry_stale: int = 0
    carry_candidates: int = 0
    carry_holdouts: int = 0
    carry_paused: int = 0
    carry_unreadable: int = 0
    #: KR-14: positions whose check names code never compared, listed this pass (with those past the
    #: listing's bound); checks completed from git; checks still holding unknown code after it (the
    #: sweep asks about them); and checks whose clone could not say which files changed.
    checks_pending: int = 0
    checks_measured: int = 0
    checks_still_pending: int = 0
    checks_unreadable: int = 0
    #: KR-17: code tasks git confirmed (a file of their moved code changed — kept), did not confirm
    #: (closed, or kept for a person who asked), could not judge; and borrowed positions on a line at the
    #: very commit they were checked on, raised nothing.
    raised_confirmed: int = 0
    raised_unconfirmed: int = 0
    raised_unreadable: int = 0
    borrowed_same_commit: int = 0
    #: KR-16: lines nobody works on — nobody asked about them or read on them inside graph-service's
    #: activity window (KR-20), and still at the tip they were first recorded at (KR-19) or no commit inside
    #: that window — which no detection served, and the tasks standing on them closed with their cause.
    lines_inactive: int = 0
    closed_line_inactive: int = 0


@activity.defn
async def sweep_claim_reviews() -> ClaimReviewSweepResult:
    """Ask graph-service to sweep every live project's knowledge positions; tally what it raised."""
    deadline = deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S)
    state, state_channel = create_stub(StateServiceStub, settings.state_service_host, timeout=deadline)
    beat = Paced(activity.heartbeat, every=_BEAT_EVERY_S)
    result = ClaimReviewSweepResult()
    try:
        projects = await every_project(state, include_deleting=False)
        for project in projects:
            beat(f"sweeping {project.id}")
            result.projects += 1
            try:
                switched_off = await _switched_off(project.id)
            except Exception as exc:
                logger.warning(
                    "Reading the knowledge review settings of project %s failed; it is not swept",
                    project.id, exc_info=True,
                )
                result.failed.append(
                    f"{project.id}: its knowledge review settings could not be read, so it was not "
                    f"swept: {exc}",
                )
                continue
            deliveries = None
            if not switched_off:
                try:
                    deliveries = await _deliveries(project.id)
                except Exception as exc:
                    logger.warning(
                        "Reading the delivery counts of project %s failed; its old base is not "
                        "queued and no queue weight is rewritten this pass", project.id, exc_info=True,
                    )
                    result.old_base_skipped.append(f"{project.id}: the delivery counts could not be read: {exc}")
            if not switched_off:
                await _measure_step(project, result, beat)
            try:
                answer = await _sweep_project(project.id, paused=switched_off, deliveries=deliveries)
            except Exception as exc:
                logger.warning(
                    "Knowledge-review sweep of project %s failed", project.id, exc_info=True,
                )
                result.failed.append(f"{project.id}: {exc}")
                continue
            _tally(result, project.id, answer, deliveries)
            await _after_sweep(project, answer, result, beat)
            if not answer.paused:
                try:
                    await _pair_project(project.id, result, beat, deliveries)
                except Exception as exc:
                    logger.warning(
                        "Comparing the new entries of project %s with their neighbours failed",
                        project.id, exc_info=True,
                    )
                    result.failed.append(f"{project.id}: comparing new entries with their neighbours: {exc}")
            drawn = answer.calibration
            if drawn is not None:
                result.calibrations_drawn.append(
                    f"{drawn.calibration_fqn}: {drawn.probes} probes — pairs {drawn.replaced} replaced and "
                    f"{drawn.judged} judged, code {drawn.code_outdated} outdated and {drawn.code_holds} "
                    f"holding, {drawn.fixtures} fixtures; {drawn.carried} answers carried from the set before"
                    if drawn.built
                    else f"{project.id}: {drawn.reason}",
                )
            result.calibrations_closed.extend(
                fqn for fqn in answer.calibrations_closed if fqn not in result.calibrations_closed
            )
    finally:
        await close_channel_safely(state_channel)
    _log_pass(result)
    return result


def _log_pass(result: ClaimReviewSweepResult) -> None:
    """The pass's one line — said even at zero: a pass that found nothing moved and a pass that never
    ran must not read alike."""
    logger.info(
        "Knowledge-review sweep: projects=%d raised=%d already=%d obsoleted=%d "
        "closed_out_of_scope=%d paused=%d failed=%d calibrations drawn=%s closed=%s "
        "baselined=%d retaken=%d pairs compared=%d raised=%d unindexed=%d moved=%d reoriented=%d "
        "old_base queued=%d left=%d waiting=%d skipped=%s instrument_failures_reopened=%d "
        "kind_exempt=%d carried=%d carry_refused=%d carry_stale=%d carry_candidates=%d carry_holdouts=%d "
        "carry_paused=%d carry_unreadable=%d checks_pending=%d checks_measured=%d checks_still_pending=%d "
        "checks_unreadable=%d raised_confirmed=%d raised_unconfirmed=%d raised_unreadable=%d borrowed_same_commit=%d "
        "lines_inactive=%d closed_line_inactive=%d",
        result.projects, result.raised, result.already, result.obsoleted,
        result.closed_out_of_scope, result.paused, len(result.failed),
        result.calibrations_drawn, result.calibrations_closed,
        result.baselined, result.baselines_retaken, result.pairs_compared, result.pairs_raised,
        result.pairs_unindexed, result.pairs_moved, result.pairs_reoriented,
        result.old_base_queued, result.old_base_left, result.old_base_waiting, result.old_base_skipped,
        result.instrument_failures_reopened, result.kind_exempt, result.carried, result.carry_refused,
        result.carry_stale, result.carry_candidates, result.carry_holdouts, result.carry_paused,
        result.carry_unreadable, result.checks_pending, result.checks_measured, result.checks_still_pending,
        result.checks_unreadable, result.raised_confirmed, result.raised_unconfirmed, result.raised_unreadable,
        result.borrowed_same_commit, result.lines_inactive, result.closed_line_inactive,
    )


async def _measure_step(project: Project, result: ClaimReviewSweepResult, beat: Paced) -> None:
    """KR-14: complete the checks the project's lines outran — one failure named in ``failed``, and
    the sweep of the project runs all the same, on the checks as they stand."""
    try:
        await _measure_project(project, result, beat)
    except Exception as exc:
        logger.warning("Completing the checks of project %s failed", project.id, exc_info=True)
        result.failed.append(f"{project.id}: completing checks: {exc}")


async def _measure_project(project: Project, result: ClaimReviewSweepResult, beat: Paced) -> None:
    """Ask git, once per repository and pair of commits, which files changed between the commit each
    listed check was made on and the one its line stands on — and hand graph-service the answers in its
    own spelling of a path. Called even when nothing is listed: what the last pass could not read is
    the panel's, and a pass that read everything clears it."""
    listing = await _list_pending_checks(project.id)
    names = {repository.id: repository.name for repository in project.repositories}
    answers: dict[tuple[str, str, str], tuple[tuple[str, ...], str]] = {}
    results: list[PendingCheckResult] = []
    for check in listing.checks:
        key = (check.repo_id, check.from_sha, check.to_sha)
        if key not in answers:
            beat(f"completing {project.id}/{check.repo_id}")
            answers[key] = await _changes(project.id, check, names)
        paths, why = answers[key]
        results.append(PendingCheckResult(
            claim_fqn=check.claim_fqn, changed_paths=list(paths), unreadable_reason=why,
            from_sha=check.from_sha, to_sha=check.to_sha,
        ))
    answer = await _complete_pending_checks(project.id, results)
    result.checks_pending += len(listing.checks) + listing.standing
    result.checks_measured += answer.measured
    result.checks_still_pending += answer.still_pending
    result.checks_unreadable += answer.unreadable


async def _changes(
    project_id: str, check: PendingCheck | UnconfirmedRaise, names: dict[str, str],
) -> tuple[tuple[str, ...], str]:
    """What changed between the two commits a check or a raise names, as the graph spells a path — or why not."""
    repo_dir, why = repo_dir_for(project_id, check.repo_id, names)
    if repo_dir is None:
        logger.warning("Asking git: the clone of %s/%s cannot be read — %s", project_id, check.repo_id, why)
        return (), why
    paths, why = await changed_paths(repo_dir, check.from_sha, check.to_sha)
    return tuple(project_relative(paths, names[check.repo_id])), why


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _list_pending_checks(project_id: str) -> ListPendingChecksResponse:
    """The project's checks to complete, on a channel of its own — asked again across a restart."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.list_pending_checks(ListPendingChecksRequest(project_id=project_id))
    finally:
        await close_channel_safely(channel)


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _complete_pending_checks(
    project_id: str, results: list[PendingCheckResult],
) -> CompletePendingChecksResponse:
    """Hand graph-service what git answered. Asked again safely: a check completed is listed no more,
    and a second answer about it finds the position moved and changes nothing (``stale``)."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.complete_pending_checks(
            CompletePendingChecksRequest(project_id=project_id, results=results),
        )
    finally:
        await close_channel_safely(channel)


def _tally(
    result: ClaimReviewSweepResult, project_id: str, answer: SweepClaimReviewsResponse,
    deliveries: KnowledgeDeliveries | None,
) -> None:
    """Add one project's sweep to the pass's counts."""
    result.old_base_queued += answer.found.get(REASON_OLD_BASE, 0)
    result.old_base_left += answer.old_base_left
    result.old_base_waiting += answer.old_base_waiting
    result.instrument_failures_reopened += answer.instrument_failures_reopened
    result.pairs_reoriented += answer.pairs_reoriented
    result.kind_exempt += answer.kind_exempt
    if answer.old_base_skipped and deliveries is not None:
        result.old_base_skipped.append(f"{project_id}: {answer.old_base_skipped}")
    result.raised += answer.raised
    result.already += answer.already
    result.obsoleted += answer.obsoleted
    result.closed_out_of_scope += answer.closed
    result.paused += int(answer.paused)
    result.baselined += answer.baselined
    result.baselines_retaken += answer.baselines_retaken
    result.carry_candidates += answer.carry_candidates
    result.carry_holdouts += answer.carry_holdouts
    result.carry_paused += int(answer.carry_paused)
    result.borrowed_same_commit += answer.borrowed_same_commit
    result.lines_inactive += answer.lines_inactive
    result.closed_line_inactive += answer.closed_line_inactive


async def _after_sweep(
    project: Project, answer: SweepClaimReviewsResponse, result: ClaimReviewSweepResult, beat: Paced,
) -> None:
    """KR-17, then KR-12: git judges what the sweep raised, and the carry reads its answer. Neither runs
    for a project whose review is switched off; the carry not while the project's holdouts pause it."""
    if answer.paused:
        return
    await _confirm_step(project, result, beat)
    if not answer.carry_paused:
        await _carry_step(project, result, beat)


async def _confirm_step(project: Project, result: ClaimReviewSweepResult, beat: Paced) -> None:
    """KR-17: the project's confirmation by git — one failure named in ``failed``, and the pass goes on."""
    try:
        await _confirm_project(project, result, beat)
    except Exception as exc:
        logger.warning("Confirming the raises of project %s by git failed", project.id, exc_info=True)
        result.failed.append(f"{project.id}: confirming raises by git: {exc}")


async def _confirm_project(project: Project, result: ClaimReviewSweepResult, beat: Paced) -> None:
    """Ask git, once per repository and pair of commits, which files changed between the commit each
    standing code task's position was checked on and the one its line stands on — and hand graph-service
    the answers in its own spelling of a path. Called even when nothing is listed: what the last pass
    judged is the panel's."""
    listing = await _list_unconfirmed_raises(project.id)
    names = {repository.id: repository.name for repository in project.repositories}
    answers: dict[tuple[str, str, str], tuple[tuple[str, ...], str]] = {}
    findings: list[RaiseFinding] = []
    for raised in listing.raises:
        key = (raised.repo_id, raised.from_sha, raised.to_sha)
        if key not in answers:
            beat(f"confirming {project.id}/{raised.repo_id}")
            answers[key] = await _changes(project.id, raised, names)
        paths, why = answers[key]
        findings.append(RaiseFinding(
            request_fqn=raised.request_fqn, changed_paths=list(paths), unreadable_reason=why,
            from_sha=raised.from_sha, to_sha=raised.to_sha,
        ))
    answer = await _confirm_raises(project.id, findings)
    result.raised_confirmed += answer.confirmed
    result.raised_unconfirmed += answer.unconfirmed
    result.raised_unreadable += answer.unreadable


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _list_unconfirmed_raises(project_id: str) -> ListUnconfirmedRaisesResponse:
    """The project's code tasks for git to judge, on a channel of its own — asked again across a restart."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.list_unconfirmed_raises(ListUnconfirmedRaisesRequest(project_id=project_id))
    finally:
        await close_channel_safely(channel)


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _confirm_raises(project_id: str, findings: list[RaiseFinding]) -> ConfirmRaisesResponse:
    """Hand graph-service what git answered. Asked again safely: a task judged is listed no more, and a
    second answer about it finds it judged and changes nothing (``stale``)."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.confirm_raises(ConfirmRaisesRequest(project_id=project_id, findings=findings))
    finally:
        await close_channel_safely(channel)


async def _carry_step(project: Project, result: ClaimReviewSweepResult, beat: Paced) -> None:
    """KR-12: the project's carry — one failure named in ``failed``, and the pass goes on."""
    try:
        await _carry_project(project, result, beat)
    except Exception as exc:
        logger.warning("Carrying the verdicts of project %s failed", project.id, exc_info=True)
        result.failed.append(f"{project.id}: carrying verdicts: {exc}")


async def _carry_project(project: Project, result: ClaimReviewSweepResult, beat: Paced) -> None:
    """Read again, at the commit each would stand on, the quotes of the verdicts the sweep offered to
    the carry — one `git cat-file` per repository — and tell graph-service what was found. A candidate
    whose clone cannot be read is not judged: it stays offered for the next pass (KR-12)."""
    listing = await _list_carry_candidates(project.id)
    names = {repository.id: repository.name for repository in project.repositories}
    by_repo: dict[str, list[CarryCandidate]] = {}
    for candidate in listing.candidates:
        by_repo.setdefault(candidate.repo_id, []).append(candidate)
    verdicts: list[CarryVerdict] = []
    for repo_id, candidates in sorted(by_repo.items()):
        beat(f"carrying {project.id}/{repo_id}")
        repo_dir, why = repo_dir_for(project.id, repo_id, names)
        if repo_dir is None:
            logger.warning("Carry: %d candidate(s) of project %s wait — %s", len(candidates), project.id, why)
            result.carry_unreadable += len(candidates)
            continue
        verdicts += await _found_in(repo_dir, candidates, names[repo_id])
    if not verdicts:
        return
    answer = await _carry_claim_reviews(project.id, verdicts)
    result.carried += answer.carried
    result.carry_refused += answer.refused
    result.carry_stale += answer.stale


async def _found_in(repo_dir: Path, candidates: list[CarryCandidate], repo_name: str) -> list[CarryVerdict]:
    blobs = await files_at(repo_dir, {(c.sha, path) for c in candidates for path in wanted_files(c, repo_name)})
    found = [(c, quotes_found(c, blobs, repo_name)) for c in candidates]
    return [CarryVerdict(request_fqn=c.request_fqn, found=ok, why=why) for c, (ok, why) in found]


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _list_carry_candidates(project_id: str) -> ListCarryCandidatesResponse:
    """What the project offers to the carry, on a channel of its own — asked again across a restart."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.list_carry_candidates(
            ListCarryCandidatesRequest(project_id=project_id, limit=CARRY_CANDIDATES_PER_PASS),
        )
    finally:
        await close_channel_safely(channel)


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _carry_claim_reviews(project_id: str, verdicts: list[CarryVerdict]) -> CarryClaimReviewsResponse:
    """Tell graph-service what was found. Asked again safely: a request carried or refused is no longer
    offered, so a second answer to the same findings finds it stale and changes nothing."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.carry_claim_reviews(CarryClaimReviewsRequest(project_id=project_id, verdicts=verdicts))
    finally:
        await close_channel_safely(channel)


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _switched_off(project_id: str) -> bool:
    """Whether the project switched its knowledge review off, asked again across a review-service
    restart like the sweep itself."""
    controls = await knowledge_review_controls(
        project_id, timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    return not controls.enabled


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _sweep_project(
    project_id: str, *, paused: bool, deliveries: KnowledgeDeliveries | None = None,
) -> SweepClaimReviewsResponse:
    """One project's sweep on a channel of its own — a refused connection means graph-service
    restarted, and the next attempt must not reuse the channel that saw it go. ``deliveries`` None:
    they could not be read, and graph-service queues no old base this pass."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.sweep_claim_reviews(SweepClaimReviewsRequest(
            project_id=project_id,
            quiet_window_seconds=settings.claim_review_quiet_window_seconds,
            # KR-6: the wait a task raised by a move of code sits out. Only this message carries it —
            # a pair ask has no code event behind it, so `RaisePairReviewsRequest` has no such field.
            code_quiet_window_seconds=settings.claim_review_code_quiet_window_seconds,
            paused=paused,
            deliveries=deliveries,
        ))
    finally:
        await close_channel_safely(channel)


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _deliveries(project_id: str) -> KnowledgeDeliveries:
    """How often the HOOK showed agents each of the project's entries whole or quoted in the last
    `claim_review_delivery_window_days` days, as telemetry keeps it (hashed addresses) — the weight
    every standing request carries, and the queue takes the weighed ones first (KR-9, R-KR-07).

    What the weight does not count — read this before trusting it. Entries agents read through MCP
    tools only: `tool_count` grows on ANY tool whose answer names the entry and has no tier of what it
    showed (68 % of it is `list_knowledge` titles, measured 2026-10-21), and the reviewer's own agent
    tier reads entries through `get_knowledge` and `brief_me_on`, so counting MCP reads would weigh the
    queue by the reviewer itself. Ticket distillation, agents on a VM and sessions without hooks are
    therefore unseen: 152 of 472 standing requests on stable 2026-10-21 were about entries read only
    that way, and they wait among the unread, by change and date, until KR-11
    (`knowledge/note/8e62b1ba88274faeab5d1aabd77a154d`). Nor `shown_named` (a name carries no stale
    text) nor `hook_count` alone (a delivery with no report of what was shown).

    An empty map is «nobody was shown anything»; the caller's None, «could not be read». A sweep has
    no tenant: the lens is every company, narrowed to the project (ADR-065). The aggregate answers at
    most `MAX_ACCESS_ROWS` rows, the window's most delivered; an entry past them reads 0.
    """
    window_days = settings.claim_review_delivery_window_days
    telemetry, channel = create_stub(
        TelemetryServiceStub, settings.telemetry_service_host,
        timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        answer = await telemetry.list_knowledge_access(ListKnowledgeAccessRequest(
            project_id=project_id, limit=0, scope=scope_every_company(), window_days=window_days,
        ))
    finally:
        await close_channel_safely(channel)
    shown = {entry.fqn: entry.shown_whole + entry.shown_quoted for entry in answer.entries}
    return KnowledgeDeliveries(
        by_identifier={fqn: weight for fqn, weight in shown.items() if weight > 0}, window_days=window_days,
    )


async def _pair_project(
    project_id: str, result: ClaimReviewSweepResult, beat: Paced, deliveries: KnowledgeDeliveries | None,
) -> None:
    """Compare the project's new and edited entries with their nearest neighbours (KC-2.20)."""
    listing = await _list_entries_to_pair(project_id)
    if not listing:
        return
    vector, channel = create_stub(
        VectorServiceStub, settings.vector_service_host,
        timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    asks: list[PairAsk] = []
    try:
        # Asked of the bulk fetch, never read off a search: a search by a point id answers the point's
        # neighbours WITHOUT the point and a missing point with nothing, so "indexed, nothing similar"
        # and "not indexed" read the same there (2026-10-07: every new entry was taken for unindexed).
        indexed = await _indexed(vector, [item.entry_fqn for item in listing])
        for item in listing:
            beat(f"pairing {project_id}")
            if knowledge_point_id(item.entry_fqn) not in indexed:
                # No vector yet: recording it compared with nothing would lose the comparison.
                result.pairs_unindexed += 1
                continue
            found = await _neighbours(vector, project_id, item.entry_fqn)
            asks.append(PairAsk(
                entry_fqn=item.entry_fqn, line_fqn=item.line_fqn, entry_hash=item.entry_hash,
                candidates=[
                    PairCandidate(entry_fqn=fqn, score=score)
                    for fqn, score in found if fqn != item.entry_fqn and "::knowledge/" in fqn
                ],
            ))
    finally:
        await close_channel_safely(channel)
    await _raise_pair_batches(project_id, asks, deliveries, result, beat)


async def _raise_pair_batches(
    project_id: str, asks: list[PairAsk], deliveries: KnowledgeDeliveries | None,
    result: ClaimReviewSweepResult, beat: Paced,
) -> None:
    """Raise ``asks`` a batch at a time; the pair tasks carry the weights the sweep read (KR-9) —
    none when it could not read them."""
    for start in range(0, len(asks), PAIR_RAISE_BATCH):
        beat(f"raising pairs for {project_id}")
        raised = await _raise_pairs(project_id, asks[start:start + PAIR_RAISE_BATCH], deliveries)
        result.pairs_compared += raised.compared
        result.pairs_raised += raised.raised
        result.pairs_moved += raised.moved


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _neighbours(
    vector: VectorServiceStub, project_id: str, entry_fqn: str,
) -> list[tuple[str, float]]:
    """The entry's nearest OTHER points in the knowledge index at or above the pair bar: a search by a
    point id never answers the point itself (measured against a real Qdrant in
    tests/integration/test_a_point_s_neighbours_never_include_the_point_qdrant.py).

    The bar is the pair bar of the model that ANSWERED (ADR-199), read off the answer: during a move
    between models the registry and the generation serving the index disagree, and the cosines are on
    the generation's scale. Cutting the nearest `PAIR_SEARCH_LIMIT` afterwards keeps exactly what a
    threshold at the source would have kept — the answer is ordered by score."""
    answer = await vector.search(SearchRequest(
        collection_name=KNOWLEDGE_COLLECTION, point_id=knowledge_point_id(entry_fqn),
        limit=PAIR_SEARCH_LIMIT, filter={"project_id": project_id},
    ))
    floor = pair_candidate_floor_for_model(model_that_answered(answer.model, KNOWLEDGE_COLLECTION))
    return [(r.fqn.value, float(r.score)) for r in answer.results if r.score >= floor]


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _indexed(vector: VectorServiceStub, entry_fqns: list[str]) -> set[str]:
    """The point ids of the entries that have a vector in the knowledge index — one call for a listing
    (at most `PAIR_ENTRIES_PER_LISTING` ids): the bulk fetch returns exactly the points that are there."""
    answer = await vector.bulk_fetch_vectors(BulkFetchVectorsRequest(
        collection_name=KNOWLEDGE_COLLECTION,
        point_ids=sorted({knowledge_point_id(fqn) for fqn in entry_fqns}),
    ))
    return {fetched.id for fetched in answer.vectors}


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _list_entries_to_pair(project_id: str) -> list[EntryToPair]:
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return list((await graph.list_entries_to_pair(ListEntriesToPairRequest(project_id=project_id))).items)
    finally:
        await close_channel_safely(channel)


@retry_with_backoff(
    max_attempts=_SWEEP_ATTEMPTS,
    min_wait=0.5,
    max_wait=4.0,
    retry_if=is_upstream_fault_or_connection_error,
)
async def _raise_pairs(
    project_id: str, asks: list[PairAsk], deliveries: KnowledgeDeliveries | None,
) -> RaisePairReviewsResponse:
    """One batch of pair asks — asked again across a graph-service restart: requests and comparisons
    are keyed by the state they describe, so a raise that ran and lost its answer adds nothing."""
    graph, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(CLAIM_REVIEW_SWEEP_BUDGET_S),
    )
    try:
        return await graph.raise_pair_reviews(RaisePairReviewsRequest(
            project_id=project_id,
            quiet_window_seconds=settings.claim_review_quiet_window_seconds,
            items=asks,
            deliveries=deliveries,
        ))
    finally:
        await close_channel_safely(channel)
