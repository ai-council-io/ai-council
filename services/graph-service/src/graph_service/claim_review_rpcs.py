"""Knowledge review RPCs: the sweep that raises reviews, the pairs to compare, the lease and the record of a
run's answers, the journal of what a verdict changed and its undo, the marks and claims a reader is shown,
the calibration of the reviewer, and the queue and health a person reads (KR, ADR-195).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ClaimDeltaRow,
    ClaimReviewOutcome,
    ClaimState,
    DomainJsonResponse,
    DueClaimReviewProject,
    DueKnowledgeReviewCalibration,
    EntryMark,
    EntryMarkRelation,
    EntryToPair,
    GetKnowledgeReviewHealthRequest,
    GetKnowledgeReviewQueueRequest,
    KnowledgeDeliveries,
    KnowledgeReviewCalibration,
    KnowledgeReviewCalibrationDrawn,
    KnowledgeReviewHealthResponse,
    KnowledgeReviewProjectHealth,
    KnowledgeReviewProposal,
    KnowledgeReviewQueue,
    LeaseClaimReviewsRequest,
    LeaseClaimReviewsResponse,
    LeasedClaimReview,
    LeasedClaimSymbol,
    ListClaimDeltasRequest,
    ListClaimDeltasResponse,
    ListDueClaimReviewsRequest,
    ListDueClaimReviewsResponse,
    ListEntriesToPairRequest,
    ListEntriesToPairResponse,
    ListEntryClaimsRequest,
    ListEntryMarksRequest,
    ListEntryMarksResponse,
    ListKnowledgeReviewCalibrationsRequest,
    ListKnowledgeReviewCalibrationsResponse,
    ListKnowledgeReviewProposalsRequest,
    ListKnowledgeReviewProposalsResponse,
    RaisePairReviewsRequest,
    RaisePairReviewsResponse,
    RecordClaimReviewOutcomesRequest,
    RecordClaimReviewOutcomesResponse,
    RequestClaimReviewsRequest,
    RequestClaimReviewsResponse,
    RequestKnowledgeReviewCalibrationRequest,
    RequestKnowledgeReviewCalibrationResponse,
    SweepClaimReviewsRequest,
    SweepClaimReviewsResponse,
    UndoClaimDeltaRequest,
    UndoClaimDeltaResponse,
)
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS, reviewer_model
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from neo4j.exceptions import DriverError, Neo4jError

from graph_service.claim_review_diagnostics_wire import diagnostics_message
from graph_service.config import settings
from graph_service.domain import (
    branches,
    claim_application,
    claim_author_lines,
    claim_delivery,
    claim_journal,
    claim_pairs,
    claim_review_calibration,
    claim_review_diagnostics,
    claim_review_queue,
    claim_reviews,
    claim_revision_conflicts,
    ticket_links,
    visibility,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp

logger = logging.getLogger(__name__)


#: What the record of a run's answers may spend applying them (KC-2.7). The record's caller waits
#: `RECORD_TIMEOUT_S` (60 s) for the whole call; what does not fit, the hourly sweep applies.
RECORD_APPLY_BUDGET_S = 20


async def _finish_sweep(
    repo: Neo4jRepository, project_id: str,
) -> tuple[claim_application.ApplicationReport, int]:
    applied = await claim_application.apply_answered_reviews(repo, project_id=project_id)
    reopened = await claim_review_queue.reopen_instrument_failures(repo, project_id=project_id)
    try:
        await claim_review_diagnostics.observe_review_queue(repo, project_id=project_id)
    except (DriverError, Neo4jError):
        logger.warning("Could not observe knowledge-review stock for project %s", project_id, exc_info=True)
    return applied, reopened


def _sweep_answer(
    report: claim_reviews.SweepReport,
    drawn: Sequence[claim_review_calibration.BuildReport],
    applied: claim_application.ApplicationReport,
    closed: Sequence[str],
    reopened: int,
) -> SweepClaimReviewsResponse:
    """What one project's sweep did, as the wire carries it — every count as decided."""
    return SweepClaimReviewsResponse(
        enabled_at=report.enabled_at, lines=report.lines, found=dict(report.found), raised=report.raised,
        already=report.already, obsoleted=report.obsoleted, closed=report.closed, paused=report.paused,
        calibration=next((
            KnowledgeReviewCalibrationDrawn(
                built=d.built, calibration_fqn=d.calibration_fqn, probes=d.probes, replaced=d.replaced,
                judged=d.judged, without_line=d.without_line, reason=d.reason, code_outdated=d.code_outdated,
                code_holds=d.code_holds, fixtures=d.fixtures, carried=d.carried,
            )
            for d in drawn
        ), None),
        applications=dict(applied.counts), applications_left=applied.left, calibrations_closed=list(closed),
        baselined=report.baselined, baselines_retaken=report.baselines_retaken,
        pairs_initialised=report.pairs_initialised, work_landed=report.work_landed,
        old_base_left=report.old_base_left, old_base_waiting=report.old_base_waiting,
        old_base_skipped=report.old_base_skipped, instrument_failures_reopened=reopened,
        pairs_reoriented=report.pairs_reoriented, kind_exempt=report.kind_exempt,
        carry_candidates=report.carry_candidates, carry_holdouts=report.carry_holdouts,
        carry_paused=report.carry_paused, carry_answered=report.carry_answered, carry_agreed=report.carry_agreed,
        borrowed_same_commit=report.borrowed_same_commit, lines_inactive=report.lines_inactive,
        closed_line_inactive=report.closed_line_inactive,
    )


def _project_health_message(h: claim_review_queue.ProjectReviewHealth) -> KnowledgeReviewProjectHealth:
    """One project's review health as the wire carries it — every field as decided; the agreements
    stay unset when there is nothing to share."""
    return KnowledgeReviewProjectHealth(
        project_id=h.project_id, state=h.state, state_reason=h.state_reason, waiting=h.waiting, leased=h.leased,
        waiting_for_worker=h.waiting_for_worker, waiting_to_retry=h.waiting_to_retry,
        oldest_event_at=h.oldest_event_at, oldest_cause=h.oldest_cause, latest_cause=h.latest_cause,
        latest_cause_at=h.latest_cause_at, timed_from_raise=h.timed_from_raise, verdicts=h.verdicts,
        closed=h.closed, failed=h.failed, compared=h.compared, agreed=h.agreed, agreement=h.agreement,
        agreement_lower_bound=h.agreement_lower_bound, calibration=_calibration_message(h.calibration),
        applied=h.applied, held=h.held, awaiting_application=h.awaiting_application,
        mismatched=h.mismatched, raised_by_reason=dict(h.raised_by_reason), carried=h.carried,
        carry_holdouts_answered=h.carry_holdouts_answered, carry_holdouts_agreed=h.carry_holdouts_agreed,
        carry_paused=h.carry_paused, carry_agreement=h.carry_agreement, checks_pending=h.checks_pending,
        checks_pending_at=h.checks_pending_at, oversized_entries=h.oversized_entries, oversized_at=h.oversized_at,
        checks_measured=h.checks_measured, checks_unreadable=h.checks_unreadable,
        checks_unreadable_why=h.checks_unreadable_why, raises_closed=h.raises_closed,
        raises_confirmed=h.raises_confirmed, raises_unconfirmed=h.raises_unconfirmed,
        raises_unreadable=h.raises_unreadable, raises_unreadable_why=h.raises_unreadable_why,
        probes_today=h.probes_today, lines_worked_on=h.lines_worked_on, lines_inactive=h.lines_inactive,
        closed_line_inactive=h.closed_line_inactive, waiting_code=h.waiting_code, waiting_pairs=h.waiting_pairs,
        probes_waiting=h.probes_waiting, taken_today_code=h.taken_today_code, taken_today_pairs=h.taken_today_pairs,
    )


def _calibration_message(
    standing: claim_review_queue.CalibrationStanding | None,
) -> KnowledgeReviewCalibration | None:
    """A project's measurement of the reviewer as the wire carries it — every field as decided."""
    if standing is None:
        return None
    return KnowledgeReviewCalibration(
        state=standing.state, reason=standing.reason, probes=standing.probes,
        answered=standing.answered, unanswered=standing.unanswered, replaced=standing.replaced,
        named=standing.named, named_other=standing.named_other, unreplaced=standing.unreplaced,
        claimed=standing.claimed, change_share=standing.change_share, tpr_lower=standing.tpr_lower,
        fpr_upper=standing.fpr_upper, precision_lower=standing.precision_lower,
        prompt_identity=standing.prompt_identity, model=standing.model,
        finished_at=standing.finished_at, live_prompt_identity=standing.live_prompt_identity,
        live_model=standing.live_model, code_outdated=standing.code_outdated,
        code_marked=standing.code_marked, code_holds=standing.code_holds, code_wrong=standing.code_wrong,
        wrong_marks_per_100=standing.wrong_marks_per_100, wrong_marks_upper=standing.wrong_marks_upper,
        code_hit_lower=standing.code_hit_lower, code_holds_drawn=standing.code_holds_drawn,
        second_opinion_needed=standing.second_opinion_needed,
        code_task_not_judged=standing.code_task_not_judged,
        code_holds_with_diff=standing.code_holds_with_diff, code_wrong_with_diff=standing.code_wrong_with_diff,
        diff_pairs=standing.diff_pairs, diff_pairs_split=standing.diff_pairs_split,
        diff_pairs_hidden=standing.diff_pairs_hidden, diff_unshown=standing.diff_unshown,
        diff_split_per_100=standing.diff_split_per_100, judges_the_diff=standing.judges_the_diff,
        shape=standing.shape, holds_pool=standing.holds_pool,
        holds_pool_at=standing.holds_pool_at, fqn=standing.fqn, drawn_code_holds=standing.drawn_code_holds,
        requested_by=standing.requested_by, requested_at=standing.requested_at,
        fixture_holds=standing.fixture_holds, fixture_wrong=standing.fixture_wrong,
        fixture_grown=standing.fixture_grown, fixture_grown_marked=standing.fixture_grown_marked,
        fixture_outdated=standing.fixture_outdated, fixture_outdated_marked=standing.fixture_outdated_marked,
        fixture_unmet=standing.fixture_unmet, fixture_wrong_per_100=standing.fixture_wrong_per_100,
        fixture_grown_per_100=standing.fixture_grown_per_100, fixture_control=standing.fixture_control,
        fixture_wrong_upper=standing.fixture_wrong_upper, fixture_grown_upper=standing.fixture_grown_upper,
        more_code_is_not_outdated=standing.more_code_is_not_outdated, drawn_fixtures=standing.drawn_fixtures,
        carried=standing.carried, carried_from=standing.carried_from,
    )


def _named_line(project_id: str, line_fqn: str, repo_id: str, branch: str) -> str:
    """The line a journal read is narrowed to — by its address, or by repository and branch — or ""."""
    refusal = (
        "project_id is required" if not project_id
        else "name the line by line_fqn or by repo_id and branch, not both"
        if line_fqn and (repo_id or branch)
        else "repo_id and branch name a line together" if bool(repo_id) != bool(branch)
        else ""
    )
    if refusal:
        raise GRPCError(GRPCStatus.INVALID_ARGUMENT, refusal)
    try:
        return line_fqn or (branches.branch_fqn(project_id, repo_id, branch) if repo_id else "")
    except ValueError as exc:
        raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc


def _claim_state(state: Mapping[str, str] | None) -> ClaimState | None:
    """A position's state on the wire — None when there was none."""
    if not state:
        return None
    return ClaimState(**claim_journal.state_fields(state))


def _claim_delta_row(row: Mapping[str, Any]) -> ClaimDeltaRow:
    """One journal row on the wire — a delta, an undo, or a held verdict (KR-32), which carries why."""
    return ClaimDeltaRow(
        fqn=row.get("fqn", ""), op=row.get("op", ""), entry_fqn=row.get("entry_fqn", ""),
        entry_title=row.get("entry_title", ""), line_fqn=row.get("line_fqn", ""),
        repo_id=row.get("repo_id", ""), branch=row.get("branch", ""),
        claim_fqn=row.get("claim_fqn", ""),
        before=_claim_state(claim_journal.claim_state(row.get("before", ""))),
        after=_claim_state(claim_journal.claim_state(row.get("after", ""))),
        verdict_json=row.get("verdict", "") or "{}", request_fqn=row.get("request_fqn", ""),
        applied_at=row.get("applied_at", ""), applied_by=row.get("applied_by", ""),
        undoes=row.get("undoes", ""), undone_at=row.get("undone_at", ""),
        undone_by=row.get("undone_by", ""), tier=row.get("tier", ""),
        held_because=[str(reason) for reason in row.get("held_because") or []],
    )


def _entry_mark(mark: claim_delivery.EntryMark) -> EntryMark:
    """One entry's mark on the wire — every field as decided."""
    return EntryMark(
        entry_fqn=mark.entry_fqn, title=mark.title, mark=mark.mark, commit=mark.commit,
        divergence=mark.divergence, of_earlier_text=mark.of_earlier_text,
        replaced_by=[EntryMarkRelation(fqn=r.fqn, title=r.title, reason=r.reason) for r in mark.replaced_by],
        declared_replaced_by=[
            EntryMarkRelation(fqn=r.fqn, title=r.title, reason=r.reason) for r in mark.declared_replaced_by
        ],
    )


def _review_comparison(
    outcome: ClaimReviewOutcome,
) -> claim_review_queue.ReviewComparison | None:
    """The second pass set beside the first, when the run compared one (KC-2.6)."""
    c = outcome.comparison
    if c is None:
        return None
    return claim_review_queue.ReviewComparison(
        first_by=tuple(c.first_by), second_by=tuple(c.second_by),
        first_actions=tuple(c.first_actions), second_actions=tuple(c.second_actions),
        agreed=c.agreed,
    )


def _recorded_review_outcome(o: ClaimReviewOutcome) -> claim_review_queue.ReviewOutcome:
    """One outcome off the wire as the queue writes it — field for field (`ReviewOutcome`)."""
    return claim_review_queue.ReviewOutcome(
        request_fqn=o.request_fqn, kind=o.kind, answer_json=o.answer_json,
        cause=o.cause, model=o.model, answered_by=tuple(o.answered_by),
        reviewed_hash=o.reviewed_hash, other_reviewed_hash=o.other_reviewed_hash,
        checked_sha=o.checked_sha, checked_committed_at=o.checked_committed_at,
        passes=o.passes, confirmed_by=tuple(o.confirmed_by),
        comparison=_review_comparison(o), first_answered_by=tuple(o.first_answered_by),
        prompt_identity=o.prompt_identity, held_because=tuple(o.held_because),
        resume_at=o.resume_at, failure_kind=o.failure_kind, failed_in=o.failed_in,
        worker_identity=o.worker_identity, diff_shown=o.diff_shown, tier=o.tier,
        evidence_kind=o.evidence_kind,
    )


def _window(field: str, seconds: int, default: timedelta) -> timedelta:
    """The window a request names in ``field``: 0 — it named none, the service's ``default``; a
    negative one is refused rather than read as a length."""
    if seconds < 0:
        raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"{field} is a length of time, not {seconds}")
    return timedelta(seconds=seconds) if seconds else default


def _reading(deliveries: KnowledgeDeliveries | None) -> claim_reviews.Reading | None:
    """What the sweep read of the hook's deliveries (KR-9); unset — it could not read them."""
    return None if deliveries is None else claim_reviews.Reading(dict(deliveries.by_identifier), deliveries.window_days)


def _leased_review(item: claim_review_queue.LeasedReview) -> LeasedClaimReview:
    """One leased request on the wire, as the task it is — an unknown line is 0."""
    return LeasedClaimReview(
        request_fqn=item.request_fqn,
        task=item.task,
        entry_fqn=item.entry_fqn,
        entry_title=item.entry_title,
        entry_type=item.entry_type,
        entry_hash=item.entry_hash,
        current_hash=item.current_hash,
        content_chars=item.content_chars,
        entry_written_at=item.entry_written_at,
        reasons=list(item.reasons),
        raised_at=item.raised_at,
        attempts=item.attempts,
        from_commit=item.from_commit,
        diff_before=item.diff_before,
        symbols=[
            LeasedClaimSymbol(
                identity=symbol.identity, name=symbol.name, kind=symbol.kind,
                file_path=symbol.file_path, start_line=symbol.start_line or 0,
                end_line=symbol.end_line or 0, fingerprint_now=symbol.fingerprint_now,
                fingerprint_checked=symbol.fingerprint_checked, present=symbol.present,
            )
            for symbol in item.symbols
        ],
        affected_patterns=list(item.affected_patterns),
        symbols_total=item.symbols_total,
        other_entry_fqn=item.other_entry_fqn,
        other_entry_title=item.other_entry_title,
        other_entry_type=item.other_entry_type,
        other_entry_hash=item.other_entry_hash,
        other_content_chars=item.other_content_chars,
        other_written_at=item.other_written_at,
    )



def _sweep_windows(req: SweepClaimReviewsRequest) -> tuple[timedelta, timedelta]:
    quiet = _window("quiet_window_seconds", req.quiet_window_seconds, claim_reviews.DEFAULT_QUIET_WINDOW)
    code_quiet = _window(
        "code_quiet_window_seconds", req.code_quiet_window_seconds, claim_reviews.DEFAULT_CODE_QUIET_WINDOW,
    )
    return quiet, code_quiet


class ClaimReviewRpcs:
    """A project's knowledge review, from the sweep that raises it to the health it reports."""

    _repo: Neo4jRepository

    async def sweep_claim_reviews(
        self, sweep_claim_reviews_request: SweepClaimReviewsRequest,
    ) -> SweepClaimReviewsResponse:
        """Raise a knowledge-review request for every position whose state moved (ADR-195, KC-2.3)."""
        req = sweep_claim_reviews_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        quiet, code_quiet = _sweep_windows(req)
        reading = _reading(req.deliveries)
        # A copied project can have ticket history without a source poll to restore its provenance.
        await ticket_links.stamp_ticket_history(self._repo, req.project_id)
        report = await claim_reviews.sweep_claim_reviews(
            self._repo, project_id=req.project_id, quiet_window=quiet, code_quiet_window=code_quiet,
            serving=claim_reviews.Serving(paused=req.paused, active_days=settings.branch_overlay_active_days),
            repo_roots=await repository_roots.repo_roots(settings.state_service_host, req.project_id),
            reading=reading,
        )
        # A held entry the default line did not release is asked on its author's lines (HK-D25), on the lines this
        # sweep served; what it raised joins the sweep's report.
        await claim_author_lines.raise_on_author_lines(
            self._repo, project_id=req.project_id, reading=reading, report=report, quiet_window=quiet,
        )
        # Two branches' texts of one entry that a served line reads as a conflict are asked about by identity (BR-D5).
        await claim_revision_conflicts.raise_revision_conflicts(
            self._repo, project_id=req.project_id, report=report, quiet_window=quiet,
        )
        # The measurement of the reviewer (R-KR-20) keeps the sweep's hour: a draw where the live
        # reviewer has none, and every calibration whose probes no longer wait is closed. A project
        # whose review is switched off draws nothing — a draw is reviewer work too (KC-2.18).
        drawn = [] if req.paused else await claim_review_calibration.ensure_calibrations(
            self._repo, project_ids={req.project_id},
        )
        closed = await claim_review_calibration.settle_calibrations(self._repo)
        applied, reopened = await _finish_sweep(self._repo, req.project_id)
        return _sweep_answer(report, drawn, applied, closed, reopened)

    async def list_entries_to_pair(
        self, list_entries_to_pair_request: ListEntriesToPairRequest,
    ) -> ListEntriesToPairResponse:
        """The entries of each line not yet compared with their neighbours there (KC-2.20)."""
        req = list_entries_to_pair_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if req.limit < 0:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"limit is a count, not {req.limit}")
        items, more = await claim_pairs.entries_to_pair(
            self._repo, project_id=req.project_id,
            limit=req.limit or claim_reviews.PAIR_ENTRIES_PER_LISTING,
        )
        return ListEntriesToPairResponse(
            items=[EntryToPair(entry_fqn=i.entry_fqn, line_fqn=i.line_fqn, entry_hash=i.entry_hash) for i in items],
            more=more,
        )

    async def raise_pair_reviews(
        self, raise_pair_reviews_request: RaisePairReviewsRequest,
    ) -> RaisePairReviewsResponse:
        """Raise pair tasks for the closest neighbours each line can see, and record the comparison."""
        req = raise_pair_reviews_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        quiet = _window("quiet_window_seconds", req.quiet_window_seconds, claim_reviews.DEFAULT_QUIET_WINDOW)
        if any(not item.entry_fqn or not item.line_fqn or not item.entry_hash for item in req.items):
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "every item names its entry, its line and the content_hash it was listed at",
            )
        outcome = await claim_pairs.raise_pair_candidates(
            self._repo, project_id=req.project_id, quiet_window=quiet,
            asks=[
                claim_pairs.PairAsk(
                    entry_fqn=item.entry_fqn, line_fqn=item.line_fqn, entry_hash=item.entry_hash,
                    candidates=tuple((c.entry_fqn, float(c.score)) for c in item.candidates),
                    reading=_reading(req.deliveries),
                )
                for item in req.items
            ],
        )
        return RaisePairReviewsResponse(
            compared=outcome.compared, raised=outcome.raised, already=outcome.already,
            obsoleted=outcome.obsoleted, moved=outcome.moved,
        )

    async def lease_claim_reviews(
        self, lease_claim_reviews_request: LeaseClaimReviewsRequest,
    ) -> LeaseClaimReviewsResponse:
        """Take one line's due review requests for a run, with what its reviewer is told (KC-2.4)."""
        req = lease_claim_reviews_request
        refusal = (
            "project_id is required" if not req.project_id
            else "run_id is required — every outcome is written against the run that holds it"
            if not req.run_id
            else f"limit is how many requests a run takes, at least 1, not {req.limit}"
            if req.limit < 1
            else f"lease_seconds is how long the run holds them, not {req.lease_seconds}"
            if req.lease_seconds < 1
            else f"material_budget_chars is a size, not {req.material_budget_chars}"
            if req.material_budget_chars < 0
            else f"daily_budget is how many entries a day, at least 1, not {req.daily_budget}"
            if req.daily_budget is not None and req.daily_budget < 1
            else ""
        )
        if refusal:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, refusal)
        lease = await claim_review_queue.lease_claim_reviews(
            self._repo,
            project_id=req.project_id,
            run_id=req.run_id,
            limit=req.limit,
            lease_for=timedelta(seconds=req.lease_seconds),
            material_budget_chars=(
                req.material_budget_chars or claim_review_queue.DEFAULT_MATERIAL_BUDGET_CHARS
            ),
            probes=req.probes,
            daily_budget=req.daily_budget,
        )
        return LeaseClaimReviewsResponse(
            run_id=lease.run_id,
            line_fqn=lease.line_fqn,
            repo_id=lease.repo_id,
            branch=lease.branch,
            incarnation=lease.incarnation,
            checkout_sha=lease.checkout_sha,
            lease_until=lease.lease_until,
            items=[_leased_review(item) for item in lease.items],
            closed=lease.closed,
            checkout_committed_at=lease.checkout_committed_at,
            budget_left=lease.budget_left,
        )

    async def record_claim_review_outcomes(
        self, record_claim_review_outcomes_request: RecordClaimReviewOutcomesRequest,
    ) -> RecordClaimReviewOutcomesResponse:
        """Write what a review run said, for the requests it still holds (KC-2.4)."""
        req = record_claim_review_outcomes_request
        unknown = sorted({o.kind for o in req.outcomes} - claim_review_queue.OUTCOMES)
        refusal = (
            "project_id is required" if not req.project_id
            else "run_id is required — an outcome is written only by the run that holds it"
            if not req.run_id
            else f"unknown outcome kind(s) {unknown}; expected one of "
                 f"{sorted(claim_review_queue.OUTCOMES)}"
            if unknown
            else ""
        )
        if refusal:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, refusal)
        report = await claim_review_queue.record_claim_review_outcomes(
            self._repo,
            project_id=req.project_id,
            run_id=req.run_id,
            outcomes=[_recorded_review_outcome(o) for o in req.outcomes],
            probes=req.probes,
            orchestrator_identity=req.orchestrator_identity,
        )
        if req.probes:
            await claim_review_calibration.settle_calibrations(self._repo, fqns=sorted({
                claim_review_calibration.calibration_of_probe(o.request_fqn) for o in req.outcomes
            } - {""}))
        else:
            await self._apply_recorded_answers(
                req.project_id,
                [o.request_fqn for o in req.outcomes if o.kind == claim_review_queue.OUTCOME_ANSWERED
                 and o.request_fqn not in report.lost],
            )
        return RecordClaimReviewOutcomesResponse(
            answered=report.answered,
            closed=report.closed,
            retried=report.retried,
            failed=report.failed,
            waiting=report.waiting,
            lost=list(report.lost),
        )

    async def _apply_recorded_answers(self, project_id: str, request_fqns: list[str]) -> None:
        """Read the code of just-recorded verdicts while their line stands on the commit checked,
        then apply what nothing holds (KC-2.7) — inside a budget the record's caller can wait for.

        The answers are recorded already; a capture or an application that fails or runs out of
        time leaves them as they are, and the hourly sweep's pass applies them.
        """
        if not request_fqns:
            return
        try:
            async with asyncio.timeout(RECORD_APPLY_BUDGET_S):
                await claim_application.capture_code_checks(
                    self._repo, project_id=project_id, request_fqns=request_fqns,
                )
                await claim_application.apply_answered_reviews(
                    self._repo, project_id=project_id, request_fqns=request_fqns,
                )
        except Exception:
            logger.warning(
                "Applying %d just-recorded knowledge review verdict(s) of project %s failed or ran out "
                "of its %d s; the hourly sweep applies them", len(request_fqns), project_id,
                RECORD_APPLY_BUDGET_S, exc_info=True,
            )

    async def list_claim_deltas(
        self, list_claim_deltas_request: ListClaimDeltasRequest,
    ) -> ListClaimDeltasResponse:
        """The journal of what review verdicts did to positions, newest first (R-KR-27, R-KR-44)."""
        req = list_claim_deltas_request
        line_fqn = _named_line(req.project_id, req.line_fqn, req.repo_id, req.branch)
        page = await claim_journal.list_claim_deltas(
            self._repo, project_id=req.project_id, line_fqn=line_fqn, entry_fqn=req.entry_fqn,
            offset=req.offset, limit=req.limit,
        )
        return ListClaimDeltasResponse(
            deltas=[_claim_delta_row(row) for row in page.rows],
            total=page.total, has_more=page.has_more(req.offset),
        )

    async def list_knowledge_review_proposals(
        self, list_knowledge_review_proposals_request: ListKnowledgeReviewProposalsRequest,
    ) -> ListKnowledgeReviewProposalsResponse:
        """Answered verdicts not applied — not judged yet, held by their second opinion, or undone —
        with why (KC-2.7, KC-2.19). Its reader is the branch panel beside a code review (R-KR-44); no
        RPC applies one (KR-32)."""
        req = list_knowledge_review_proposals_request
        line_fqn = _named_line(req.project_id, req.line_fqn, req.repo_id, req.branch)
        page = await claim_journal.list_proposals(
            self._repo, project_id=req.project_id, line_fqn=line_fqn,
            offset=req.offset, limit=req.limit,
        )
        return ListKnowledgeReviewProposalsResponse(
            proposals=[
                KnowledgeReviewProposal(
                    request_fqn=str(row["request_fqn"]), entry_fqn=str(row["entry_fqn"]),
                    entry_title=str(row["entry_title"]), line_fqn=str(row["line_fqn"]),
                    repo_id=str(row["repo_id"]), branch=str(row["branch"]),
                    verdict_json=str(row["verdict_json"]), answered_at=str(row["answered_at"]),
                    model=reviewer_model(str(m) for m in row["answered_by"] or []),
                    confirmed_by=[str(m) for m in row["confirmed_by"] or []],
                    checked_sha=str(row["checked_sha"]), application=str(row["application"]),
                    held_because=[str(r) for r in row["held_because"] or []],
                    task=str(row["task"]), other_entry_fqn=str(row["other_entry_fqn"]),
                    other_entry_title=str(row["other_entry_title"]),
                    tier=str(row["tier"]),
                )
                for row in page.rows
            ],
            total=page.total, has_more=page.has_more(req.offset),
        )

    async def undo_claim_delta(
        self, undo_claim_delta_request: UndoClaimDeltaRequest,
    ) -> UndoClaimDeltaResponse:
        """Undo one applied delta for a person (R-KR-27): the inverse is journalled, the verdict
        reads as undone and nobody applies it again (KR-32)."""
        req = undo_claim_delta_request
        refusal = (
            "project_id is required" if not req.project_id
            else "delta_fqn names the journal row to undo" if not req.delta_fqn
            else "actor is required — the journal says who undid it" if not req.actor
            else ""
        )
        if refusal:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, refusal)
        outcome = await claim_application.undo_application(
            self._repo, project_id=req.project_id, delta_fqn=req.delta_fqn, actor=req.actor,
        )
        return UndoClaimDeltaResponse(
            undone_by=outcome.undone_by, refused=outcome.refused,
            refusal=claim_application.undo_refusal_words(outcome.refused),
        )

    async def list_entry_marks(
        self, list_entry_marks_request: ListEntryMarksRequest,
    ) -> ListEntryMarksResponse:
        """Which of the named entries review has marked, as a reader on the line is told now (KC-4.1)."""
        req = list_entry_marks_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if len(req.entry_fqns) > claim_delivery.ENTRY_MARKS_ASKED_MAX:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                f"{len(req.entry_fqns)} entries named; at most {claim_delivery.ENTRY_MARKS_ASKED_MAX} "
                "per request — name the newest",
            )
        read = await claim_delivery.entry_marks(
            self._repo, project_id=req.project_id,
            # The reader's line under the one lever every delivering read consults: with it off every
            # reader reads the base, as the delivery that showed these entries did.
            line=visibility.ReaderLine(branch=req.branch, repo_id=req.repo_id),
            apply_branch_scope=settings.branch_scoped_reads,
            entry_fqns=list(req.entry_fqns), caller_user_id=req.caller_user_id,
        )
        return ListEntryMarksResponse(marks=[_entry_mark(m) for m in read.marks], visible=read.visible)

    async def list_entry_claims(
        self, list_entry_claims_request: ListEntryClaimsRequest,
    ) -> DomainJsonResponse:
        """The listing's `claim` of each named entry, for a screen that names entries by title (KR-47)."""
        req = list_entry_claims_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if len(req.entry_fqns) > claim_delivery.ENTRY_MARKS_ASKED_MAX:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                f"{len(req.entry_fqns)} entries named; at most {claim_delivery.ENTRY_MARKS_ASKED_MAX} "
                "per request — name fewer",
            )
        read = await claim_delivery.entry_claims(self._repo, claim_delivery.ClaimsAsked(
            project_id=req.project_id, entry_fqns=list(req.entry_fqns), caller_user_id=req.caller_user_id,
            # The same lever the listing reads its line under: with it off every reader reads the base.
            line=visibility.ReaderLine(branch=req.branch, repo_id=req.repo_id),
            apply_branch_scope=settings.branch_scoped_reads,
        ))
        return _json_resp({"claims": read.claims, "visible": read.visible})

    async def list_due_claim_reviews(
        self, list_due_claim_reviews_request: ListDueClaimReviewsRequest,
    ) -> ListDueClaimReviewsResponse:
        """The projects holding due review requests, oldest first (KC-2.4)."""
        req = list_due_claim_reviews_request
        if req.limit < 1:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "limit must be at least 1 — a listing with no room answers nothing",
            )
        due = await claim_review_queue.due_claim_review_projects(self._repo, limit=req.limit)
        calibrations = await claim_review_calibration.due_calibration_probes(
            self._repo, limit=req.limit,
        )
        hold = await claim_review_queue.account_hold(self._repo)
        return ListDueClaimReviewsResponse(
            held_until=hold.until if hold else "", held_because=hold.cause if hold else "",
            projects=[
                DueClaimReviewProject(
                    project_id=p.project_id, due=p.due, oldest_raised_at=p.oldest_raised_at,
                    taken_today=p.taken_today, requested=p.requested,
                )
                for p in due
            ],
            calibrations=[
                DueKnowledgeReviewCalibration(
                    project_id=c.project_id, calibration_fqn=c.calibration_fqn, due=c.due, requested=c.requested,
                )
                for c in calibrations
            ],
        )

    async def get_knowledge_review_queue(
        self, get_knowledge_review_queue_request: GetKnowledgeReviewQueueRequest,
    ) -> KnowledgeReviewQueue:
        """One project's knowledge review queue for its settings page (KC-2.18, R-KR-53)."""
        req = get_knowledge_review_queue_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        now = datetime.now(UTC)
        queue = await claim_review_queue.knowledge_review_queue(self._repo, project_id=req.project_id, now=now)
        # Field for field: a field the queue gains and the message lacks fails here, not in silence.
        answer = KnowledgeReviewQueue(**asdict(queue))
        if req.include_diagnostics:
            answer.diagnostics = diagnostics_message(
                await claim_review_diagnostics.review_queue_diagnostics(self._repo, project_id=req.project_id, now=now)
            )
        return answer

    async def request_claim_reviews(
        self, request_claim_reviews_request: RequestClaimReviewsRequest,
    ) -> RequestClaimReviewsResponse:
        """A person asks for these entries to be reviewed now, first and outside the budget (R-KR-53)."""
        req = request_claim_reviews_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if not req.requested_by:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "requested_by is required — a request names who asked")
        try:
            answer = await claim_review_queue.request_claim_reviews(
                self._repo, project_id=req.project_id, entry_fqns=list(req.entry_fqns),
                requested_by=req.requested_by,
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return RequestClaimReviewsResponse(
            requested=answer.requested, not_waiting=answer.not_waiting,
            not_checked_by_code=answer.not_checked_by_code,
        )

    async def request_knowledge_review_calibration(
        self, request_knowledge_review_calibration_request: RequestKnowledgeReviewCalibrationRequest,
    ) -> RequestKnowledgeReviewCalibrationResponse:
        """A person asks for the project's running measurement to be answered now, outside the
        budget (R-KR-20, R-KR-53). A project with no running set answers with no calibration."""
        req = request_knowledge_review_calibration_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        if not req.requested_by:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "requested_by is required — a request names who asked")
        answer = await claim_review_calibration.request_calibration(
            self._repo, project_id=req.project_id, requested_by=req.requested_by,
        )
        return RequestKnowledgeReviewCalibrationResponse(
            calibration_fqn=answer.calibration_fqn, probes=answer.probes,
            requested_by=answer.requested_by, requested_at=answer.requested_at,
        )

    async def list_knowledge_review_calibrations(
        self, list_knowledge_review_calibrations_request: ListKnowledgeReviewCalibrationsRequest,
    ) -> ListKnowledgeReviewCalibrationsResponse:
        """Each reviewer's latest finished measurement on one project, and who answers it now
        (R-KR-39). Thin: which measurement counts for whom is the reader's to decide."""
        project_id = list_knowledge_review_calibrations_request.project_id
        if not project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        standings, reviewer = await claim_review_calibration.project_calibrations(
            self._repo, project_id,
        )
        return ListKnowledgeReviewCalibrationsResponse(
            calibrations=[
                message for message in (_calibration_message(s) for s in standings)
                if message is not None
            ],
            live_prompt_identity=reviewer.prompt_identity, live_model=reviewer.model,
        )

    async def get_knowledge_review_health(
        self, get_knowledge_review_health_request: GetKnowledgeReviewHealthRequest,
    ) -> KnowledgeReviewHealthResponse:
        """How every project's knowledge review is doing (KC-2.9, R-KR-36): what waits and why.

        Thin: the states and their reasons are `claim_review_queue.review_health`'s, and every field
        it decided travels as decided — the agreement stays unset when nothing was compared.
        """
        now = datetime.now(UTC)
        healths = await claim_review_calibration.attach_calibrations(
            self._repo, await claim_review_queue.knowledge_review_health(self._repo, now=now), now=now,
        )
        projects = [_project_health_message(h) for h in healths]
        if get_knowledge_review_health_request.include_diagnostics:
            observations = await claim_review_diagnostics.review_queue_diagnostics_by_project(
                self._repo, [p.project_id for p in projects], now=now,
            )
            for project in projects:
                project.diagnostics = diagnostics_message(observations[project.project_id])
        return KnowledgeReviewHealthResponse(
            projects=projects,
            window_seconds=int(claim_review_queue.HEALTH_WINDOW.total_seconds()),
            as_of=now.isoformat(),
            precision_confidence=claim_review_queue.PRECISION_CONFIDENCE,
            code_holds_to_draw=claim_review_calibration.CODE_HOLDS_TO_DRAW, entry_max_chars=ENTRY_MAX_CHARS,
        )
