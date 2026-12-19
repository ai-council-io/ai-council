"""The knowledge-review run end to end on a Temporal test server (ADR-195, KC-2.4, KC-2.19).

The real workflows run; every activity is a fake registered under the real name — the queue's RPCs,
the review checkout road, the staging of bodies and of a code task's diff, the mint and the host job
itself — so the
command sequence, the arguments each step receives and what the workflow makes of each answer are
the production ones.

What it holds: every request a run takes ends with an outcome the queue records — an answer with
the model that gave it and the hash of the body it judged (both bodies for a pair task); a code task
handed the diff of what changed, or the reason it has none; a refusal named; an entry too big
closed without a model; a whole run that could not stand its tree, mint its token or reach a
worker failing (or, for the worker, waiting) every request it held, with the sentence that says
why. The run's lease outlives everything the run can spend before it records, and the reviewer's
token outlives the job — both read off the run's own history. The dispatch starts a run only for
a project with due requests.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import pytest
from agent_job_worker.agent_runner import account_limit_error
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_QUEUE,
    KNOWLEDGE_REVIEW_ANSWERED,
    KNOWLEDGE_REVIEW_COULD_NOT_REVIEW,
    KNOWLEDGE_REVIEW_OUTCOMES,
    KNOWLEDGE_REVIEW_REFUSED,
    KnowledgeReviewInput,
    KnowledgeReviewItem,
    KnowledgeReviewOutcome,
    KnowledgeReviewSymbol,
    KnowledgeReviewToolFailure,
    KnowledgeReviewVerdict,
)
from ai_council_shared.knowledge_review import (
    ENTRY_MAX_CHARS,
    REASON_OLD_BASE,
    oversized_reason,
    verdict_json,
)
from graph_service.domain import claim_review_queue
from orchestrator_service.activities import review_identity
from orchestrator_service.activities.knowledge_review import (
    EVIDENCE_FIRST_CHECK,
    EVIDENCE_GIT_UNREADABLE,
    EVIDENCE_SHOWN,
    EVIDENCE_STAGING_FAILED,
    OUTCOME_UNREACHED,
    DueCalibrationWork,
    DueKnowledgeReviews,
    DueProjectWork,
    EvidenceAsk,
    KnowledgeReviewer,
    KnowledgeReviewImpediments,
    KnowledgeReviewLease,
    KnowledgeReviewOutcomeRecord,
    KnowledgeReviewRecordReport,
    StagedBodies,
    StagedBody,
    StagedEvidence,
    StagedEvidences,
    evidence_note,
)
from orchestrator_service.workflows.knowledge_review import (
    KnowledgeReviewDispatchInput,
    KnowledgeReviewDispatchWorkflow,
    KnowledgeReviewRunInput,
    KnowledgeReviewRunWorkflow,
    knowledge_review_calibration_run_id,
    knowledge_review_run_id,
)
from orchestrator_service.workflows.out_of_band import UNREACHED_ERROR_TYPE
from temporalio import activity
from temporalio.api.enums.v1 import EventType, ParentClosePolicy
from temporalio.client import WorkflowFailureError, WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

pytestmark = pytest.mark.requirement("R-KR-11", "R-KR-36", "R-KR-41")

QUEUE = "test-knowledge-review"
PID = "11111111-2222-3333-4444-555555555555"
REPO = "repo-1"
OWNER = "owner-1"


def _item(name: str, *, chars: int = 30, from_commit: str = "") -> KnowledgeReviewItem:
    """A code task about entry ``name``."""
    return KnowledgeReviewItem(
        request_fqn=f"{PID}::claim-review/{name}", entry_fqn=f"{PID}::knowledge/note/{name}",
        entry_title=f"title {name}", entry_type="note", entry_hash="h1", current_hash="h1",
        content_chars=chars, reasons=["code_changed"], from_commit=from_commit,
    )


def _pair_item(name: str, other: str) -> KnowledgeReviewItem:
    """A pair task: entry ``name`` asked about entry ``other``."""
    return KnowledgeReviewItem(
        request_fqn=f"{PID}::claim-review/{name}-{other}", task="pair",
        entry_fqn=f"{PID}::knowledge/note/{name}", entry_title=f"title {name}", entry_type="note",
        entry_hash="h1", current_hash=f"read-{name}", content_chars=30, reasons=["similar_entry"],
        other_entry_fqn=f"{PID}::knowledge/note/{other}", other_entry_title=f"title {other}",
        other_entry_hash=f"read-{other}", other_content_chars=30,
    )


X, Y, Z = _item("x"), _item("y"), _item("z")
BIG = _item("big", chars=ENTRY_MAX_CHARS + 1)


@dataclass
class _World:
    """What the fakes answer, and everything they were handed."""

    items: list[KnowledgeReviewItem] = field(default_factory=lambda: [X, Y, Z])
    checkout_sha: str = "c-overlay"
    #: The commit is newer than every entry unless a test says otherwise (KC-2.6).
    committed_at: str = "2026-09-29T17:00:36Z"
    written_at: str = "2026-09-20T08:00:00+00:00"
    #: Per model the job is asked for: who answered and the verdict per request — or the job's
    #: failure. A model not named here answers as ``verdicts`` says.
    by_model: dict[str, tuple[list[str], dict[str, KnowledgeReviewVerdict] | Exception]] = field(
        default_factory=dict,
    )
    identity: dict[str, str] = field(default_factory=lambda: {
        "remote": "https://forge/x.git", "remote_reason": "", "remote_next_step": "",
        "provider": "gitlab", "provider_repo_id": "7", "owner_id": OWNER, "owner_role": "admin",
        "company_id": "co-1", "unknown_reason": "", "repo_name": "x",
    })
    checkout_reason: str = ""
    #: Commits the clone does not hold: the staging task is then told the base could not be fetched.
    unresolved: set[str] = field(default_factory=set)
    unreadable: dict[str, str] = field(default_factory=dict)
    #: Calibration fixtures whose facts do not hold at the checkout (KC-2.36): why, by entry.
    known_answer_lost: dict[str, str] = field(default_factory=dict)
    #: A program entry's status, as the staging read it off the entry's tags (ADR-236, RM-2.3), by entry.
    program_status: dict[str, str] = field(default_factory=dict)
    #: What each staging was told of the checkout: its segments and its repository's directory.
    staged_at: list[tuple[list[str], str]] = field(default_factory=list)
    #: The line each staging read the bodies on: (repo_id, branch).
    staged_on: list[tuple[str, str]] = field(default_factory=list)
    token: str = "reviewer-token"
    verdicts: list[KnowledgeReviewVerdict] | None = None
    job_error: Exception | None = None
    tool_failures: list[KnowledgeReviewToolFailure] = field(default_factory=list)
    refused_tools: list[str] = field(default_factory=list)
    due: list[str] = field(default_factory=list)
    #: Due requests each project in ``due`` holds; with 3 per run, one slot's worth.
    due_count: int = 3
    running: list[str] = field(default_factory=list)
    running_unknown: str = ""
    cap: int = 2
    #: Calibrations whose probes wait (R-KR-20): (project, calibration, due).
    calibrations: list[tuple[str, str, int]] = field(default_factory=list)
    #: The prompt fingerprint the worker reports with every answer.
    prompt_identity: str = "kr-test-prompt"
    #: Who reviews the project's knowledge, as review-service reads its setting (R-KR-38).
    reviewer: str = "m-asked"
    reviewer_unusable: str = ""
    reviewer_error: Exception | None = None
    reviewers_asked: list[str] = field(default_factory=list)
    #: The rest of how the project is reviewed (KC-2.18): the default is the product's — reviewed,
    #: no second opinion, no daily limit.
    enabled: bool = True
    second_opinion: str = ""
    daily_budget: int | None = None
    #: What the queue says is left of the budget after a lease.
    budget_left: int | None = None
    no_eligible_probes: bool = False
    #: What the due listing says it held back, as ``<project>: <why>``.
    held_back: list[str] = field(default_factory=list)
    record_error: Exception | None = None
    # what was asked
    leases: list[list[Any]] = field(default_factory=list)
    staged: list[list[str]] = field(default_factory=list)
    mints: list[list[Any]] = field(default_factory=list)
    jobs: list[KnowledgeReviewInput] = field(default_factory=list)
    recorded: list[list[KnowledgeReviewOutcomeRecord]] = field(default_factory=list)
    reported: list[KnowledgeReviewImpediments] = field(default_factory=list)
    dropped: list[list[str]] = field(default_factory=list)
    checkouts: list[list[Any]] = field(default_factory=list)
    #: The diffs asked of the evidence step, and its failure when it should fail.
    evidence: list[list[EvidenceAsk]] = field(default_factory=list)
    evidence_error: Exception | None = None
    released: list[list[str]] = field(default_factory=list)
    records_probes: list[bool] = field(default_factory=list)
    leased_probes: list[bool] = field(default_factory=list)
    minted_blind: list[bool] = field(default_factory=list)


def _fakes(world: _World) -> list[Any]:  # noqa: C901 — one fake per activity, nothing more
    @activity.defn(name="list_due_knowledge_reviews")
    async def _due() -> DueKnowledgeReviews:
        return DueKnowledgeReviews(
            projects=list(world.due), entries_per_run=3,
            work=[DueProjectWork(project_id=pid, due=world.due_count) for pid in world.due],
            running=list(world.running), running_unknown=world.running_unknown,
            runs_in_flight=world.cap, held_back=list(world.held_back),
            calibrations=[
                DueCalibrationWork(project_id=p, calibration_fqn=c, due=n) for p, c, n in world.calibrations
            ],
        )

    def _leased(
        project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None, *,
        probes: bool,
    ) -> KnowledgeReviewLease:
        world.leases.append([project_id, run_id, limit, lease_seconds, daily_budget])
        world.leased_probes.append(probes)
        items = world.items if project_id == PID and not (probes and world.no_eligible_probes) else []
        return KnowledgeReviewLease(
            run_id=run_id, line_fqn=f"{PID}::branch/{REPO}/feat", repo_id=REPO, branch="feat",
            checkout_sha=world.checkout_sha, lease_until="later", closed=1, items=list(items),
            checkout_committed_at=world.committed_at, budget_left=world.budget_left,
        )

    @activity.defn(name="lease_knowledge_reviews")
    async def _lease(
        project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None = None,
    ) -> KnowledgeReviewLease:
        return _leased(project_id, run_id, limit, lease_seconds, daily_budget, probes=False)

    @activity.defn(name="lease_knowledge_review_probes")
    async def _lease_probes(
        project_id: str, run_id: str, limit: int, lease_seconds: int, daily_budget: int | None = None,
    ) -> KnowledgeReviewLease:
        return _leased(project_id, run_id, limit, lease_seconds, daily_budget, probes=True)

    @activity.defn(name="resolve_review_identity")
    async def _identity(project_id: str, repo_id: str) -> dict[str, str]:
        del project_id, repo_id
        return dict(world.identity)

    @activity.defn(name="resolve_review_bases")
    async def _bases(
        project_id: str, repo_id: str, remote: str, wanted: list[str], owner_id: str = "",
        provider: str = "", provider_repo_id: str = "", fork_of: list[str] | None = None,
    ) -> dict[str, Any]:
        del project_id, repo_id, remote, owner_id, provider, provider_repo_id, fork_of
        return {
            "resolvable": sorted(set(wanted) - world.unresolved),
            "unresolved_reason": "the commit was not fetched" if set(wanted) & world.unresolved else "",
            "unreadable_reason": "", "credential_reason": "", "deepened": False,
        }

    @activity.defn(name="stand_up_review_checkout")
    async def _checkout(
        project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
    ) -> dict[str, str]:
        world.checkouts.append([project_id, repo_id, sha, name, hold_seconds])
        return {"reason": world.checkout_reason}

    @activity.defn(name="stage_knowledge_review_bodies")
    async def _stage(  # noqa: PLR0913 — the activity's own arguments
        project_id: str, run_id: str, entry_fqns: list[str], checkout_segments: list[str] | None = None,
        repo_name: str = "", repo_id: str = "", branch: str = "",
    ) -> StagedBodies:
        del project_id, run_id
        world.staged.append(list(entry_fqns))
        world.staged_on.append((repo_id, branch))
        world.staged_at.append((list(checkout_segments or []), repo_name))
        return StagedBodies(bodies=[
            StagedBody(entry_fqn=fqn, unreadable=world.unreadable[fqn])
            if fqn in world.unreadable
            else StagedBody(entry_fqn=fqn, content_hash="h", known_answer_lost=world.known_answer_lost[fqn])
            if fqn in world.known_answer_lost
            else StagedBody(
                entry_fqn=fqn, body_ref=f"{i}.md", content_hash=f"read-{fqn.rsplit('/', 1)[-1]}",
                chars=30, written_at=world.written_at, program_status=world.program_status.get(fqn, ""),
            )
            for i, fqn in enumerate(entry_fqns)
        ])

    @activity.defn(name="stage_knowledge_review_evidence")
    async def _evidence(
        project_id: str, run_id: str, repo_id: str, to_commit: str, asks: list[EvidenceAsk],
    ) -> StagedEvidences:
        del project_id, run_id, repo_id, to_commit
        world.evidence.append(list(asks))
        if world.evidence_error is not None:
            raise world.evidence_error
        # As the activity answers (tests/unit/test_orchestrator/test_a_code_task_is_given_the_diff_of_
        # what_changed.py): a diff from the commit asked, or, for a probe asked with a diff, from the
        # parent of the change before the commit it names — which the task then names.
        return StagedEvidences(evidence=[
            StagedEvidence(request_fqn=a.request_fqn, evidence_ref=f"{i}.diff", kind=EVIDENCE_SHOWN,
                           from_commit=f"base-of-{a.diff_before}")
            if a.diff_before
            else StagedEvidence(request_fqn=a.request_fqn, evidence_ref=f"{i}.diff", kind=EVIDENCE_SHOWN,
                                from_commit=a.from_commit)
            if a.from_commit else StagedEvidence(
                request_fqn=a.request_fqn, kind=EVIDENCE_FIRST_CHECK,
                note=evidence_note(EVIDENCE_FIRST_CHECK),
            )
            for i, a in enumerate(asks)
        ])

    @activity.defn(name="mint_knowledge_review_token")
    async def _mint(owner_id: str, company_id: str, branch: str, ttl_seconds: int) -> str:
        world.mints.append([owner_id, company_id, branch, ttl_seconds])
        world.minted_blind.append(False)
        return world.token

    @activity.defn(name="mint_blind_knowledge_review_token")
    async def _mint_blind(owner_id: str, company_id: str, branch: str, ttl_seconds: int) -> str:
        world.mints.append([owner_id, company_id, branch, ttl_seconds])
        world.minted_blind.append(True)
        return world.token

    @activity.defn(name="run_knowledge_review")
    async def _job(job: KnowledgeReviewInput) -> KnowledgeReviewOutcome:
        world.jobs.append(job)
        if world.job_error is not None:
            raise world.job_error
        if job.model in world.by_model:
            answered_by, answers = world.by_model[job.model]
            if isinstance(answers, Exception):
                raise answers
            return KnowledgeReviewOutcome(
                verdicts=[answers[i.request_fqn] for i in job.items if i.request_fqn in answers],
                answered_by=list(answered_by), tool_failures=list(world.tool_failures),
                prompt_identity=world.prompt_identity,
            )
        verdicts = world.verdicts if world.verdicts is not None else [
            _verdict(item, KNOWLEDGE_REVIEW_ANSWERED) for item in job.items
        ]
        return KnowledgeReviewOutcome(
            verdicts=verdicts, answered_by=["m-real"], tool_failures=list(world.tool_failures),
            refused_tools=list(world.refused_tools), prompt_identity=world.prompt_identity,
        )

    def _recorded(outcomes: list[KnowledgeReviewOutcomeRecord], *, probes: bool) -> KnowledgeReviewRecordReport:
        world.recorded.append(list(outcomes))
        world.records_probes.append(probes)
        if world.record_error is not None:
            raise world.record_error
        return KnowledgeReviewRecordReport(
            answered=sum(o.kind == KNOWLEDGE_REVIEW_ANSWERED for o in outcomes),
        )

    @activity.defn(name="record_knowledge_review")
    async def _record(
        project_id: str, run_id: str, outcomes: list[KnowledgeReviewOutcomeRecord],
    ) -> KnowledgeReviewRecordReport:
        del project_id, run_id
        return _recorded(outcomes, probes=False)

    @activity.defn(name="record_knowledge_review_probes")
    async def _record_probes(
        project_id: str, run_id: str, outcomes: list[KnowledgeReviewOutcomeRecord],
    ) -> KnowledgeReviewRecordReport:
        del project_id, run_id
        return _recorded(outcomes, probes=True)

    @activity.defn(name="report_knowledge_review_impediments")
    async def _report(report: KnowledgeReviewImpediments) -> int:
        world.reported.append(report)
        return 1

    @activity.defn(name="drop_knowledge_review_material")
    async def _drop(project_id: str, run_id: str) -> None:
        world.dropped.append([project_id, run_id])

    @activity.defn(name="release_review_checkout")
    async def _release(project_id: str, repo_id: str, name: str) -> bool:
        world.released.append([project_id, repo_id, name])
        return True

    @activity.defn(name="knowledge_reviewer_of")
    async def _reviewer(project_id: str) -> KnowledgeReviewer:
        world.reviewers_asked.append(project_id)
        if world.reviewer_error is not None:
            raise world.reviewer_error
        return KnowledgeReviewer(
            model=world.reviewer, unusable=world.reviewer_unusable, enabled=world.enabled,
            second_opinion=world.second_opinion, daily_budget=world.daily_budget,
        )

    return [
        _due, _lease, _lease_probes, _identity, _bases, _checkout, _stage, _evidence, _mint, _mint_blind, _job,
        _record, _record_probes, _report, _drop, _release, _reviewer,
    ]


def _verdict(item: KnowledgeReviewItem, outcome: str, cause: str = "") -> KnowledgeReviewVerdict:
    """A verdict as the worker returns it; an answer is one that marks nothing."""
    answer = _answer(item) if outcome == KNOWLEDGE_REVIEW_ANSWERED else ""
    return KnowledgeReviewVerdict(
        request_fqn=item.request_fqn, entry_fqn=item.entry_fqn, outcome=outcome,
        answer_json=answer, cause=cause,
    )


async def _serve(workers: Iterable[Worker]) -> list[asyncio.Task[None]]:
    async def _run(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    return [asyncio.create_task(_run(w)) for w in workers]


async def _stop(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _run(world: _World, *, probes: bool = False) -> tuple[Any, WorkflowHistory]:  # noqa: ANN401
    fakes = _fakes(world)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        tasks = await _serve([
            Worker(env.client, task_queue=QUEUE, workflows=[KnowledgeReviewRunWorkflow],
                   activities=fakes),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=fakes),
        ])
        try:
            handle = await env.client.start_workflow(
                KnowledgeReviewRunWorkflow.run,
                KnowledgeReviewRunInput(project_id=PID, limit=3, probes=probes),
                id=knowledge_review_run_id(PID), task_queue=QUEUE,
            )
            result = await asyncio.wait_for(handle.result(), timeout=60)
            history = await handle.fetch_history()
        finally:
            await _stop(tasks)
    return result, history


def _by_request(world: _World) -> dict[str, KnowledgeReviewOutcomeRecord]:
    [outcomes] = world.recorded
    return {o.request_fqn: o for o in outcomes}


# --- every request ends with an outcome ---------------------------------------------------------


@pytest.mark.parametrize("side", ["current_hash", "other_entry_hash"])
async def test_a_pair_whose_text_moved_after_the_lease_is_not_sent_to_the_reviewer(side: str) -> None:
    pair = _pair_item("x", "y")
    setattr(pair, side, "before-the-edit")
    world = _World(items=[pair])

    _, history = await _run(world)

    assert not world.jobs
    result = _by_request(world)[pair.request_fqn]
    assert result.kind == OUTCOME_UNREACHED
    assert "changed after the lease" in result.cause
    await Replayer(workflows=[KnowledgeReviewRunWorkflow]).replay_workflow(history)


async def test_nothing_due_costs_nothing() -> None:
    world = _World(items=[])

    result, _ = await _run(world)

    assert (result.taken, result.closed_gone) == (0, 1)
    assert (world.staged, world.mints, world.jobs, world.recorded, world.checkouts) == (
        [], [], [], [], [],
    )


async def test_the_reviewer_is_handed_each_entry_s_program_status() -> None:
    """The status the staging read off an entry's tags rides the task to the reviewer (ADR-236, decision 13):
    on a code task's entry, and on both entries of a pair. An entry of no program carries none."""
    pair = _pair_item("x", "y")
    world = _World(items=[Z, pair], program_status={X.entry_fqn: "open", Y.entry_fqn: "done", Z.entry_fqn: "deferred"})

    await _run(world)

    sent = {item.request_fqn: item for job in world.jobs for item in job.items}
    assert sent[Z.request_fqn].entry_program_status == "deferred"
    assert (sent[pair.request_fqn].entry_program_status, sent[pair.request_fqn].other_entry_program_status) == (
        "open", "done",
    )


async def test_every_request_gets_the_outcome_the_reviewer_gave_it() -> None:
    world = _World(items=[X, Y, Z, BIG], verdicts=[
        _verdict(X, KNOWLEDGE_REVIEW_ANSWERED),
        _verdict(Y, KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, "the cache is not in this tree"),
        _verdict(Z, KNOWLEDGE_REVIEW_REFUSED, "the reviewer refused instead of answering"),
    ])

    result, _ = await _run(world)

    outcomes = _by_request(world)
    x, y, z, big = (outcomes[i.request_fqn] for i in (X, Y, Z, BIG))
    assert (x.kind, x.answer_json, x.model, x.answered_by, x.reviewed_hash) == (
        "answered", _answer(X), "m-asked", ["m-real"], "read-x",
    )
    assert (y.kind, y.cause, y.reviewed_hash) == (
        "could_not_review", "the cache is not in this tree", "read-y",
    )
    assert (z.kind, z.cause) == ("refused", "the reviewer refused instead of answering")
    # Too big for one review: closed by the size, its body never staged, no model spent on it.
    assert (big.kind, big.cause, big.reviewed_hash) == (
        "could_not_review", oversized_reason(BIG.content_chars), "",
    )
    assert world.staged == [[X.entry_fqn, Y.entry_fqn, Z.entry_fqn]]
    [job] = world.jobs
    assert [i.entry_fqn for i in job.items] == [X.entry_fqn, Y.entry_fqn, Z.entry_fqn]
    assert [i.body_ref for i in job.items] == ["0.md", "1.md", "2.md"]
    assert (job.branch, job.commit, job.model, job.mcp_token) == (
        "feat", "c-overlay", "m-asked", "reviewer-token",
    )
    assert job.checkout_segments == [PID, REPO, result.run_id]
    assert job.material_segments == [PID, result.run_id]
    # The reviewer reads as the project's owner, narrowed to this line (R-KR-40).
    [[owner, company, branch, _ttl]] = world.mints
    assert (owner, company, branch) == (OWNER, "co-1", "feat")
    assert world.checkouts[0][:4] == [PID, REPO, "c-overlay", result.run_id]
    assert world.dropped == [[PID, result.run_id]]
    assert result.taken == 4


async def test_a_verdict_the_job_did_not_return_is_a_failure() -> None:
    world = _World(verdicts=[_verdict(X, KNOWLEDGE_REVIEW_ANSWERED)])

    await _run(world)

    outcomes = _by_request(world)
    assert outcomes[X.request_fqn].kind == "answered"
    for missing in (Y, Z):
        assert outcomes[missing.request_fqn].kind == "failed"
        assert "no verdict" in outcomes[missing.request_fqn].cause


async def test_an_entry_whose_body_could_not_be_read_fails_alone() -> None:
    world = _World(unreadable={Y.entry_fqn: "the entry is gone from the graph"})

    await _run(world)

    outcomes = _by_request(world)
    assert (outcomes[Y.request_fqn].kind, outcomes[Y.request_fqn].cause) == (
        "failed", "the entry is gone from the graph",
    )
    [job] = world.jobs
    assert [i.entry_fqn for i in job.items] == [X.entry_fqn, Z.entry_fqn]


@pytest.mark.requirement("R-KR-51")
async def test_a_fixture_no_longer_true_at_the_checkout_is_closed_unasked_with_its_reason() -> None:
    """KC-2.36: the staging checks a calibration fixture's facts in the run's checkout — it is told
    which, and its repository's directory — and a fixture whose facts do not hold there is closed, not
    asked and not failed: an answer about it would be scored against a known answer that is not one."""
    lost = "the calibration fixture's statement does not hold at this checkout: 'def f(a)' is no longer in x.py"
    world = _World(known_answer_lost={Y.entry_fqn: lost})

    await _run(world)

    outcomes = _by_request(world)
    assert (outcomes[Y.request_fqn].kind, outcomes[Y.request_fqn].cause) == ("could_not_review", lost)
    [job] = world.jobs
    assert Y.entry_fqn not in [i.entry_fqn for i in job.items], "a fixture whose answer was lost was asked"
    [(segments, repo_name)] = world.staged_at
    assert segments[0] == PID and len(segments) == 3 and repo_name == "x", "the staging was not told its checkout"


async def test_the_bodies_are_read_on_the_lease_s_line() -> None:
    """An entry has a text per line (ADR-233): the bodies are staged as the lease's line reads them, the text the
    verdict is judged against there (BR-4.4d)."""
    world = _World()

    await _run(world)

    assert world.staged_on == [(REPO, "feat")]


# --- a run that cannot stand fails every request with the reason --------------------------------


async def test_a_project_that_cannot_address_its_tree_fails_every_request_by_name() -> None:
    world = _World()
    world.identity["unknown_reason"] = "the project 1111 is gone. Next step: nothing"

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {"failed"}
    assert all(o.cause == "the project 1111 is gone. Next step: nothing" for o in outcomes.values())
    assert (world.staged, world.mints, world.jobs) == ([], [], [])
    assert world.dropped, "the run leaves no bodies behind, whatever stopped it"


async def test_the_bodies_are_dropped_even_when_the_run_itself_fails() -> None:
    """A record that could not be written fails the run — and the staged bodies still go: the
    run is the only one that knows its directory, and a failed run must not leave it behind."""
    world = _World(record_error=ApplicationError("graph-service is gone", non_retryable=True))

    with pytest.raises(WorkflowFailureError):
        await _run(world)

    assert len(world.dropped) == 1


async def test_the_run_releases_its_tree_when_it_is_done() -> None:
    """A tree is a whole commit on disk; the run that asked for it is the one that knows its
    reviewer has finished, and holding it to the end of its hold costs a tree per run."""
    world = _World()

    result, _ = await _run(world)

    assert world.released == [[PID, REPO, result.run_id]]


async def test_the_tree_is_released_even_when_the_run_fails() -> None:
    world = _World(record_error=ApplicationError("graph-service is gone", non_retryable=True))

    with pytest.raises(WorkflowFailureError):
        await _run(world)

    assert len(world.released) == 1


async def test_a_run_that_stood_no_tree_releases_none() -> None:
    world = _World()
    world.identity["unknown_reason"] = "the project is gone"

    await _run(world)

    assert (world.checkouts, world.released) == ([], [])


def _longest_run_world() -> _World:
    """A run as long as a run gets (KC-2.18): a verdict that marks and the project's second opinion,
    disagreeing — which calls no third."""
    return _World(items=[X], second_opinion="opus", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "opus": (OPUS, {X.request_fqn: _reviewed(X)}),
        "haiku": (HAIKU, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })


async def test_the_tree_is_held_for_everything_that_reads_it() -> None:
    """If the run dies before releasing it, the hold is what protects — and ends — the tree:
    it must outlive every step after the checkout up to the record, read off the history of a
    run that took every pass a run can (KC-2.6, KC-2.18)."""
    world = _longest_run_world()

    _, history = await _run(world)

    names = [s.activity_type.name for s in _scheduled(history)]
    after = _scheduled(history)[
        names.index("stand_up_review_checkout") + 1:names.index("record_knowledge_review")
    ]
    assert [s.activity_type.name for s in after].count("run_knowledge_review") == 2
    [[_, _, _, _, hold]] = world.checkouts
    assert hold >= sum(_worst_case_s(s) for s in after)


async def test_a_line_without_a_commit_fails_every_request_by_name() -> None:
    world = _World(checkout_sha="")

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {"failed"}
    assert all("no commit" in o.cause for o in outcomes.values())
    assert world.checkouts == []


async def test_a_tree_that_could_not_be_written_fails_every_request() -> None:
    world = _World(checkout_reason="git archive failed: disk full")

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {"failed"}
    assert all("disk full" in o.cause for o in outcomes.values())
    assert world.jobs == []


async def test_no_token_fails_every_request_and_names_the_signing_key() -> None:
    world = _World(token="")

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {"failed"}
    assert all("signing key" in o.cause for o in outcomes.values())
    assert world.jobs == []


@pytest.mark.requirement("R-KR-36")
async def test_a_job_nobody_took_waits_without_spending_an_attempt() -> None:
    world = _World(job_error=ApplicationError(
        "no agent-job-worker took run_knowledge_review within 60 s — the host agent-job-worker "
        "is not running", type=UNREACHED_ERROR_TYPE, non_retryable=True,
    ))

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {OUTCOME_UNREACHED}
    assert all("agent-job-worker is not running" in o.cause for o in outcomes.values())


@pytest.mark.requirement("R-KR-36")
async def test_a_job_the_account_limit_stopped_waits_without_spending_an_attempt() -> None:
    """The host's Claude account at its limit is not the reviewer's failure: the job did not run.

    On 2026-10-01 the limit's words reached 32 requests as failed attempts and two calibration
    probes failed for good. Raised by the host runner's own producer, it now waits like a job
    nobody took.
    """
    said = "You've hit your session limit · resets 8:30pm (Europe/Volgograd)"
    world = _World(job_error=account_limit_error(said))

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {OUTCOME_UNREACHED}
    assert all(said in o.cause and "at its limit" in o.cause for o in outcomes.values())
    assert all(o.resume_at == "" for o in outcomes.values()), "no reset was named"


@pytest.mark.requirement("R-KR-36")
async def test_a_job_the_account_limit_stopped_comes_back_when_the_limit_lifts() -> None:
    """2026-10-13: the weekly limit held the account for hours, and every request it stopped came
    back every fifteen minutes — a lease, a checkout and a refused run each time, all slots at
    once. The moment the client named travels to the queue with each request it stopped."""
    said = "You've hit your weekly limit · resets 2pm (Europe/Volgograd)"
    world = _World(job_error=account_limit_error(said, 1_792_494_000))

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {OUTCOME_UNREACHED}
    assert {o.resume_at for o in outcomes.values()} == {"2026-10-20T11:00:00+00:00"}


@pytest.mark.requirement("R-KR-36")
async def test_a_job_its_worker_was_stopped_under_waits_without_spending_an_attempt() -> None:
    """An operator restarting the host worker cuts the job with Temporal's `WorkerShutdown` — the
    reviewer did not fail it. Between 2026-10-01 and 10-06 eight requests and five probes spent all
    three attempts on restarts and closed for good."""
    world = _World(job_error=ApplicationError(
        "Worker is shutting down and this activity did not complete in time",
        type="WorkerShutdown",
    ))

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {OUTCOME_UNREACHED}
    assert all("WorkerShutdown" in o.cause for o in outcomes.values())


async def test_a_job_that_failed_fails_every_request_it_carried() -> None:
    world = _World(job_error=ApplicationError("the CLI exited 2", non_retryable=True))

    await _run(world)

    outcomes = _by_request(world)
    assert {o.kind for o in outcomes.values()} == {"failed"}
    assert all("the CLI exited 2" in o.cause for o in outcomes.values())


@pytest.mark.requirement("R-KR-12")
async def test_the_searches_that_failed_the_reviewer_reach_the_impediments_journal() -> None:
    failures = [
        KnowledgeReviewToolFailure(tool="mcp__ai-council__search_code", query='{"query": "q"}',
                                   why="Error: 500", observed=True),
        KnowledgeReviewToolFailure(tool="grep_code", query="lru_cache", why="empty; Grep found it"),
    ]
    world = _World(tool_failures=failures, refused_tools=["Bash"])

    result, _ = await _run(world)

    [report] = world.reported
    assert (report.project_id, report.run_id, report.branch) == (PID, result.run_id, "feat")
    assert report.failures == failures
    assert report.refused_tools == ["Bash"]
    assert report.entry_titles == ["title x", "title y", "title z"]


async def test_a_run_whose_searches_all_worked_reports_nothing() -> None:
    world = _World()

    await _run(world)

    assert world.reported == []


# --- the lease and the token outlive what they cover --------------------------------------------


def _seconds(duration: Any) -> float:  # noqa: ANN401 — a protobuf Duration
    return duration.seconds + duration.nanos / 1e9


def _worst_case_s(scheduled: Any) -> float:  # noqa: ANN401 — ActivityTaskScheduledEventAttributes
    """attempts x (pickup + start_to_close) + backoff — what Temporal was told at dispatch.

    The pickup counts only on the host queue. An in-stack step carries no pickup bound by design
    (`out_of_band.IN_STACK_QUEUES`): the server records its ``schedule_to_start`` as unbounded,
    and the worker that would take it is the one running this workflow.
    """
    policy = scheduled.retry_policy
    attempts = policy.maximum_attempts
    assert attempts > 0, f"{scheduled.activity_type.name} retries forever: no worst case"
    initial = _seconds(policy.initial_interval) or 1.0
    ceiling = _seconds(policy.maximum_interval) or 100 * initial
    coefficient = policy.backoff_coefficient or 2.0
    backoff = sum(min(initial * coefficient ** n, ceiling) for n in range(attempts - 1))
    pickup = (
        _seconds(scheduled.schedule_to_start_timeout)
        if scheduled.task_queue.name == AGENT_JOB_QUEUE else 0.0
    )
    return attempts * (pickup + _seconds(scheduled.start_to_close_timeout)) + backoff


def _scheduled(history: WorkflowHistory) -> list[Any]:
    return [
        event.activity_task_scheduled_event_attributes
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
    ]


async def test_the_lease_outlives_everything_the_run_spends_before_it_records() -> None:
    """A run that records after its lease ran out has its answers refused as lost.

    Read off the run's own history: every step scheduled after the lease and up to the record
    can take its worst case, and the lease the run asked for must cover their sum — on a run
    that took every pass a run can (KC-2.6, KC-2.18), the longest a run can be.
    """
    world = _longest_run_world()

    _, history = await _run(world)

    steps = [s.activity_type.name for s in _scheduled(history)]
    assert "lease_knowledge_reviews" in steps and "record_knowledge_review" in steps
    between = _scheduled(history)[
        steps.index("lease_knowledge_reviews") + 1:steps.index("record_knowledge_review")
    ]
    assert [s.activity_type.name for s in between].count("run_knowledge_review") == 2
    worst = sum(_worst_case_s(s) for s in between)
    [[_, _, _, lease_seconds, _]] = world.leases
    assert lease_seconds >= worst, (
        f"the run asked for a {lease_seconds}s lease and can spend {worst:.0f}s before recording "
        f"({', '.join(s.activity_type.name for s in between)})"
    )


async def test_the_reviewer_s_token_outlives_its_job() -> None:
    """Every pass mints its own token, and each outlives the job it was minted for."""
    world = _longest_run_world()

    _, history = await _run(world)

    jobs = [s for s in _scheduled(history) if s.activity_type.name == "run_knowledge_review"]
    assert len(jobs) == len(world.mints) == 2
    for job, (_, _, _, ttl) in zip(jobs, world.mints, strict=True):
        assert _seconds(job.schedule_to_start_timeout) > 0, "a host job needs a pickup bound"
        assert ttl >= _worst_case_s(job), (
            f"the reviewer's job can hold its token {_worst_case_s(job):.0f}s; minted for {ttl}s"
        )


def test_the_queue_and_the_job_speak_one_vocabulary() -> None:
    """The run's four words are the job contract's, the fifth the orchestrator's; the queue in
    graph-service reads all five, and a word one side renamed is an outcome the queue refuses."""
    assert {*KNOWLEDGE_REVIEW_OUTCOMES, OUTCOME_UNREACHED} == set(claim_review_queue.OUTCOMES)


# --- a verdict that marks an entry stands on the project's second opinion (KC-2.6, KC-2.19) ----

SONNET, OPUS, HAIKU = ["claude-sonnet-5"], ["claude-opus-5-5"], ["claude-haiku-4-5"]
#: What a code task's verdict marks (KC-2.19): a description outdated, a decision the code departs
#: from. ``marks_of`` names them so.
OUTDATED, DIVERGES = "outdated", "code_diverges"


def _answer(item: KnowledgeReviewItem, mark: str = "", *, what: str = "w") -> str:
    """The verdict as the worker stores it (`knowledge_review.verdict_json`): a code task that holds,
    or carries ``mark``; a pair task whose relation is ``mark`` («alongside» when none)."""
    if item.task == "pair":
        answer: dict[str, Any] = {
            "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
            "divergence": "", "relation": mark or "alongside", "what": what if mark else "",
            "grounds": [{"source": "other_entry", "ref": "", "quote": "q"}], "checked_symbols": [],
        }
    else:
        answer = {
            "task": "1", "outcome": "reviewed", "reason": "",
            "kind": "decision" if mark == DIVERGES else "code_description",
            "still_holds": "no" if mark else "yes",
            "divergence": "direct_contradiction" if mark else "", "relation": "",
            "what": what if mark else "", "grounds": [{"source": "diff", "ref": "", "quote": "q"}],
            "checked_symbols": [],
        }
    return verdict_json(answer, item)


def _reviewed(item: KnowledgeReviewItem, mark: str = "", *, what: str = "w") -> KnowledgeReviewVerdict:
    return KnowledgeReviewVerdict(
        request_fqn=item.request_fqn, entry_fqn=item.entry_fqn, outcome=KNOWLEDGE_REVIEW_ANSWERED,
        answer_json=_answer(item, mark, what=what),
    )


def _models(world: _World) -> list[str]:
    return [job.model for job in world.jobs]


@pytest.mark.requirement("R-KR-48")
async def test_a_verdict_that_marks_nothing_stands_on_one_pass_at_its_commit() -> None:
    world = _World(items=[X], by_model={"m-asked": (SONNET, {X.request_fqn: _reviewed(X)})})

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert _models(world) == ["m-asked"]
    assert (x.kind, x.passes, x.confirmed_by, x.comparison) == ("answered", 1, [], None)
    assert (x.checked_sha, x.checked_committed_at) == ("c-overlay", "2026-09-29T17:00:36Z")


@pytest.mark.requirement("R-KR-48", "R-KR-19", "R-KR-51")
async def test_a_mark_another_family_confirms_stands_with_who_confirmed_it() -> None:
    world = _World(items=[X, Y], second_opinion="opus", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED), Y.request_fqn: _reviewed(Y)}),
        "opus": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED, what="opus's words")}),
    })

    await _run(world)

    outcomes = _by_request(world)
    x, y = outcomes[X.request_fqn], outcomes[Y.request_fqn]
    assert _models(world) == ["m-asked", "opus"]
    # The first verdict stands, the second confirmed it; the comparison is kept.
    assert (x.kind, json.loads(x.answer_json)["what"], x.answered_by, x.passes) == (
        "answered", "w", SONNET, 2,
    ), "the first verdict stands, in its own words"
    assert x.confirmed_by == OPUS
    assert x.comparison is not None
    assert (x.comparison.agreed, x.comparison.first_by, x.comparison.second_by) == (
        True, SONNET, OPUS,
    )
    assert x.comparison.first_actions == x.comparison.second_actions == [OUTDATED]
    assert x.held_because == [], "a mark its second opinion confirmed applies on its own"
    assert (y.kind, y.passes, y.comparison) == ("answered", 1, None)


@pytest.mark.requirement("R-KR-19")
async def test_the_second_pass_sees_only_the_tasks_and_nothing_of_the_first_verdict() -> None:
    world = _World(items=[X, Y], second_opinion="opus", by_model={
        "m-asked": (SONNET, {
            X.request_fqn: _reviewed(X, OUTDATED, what="the first pass's own words"),
            Y.request_fqn: _reviewed(Y),
        }),
        "opus": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    first, second = world.jobs
    assert [i.request_fqn for i in second.items] == [X.request_fqn]
    # The same entry, body, commit and tree — the item exactly as the first pass got it.
    assert second.items[0] == first.items[0]
    assert (second.commit, second.checkout_segments, second.material_segments, second.branch) == (
        first.commit, first.checkout_segments, first.material_segments, first.branch,
    )
    assert "the first pass's own words" not in repr(second), "the first verdict reached the second pass"
    # Each pass reads under its own token.
    assert len(world.mints) == 2


@pytest.mark.requirement("R-KR-51")
async def test_a_project_that_names_no_second_opinion_asks_none_and_its_mark_applies() -> None:
    """The product's default (KC-2.18, KC-2.19): no second model is asked, and the mark applies on
    its own — the project chose to trust the one model."""
    world = _World(items=[X], by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "opus": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert _models(world) == ["m-asked"], "no model the project did not name is asked"
    assert (x.kind, x.answered_by, x.passes, x.confirmed_by, x.comparison) == (
        "answered", SONNET, 1, [], None,
    )
    assert x.held_because == []


@pytest.mark.requirement("R-KR-51", "R-KR-19")
async def test_a_second_opinion_that_disagrees_calls_no_third_and_the_first_waits_unconfirmed() -> None:
    world = _World(items=[X], second_opinion="opus", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "opus": (OPUS, {X.request_fqn: _reviewed(X, DIVERGES)}),
        "haiku": (HAIKU, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert _models(world) == ["m-asked", "opus"], "a disagreement is a person's to settle, not a third model's"
    assert (x.kind, x.answered_by, x.passes, x.confirmed_by) == ("answered", SONNET, 2, [])
    assert x.comparison is not None and x.comparison.agreed is False
    [held] = x.held_because
    assert held.startswith("the second opinion disagreed") and OUTDATED in held and DIVERGES in held


@pytest.mark.requirement("R-KR-51")
async def test_a_second_opinion_of_the_family_that_answered_is_not_asked_and_the_verdict_waits() -> None:
    world = _World(items=[X], second_opinion="sonnet", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert _models(world) == ["m-asked"]
    assert (x.kind, x.passes, x.confirmed_by) == ("answered", 1, [])
    [held] = x.held_because
    assert "could not be asked" in held, "the mark waits for a person, and says why"


@pytest.mark.requirement("R-KR-36")
async def test_a_second_pass_nobody_took_leaves_its_request_waiting_and_the_rest_answered() -> None:
    world = _World(items=[X, Y], second_opinion="opus", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED), Y.request_fqn: _reviewed(Y)}),
        "opus": ([], ApplicationError(
            "no worker took the job", type=UNREACHED_ERROR_TYPE, non_retryable=True,
        )),
    })

    await _run(world)

    outcomes = _by_request(world)
    assert (outcomes[X.request_fqn].kind, outcomes[Y.request_fqn].kind) == (
        OUTCOME_UNREACHED, "answered",
    )
    assert "no agent-job-worker took run_knowledge_review" in outcomes[X.request_fqn].cause


@pytest.mark.requirement("R-KR-19")
async def test_a_second_pass_that_refused_sends_the_request_back_with_why() -> None:
    world = _World(items=[X], second_opinion="opus", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "opus": (OPUS, {X.request_fqn: _verdict(
            X, KNOWLEDGE_REVIEW_REFUSED, "the reviewer refused instead of answering",
        )}),
    })

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert x.kind == "failed"
    assert "the reviewer refused instead of answering" in x.cause and "claude-opus-5-5" in x.cause
    assert x.comparison is None, "a pass that gave no answer was compared with nothing"


@pytest.mark.requirement("R-KR-19")
async def test_a_second_pass_by_the_first_s_family_confirms_nothing() -> None:
    """The alias resolved to the model that answered first: its agreement proves nothing."""
    world = _World(items=[X], second_opinion="sonnet", by_model={
        "m-asked": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "sonnet": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert _models(world) == ["m-asked", "sonnet"], "the first answer's family is not asked again"
    assert x.kind == "failed" and "same model" in x.cause
    assert "Settings > Knowledge review > Second opinion" in x.cause, "the cause names where to fix it"


@pytest.mark.parametrize("committed_at", [
    # The commit predates the entry: the entry may describe work not committed yet — it is marked
    # as the code diverging, not as outdated, but it is marked.
    "2026-09-19T08:00:00Z",
    "2026-09-29T17:00:36Z",
    # Unknown (an overlay commit other than the tip).
    "",
])
@pytest.mark.requirement("R-KR-48")
async def test_a_description_the_code_contradicts_asks_its_second_opinion_whatever_the_order(
    committed_at: str,
) -> None:
    """Before KC-2.19 only code newer than the entry «hid» it; a mark hides nothing, and the
    order only decides which mark the applier writes — so every mark asks its second opinion."""
    passes = 2
    world = _World(items=[X], committed_at=committed_at, second_opinion="opus", by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "opus": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    x = _by_request(world)[X.request_fqn]
    assert (x.kind, x.passes, len(world.jobs)) == ("answered", passes, passes)


async def test_every_pass_s_failed_searches_reach_the_one_journal_entry_of_the_run() -> None:
    world = _World(items=[X], second_opinion="opus", tool_failures=[KnowledgeReviewToolFailure(
        tool="search_code", query="q", why="empty where the code has it",
    )], by_model={
        "m-asked": (SONNET, {X.request_fqn: _reviewed(X, OUTDATED)}),
        "opus": (OPUS, {X.request_fqn: _reviewed(X, OUTDATED)}),
    })

    await _run(world)

    [report] = world.reported
    assert [f.tool for f in report.failures] == ["search_code", "search_code"]


# --- the dispatch -------------------------------------------------------------------------------


OTHER = "99999999-2222-3333-4444-555555555555"


async def _dispatch(
    world: _World, started: Iterable[str] = (),
) -> tuple[Any, WorkflowHistory]:  # noqa: ANN401
    """One firing, then the runs it should have started, to the end — it does not wait for them."""
    fakes = _fakes(world)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        tasks = await _serve([
            Worker(env.client, task_queue=QUEUE,
                   workflows=[KnowledgeReviewDispatchWorkflow, KnowledgeReviewRunWorkflow],
                   activities=fakes),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=fakes),
        ])
        try:
            handle = await env.client.start_workflow(
                KnowledgeReviewDispatchWorkflow.run, KnowledgeReviewDispatchInput(),
                id="knowledge-review-dispatch-test", task_queue=QUEUE,
            )
            result = await asyncio.wait_for(handle.result(), timeout=60)
            history = await handle.fetch_history()
            for run_id in started:
                await asyncio.wait_for(env.client.get_workflow_handle(run_id).result(), timeout=60)
        finally:
            await _stop(tasks)
    return result, history


async def test_the_dispatch_starts_a_run_for_each_project_with_due_requests() -> None:
    world = _World(due=[PID, OTHER])

    result, _ = await _dispatch(world, started=[
        knowledge_review_run_id(PID, 0), knowledge_review_run_id(OTHER, 0),
    ])

    assert sorted(lease[0] for lease in world.leases) == sorted([PID, OTHER])
    assert all(lease[2] == 3 for lease in world.leases), "the run takes what the setting allows"
    assert (result.started, result.running, result.errors) == (2, 0, [])
    [job] = world.jobs
    assert job.model == world.reviewer


async def test_a_quiet_installation_starts_no_run() -> None:
    world = _World(due=[])

    result, _ = await _dispatch(world)

    assert (result.started, world.leases) == (0, [])


@pytest.mark.requirement("R-KR-34")
async def test_the_runs_in_flight_count_against_the_cap() -> None:
    world = _World(due=[PID, OTHER], running=[knowledge_review_run_id(OTHER, 0)], cap=2)

    result, _ = await _dispatch(world, started=[knowledge_review_run_id(PID, 0)])

    assert (result.started, result.running) == (1, 1)
    assert [lease[0] for lease in world.leases] == [PID]


@pytest.mark.requirement("R-KR-34")
async def test_a_firing_that_cannot_see_the_runs_in_flight_starts_none() -> None:
    world = _World(due=[PID], running_unknown="the review runs in flight could not be read: down")

    result, _ = await _dispatch(world)

    assert (result.started, world.leases) == (0, [])
    assert result.errors == ["started no review run: the review runs in flight could not be read: down"]


@pytest.mark.requirement("R-KR-34")
async def test_the_firing_returns_without_waiting_for_its_runs() -> None:
    world = _World(due=[PID])

    _, history = await _dispatch(world, started=[knowledge_review_run_id(PID, 0)])

    kinds = [event.event_type for event in history.events]
    [initiated] = [
        event.start_child_workflow_execution_initiated_event_attributes for event in history.events
        if event.event_type == EventType.EVENT_TYPE_START_CHILD_WORKFLOW_EXECUTION_INITIATED
    ]
    assert initiated.parent_close_policy == ParentClosePolicy.PARENT_CLOSE_POLICY_ABANDON
    assert EventType.EVENT_TYPE_CHILD_WORKFLOW_EXECUTION_COMPLETED not in kinds



# --- the known-answer set (R-KR-20) ----------------------------------------------------------------

CALIBRATION = f"{PID}::knowledge-review-calibration/20261001T120000000000Z"


@pytest.mark.requirement("R-KR-20")
async def test_a_calibration_run_answers_probes_and_its_reviewer_reads_blind() -> None:
    world = _World(items=[_item("a"), _item("b")])

    await _run(world, probes=True)

    assert world.leased_probes == [True], "the run leases probes"
    assert world.minted_blind and all(world.minted_blind), "every pass reads blind"
    assert world.records_probes == [True], "the run records to the probes"


@pytest.mark.requirement("R-KR-20")
async def test_a_calibration_with_no_place_uses_its_run_for_ordinary_work() -> None:
    world = _World(items=[X], daily_budget=5, budget_left=4, no_eligible_probes=True)

    result, history = await _run(world, probes=True)

    assert result.taken == 1
    assert result.closed_gone == 2
    assert (world.leased_probes, world.minted_blind, world.records_probes) == ([True, False], [False], [False])
    await Replayer(workflows=[KnowledgeReviewRunWorkflow]).replay_workflow(history)


@pytest.mark.requirement("R-KR-20")
async def test_a_live_run_calls_the_queue_as_it_always_did() -> None:
    """A live run's history is the one replay knows: no new argument in any of its calls."""
    world = _World(items=[_item("a")])

    _, history = await _run(world)

    names = {scheduled.activity_type.name for scheduled in _scheduled(history)}
    assert {"lease_knowledge_reviews", "mint_knowledge_review_token", "record_knowledge_review"} <= names
    assert not names & {
        "lease_knowledge_review_probes", "mint_blind_knowledge_review_token", "record_knowledge_review_probes",
    }
    assert (world.leased_probes, world.minted_blind, world.records_probes) == ([False], [False], [False])


@pytest.mark.requirement("R-KR-20")
async def test_an_answer_names_who_gave_the_first_pass_and_with_which_prompt() -> None:
    a = _item("a")
    world = _World(items=[a], verdicts=[_reviewed(a, OUTDATED)], second_opinion="opus")
    world.by_model = {"opus": (["claude-opus-5-5"], {a.request_fqn: _reviewed(a, OUTDATED)})}

    await _run(world)

    record = _by_request(world)[a.request_fqn]
    assert record.first_answered_by == ["m-real"], "the first pass, not the one that confirmed it"
    assert record.prompt_identity == "kr-test-prompt"


@pytest.mark.requirement("R-KR-20")
async def test_a_due_calibration_takes_the_first_free_slot_before_the_live_projects() -> None:
    world = _World(due=[PID, OTHER], calibrations=[(PID, CALIBRATION, 7)], cap=2)

    result, _ = await _dispatch(world, started=[
        knowledge_review_calibration_run_id(PID), knowledge_review_run_id(PID, 0),
    ])

    assert (result.calibrations_started, result.started) == (1, 1)
    assert sorted(world.leased_probes) == [False, True]


@pytest.mark.requirement("R-KR-20")
async def test_one_calibration_runs_at_a_time() -> None:
    world = _World(
        due=[PID], calibrations=[(PID, CALIBRATION, 7)], cap=3,
        running=[knowledge_review_calibration_run_id(OTHER)],
    )

    result, _ = await _dispatch(world, started=[knowledge_review_run_id(PID, 0)])

    assert result.calibrations_started == 0
    assert not any(world.leased_probes)


@pytest.mark.requirement("R-KR-20")
async def test_a_calibration_waits_while_every_slot_is_taken() -> None:
    world = _World(
        due=[PID], calibrations=[(PID, CALIBRATION, 7)], cap=1, running=[knowledge_review_run_id(OTHER, 0)],
    )

    result, _ = await _dispatch(world)

    assert (result.calibrations_started, result.started, world.leases) == (0, 0, [])


# --- the reviewer is the project's setting, read by every run (R-KR-38) -------------------------


@pytest.mark.requirement("R-KR-38")
async def test_the_run_reviews_with_the_model_the_project_s_setting_names() -> None:
    world = _World(items=[X], reviewer="m-project", by_model={
        "m-project": (["m-project"], {X.request_fqn: _reviewed(X)}),
    })

    await _run(world)

    assert world.reviewers_asked == [PID]
    assert [job.model for job in world.jobs] == ["m-project"]
    assert _by_request(world)[X.request_fqn].model == "m-project"


@pytest.mark.requirement("R-KR-38")
async def test_no_dispatcher_names_the_reviewer() -> None:
    world = _World(due=[PID])

    _, history = await _dispatch(world, started=[knowledge_review_run_id(PID, 0)])

    inputs = [
        json.loads(event.start_child_workflow_execution_initiated_event_attributes.input.payloads[0].data)
        for event in history.events
        if event.event_type == EventType.EVENT_TYPE_START_CHILD_WORKFLOW_EXECUTION_INITIATED
    ]
    assert inputs and all(not child.get("model") for child in inputs), inputs
    assert world.reviewers_asked == [PID], "the run asks the setting itself"


@pytest.mark.requirement("R-KR-38")
async def test_a_setting_nobody_offers_holds_every_request_with_its_reason() -> None:
    why = (
        "the knowledge review model 'claude-opus-4' is not offered on this installation; choose one "
        "of claude-sonnet-5. Every knowledge review of this project waits until another is chosen in "
        "Settings > Review"
    )
    world = _World(items=[X, Y], reviewer_unusable=why)

    await _run(world)

    assert world.jobs == [] and world.checkouts == [], "no tree and no reviewer for a run that cannot start"
    assert {o.kind for o in _by_request(world).values()} == {OUTCOME_UNREACHED}
    assert {o.cause for o in _by_request(world).values()} == {why}


@pytest.mark.requirement("R-KR-38")
async def test_an_unreachable_review_service_holds_the_requests_without_spending_attempts() -> None:
    world = _World(items=[X], reviewer_error=ApplicationError("review-service is restarting", non_retryable=True))

    await _run(world)

    [outcome] = world.recorded[0]
    assert outcome.kind == OUTCOME_UNREACHED
    assert outcome.cause.startswith("Council could not read this project's knowledge reviewer")
    assert "review-service is restarting" in outcome.cause
    assert world.jobs == []


# --- the project controls its review (KC-2.18, R-KR-52, R-KR-53) --------------------------------


def _scheduled_names(history: WorkflowHistory) -> list[str]:
    return [scheduled.activity_type.name for scheduled in _scheduled(history)]


@pytest.mark.requirement("R-KR-52")
async def test_a_project_switched_off_takes_nothing() -> None:
    world = _World(items=[X], enabled=False)

    result, history = await _run(world)

    assert (world.leases, world.jobs, world.recorded) == ([], [], [])
    assert result.switched_off is True
    assert _scheduled_names(history) == ["knowledge_reviewer_of"], "nothing but the question was asked"


@pytest.mark.requirement("R-KR-53")
async def test_the_run_reads_the_project_before_it_takes_and_takes_within_its_daily_budget() -> None:
    world = _World(items=[X], daily_budget=40, budget_left=12)

    result, history = await _run(world)

    names = _scheduled_names(history)
    assert names.index("knowledge_reviewer_of") < names.index("lease_knowledge_reviews")
    assert names.count("knowledge_reviewer_of") == 1, "one read serves the whole run"
    [lease] = world.leases
    assert lease[4] == 40, "the lease is handed the project's budget"
    assert result.budget_left == 12


@pytest.mark.requirement("R-KR-53")
async def test_a_project_without_a_limit_hands_the_lease_none() -> None:
    world = _World(items=[X])

    await _run(world)

    [lease] = world.leases
    assert lease[4] is None


@pytest.mark.requirement("R-KR-53", "R-KR-20")
async def test_a_calibration_run_takes_its_probes_within_the_same_budget() -> None:
    world = _World(items=[_item("a")], daily_budget=5)

    await _run(world, probes=True)

    assert world.leased_probes == [True]
    assert world.leases[0][4] == 5


@pytest.mark.requirement("R-KR-52")
async def test_the_dispatch_says_which_projects_it_held_back() -> None:
    held = [f"{OTHER}: its knowledge review is switched off"]
    world = _World(due=[PID], held_back=held)

    result, _ = await _dispatch(world, started=[knowledge_review_run_id(PID, 0)])

    assert (result.started, result.held_back, result.errors) == (1, held, [])


# --- the task's evidence (KC-2.19, R-KR-50) ---------------------------------------------------------


@pytest.mark.requirement("R-KR-08", "R-KR-50")
async def test_a_code_task_is_handed_the_diff_from_the_commit_it_was_checked_on() -> None:
    checked, never = _item("checked", from_commit="c-old"), _item("never")
    world = _World(items=[checked, never])

    await _run(world)

    [asks] = world.evidence
    assert [(a.request_fqn, a.from_commit) for a in asks] == [
        (checked.request_fqn, "c-old"), (never.request_fqn, ""),
    ]
    [job] = world.jobs
    by_request = {i.request_fqn: i for i in job.items}
    assert (by_request[checked.request_fqn].evidence_ref, by_request[checked.request_fqn].evidence_note) == (
        "0.diff", "",
    )
    assert (by_request[never.request_fqn].evidence_ref, by_request[never.request_fqn].evidence_note) == (
        "", evidence_note(EVIDENCE_FIRST_CHECK),
    ), "a task without a diff carries the reason to the reviewer"
    outcomes = _by_request(world)
    assert (outcomes[checked.request_fqn].evidence_kind, outcomes[never.request_fqn].evidence_kind) == (
        EVIDENCE_SHOWN, EVIDENCE_FIRST_CHECK,
    ), "the reason the diff is missing does not reach the request (KR-15)"


@pytest.mark.requirement("R-KR-07")
async def test_an_old_base_task_orders_no_diff_and_says_why() -> None:
    """KC-3.1: nothing changed under an entry nobody checked, and the history since it was written is
    not what it is asked about — its task carries no diff, and says so; a change beside it still gets
    its own."""
    old = _item("old", from_commit="c-base")
    old.reasons = [REASON_OLD_BASE]
    moved = _item("moved", from_commit="c-old")
    world = _World(items=[old, moved])

    await _run(world)

    [asks] = world.evidence
    assert [a.request_fqn for a in asks] == [moved.request_fqn], "the old base asked for a diff"
    [job] = world.jobs
    by_request = {i.request_fqn: i for i in job.items}
    assert (by_request[old.request_fqn].evidence_ref, by_request[old.request_fqn].evidence_note) == (
        "", evidence_note(EVIDENCE_FIRST_CHECK),
    )
    assert by_request[moved.request_fqn].evidence_ref == "0.diff"
    assert _by_request(world)[old.request_fqn].evidence_kind == EVIDENCE_FIRST_CHECK


@pytest.mark.requirement("R-KR-07")
async def test_a_run_of_the_old_base_alone_stages_no_diff_at_all() -> None:
    old = _item("old", from_commit="c-base")
    old.reasons = [REASON_OLD_BASE]
    world = _World(items=[old])

    await _run(world)

    assert world.evidence == []
    [job] = world.jobs
    assert job.items[0].evidence_note == evidence_note(EVIDENCE_FIRST_CHECK)
    assert _by_request(world)[job.items[0].request_fqn].evidence_kind == EVIDENCE_FIRST_CHECK


@pytest.mark.requirement("R-KR-50", "R-KR-56")
async def test_the_diff_and_the_reviewer_name_a_file_as_the_checkout_holds_it() -> None:
    """The graph stores `x/m.py` (the repository `x` is a directory of the project root); the clone
    the diff is read from and the reviewer's checkout hold the repository, where it is `m.py`."""
    item = _item("checked", from_commit="c-old")
    item.symbols = [KnowledgeReviewSymbol(
        identity="python_function/x.m.f", name="f", kind="Function", file_path="x/m.py",
        start_line=3, end_line=4, fingerprint_now="fp-2", fingerprint_checked="fp-1",
    )]
    world = _World(items=[item])

    await _run(world)

    [asks] = world.evidence
    assert [f.path for f in asks[0].files] == ["m.py"]
    [job] = world.jobs
    assert [s.file_path for s in job.items[0].symbols] == ["m.py"]


def test_the_identity_this_test_stands_in_with_has_every_key_the_activity_answers() -> None:
    """The fake identity is checked against its producer: a key the activity answers and the fake
    lacks is a road these tests never drive."""
    assert set(_World().identity) == set(review_identity._answer())  # noqa: SLF001 — the producer


async def test_a_diff_that_could_not_be_staged_leaves_the_reason_and_the_run_reviews_on() -> None:
    world = _World(items=[_item("x", from_commit="c-old")], evidence_error=ApplicationError(
        "the review clone is gone", non_retryable=True,
    ))

    await _run(world)

    [job] = world.jobs
    assert "Council could not stage the diff" in job.items[0].evidence_note
    recorded = _by_request(world)[job.items[0].request_fqn]
    assert recorded.kind == "answered"
    assert recorded.evidence_kind == EVIDENCE_STAGING_FAILED, "a failed staging is its own reason"


async def test_a_commit_that_could_not_be_fetched_is_named_on_the_task_and_the_request() -> None:
    """A base the clone does not hold: the task says so and the reason reaches the request, rather
    than reading as a first check — the entry HAS a verdict, its commit was just not fetched."""
    item = _item("x", from_commit="c-old")
    world = _World(items=[item], unresolved={"c-old"})

    await _run(world)

    [job] = world.jobs
    assert "could not be fetched" in job.items[0].evidence_note
    assert _by_request(world)[item.request_fqn].evidence_kind == EVIDENCE_GIT_UNREADABLE


@pytest.mark.requirement("R-KR-43", "R-KR-50")
async def test_a_pair_task_stages_both_bodies_and_records_what_it_read_of_each() -> None:
    pair = _pair_item("new", "old")
    world = _World(items=[pair], by_model={"m-asked": (SONNET, {pair.request_fqn: _reviewed(pair, "replaces")})})

    await _run(world)

    assert world.staged == [[pair.entry_fqn, pair.other_entry_fqn]]
    assert world.evidence == [], "a pair task reads no code: no diff is staged for it"
    [job] = world.jobs
    assert (job.items[0].body_ref, job.items[0].other_body_ref) == ("0.md", "1.md")
    recorded = _by_request(world)[pair.request_fqn]
    assert (recorded.kind, recorded.reviewed_hash, recorded.other_reviewed_hash) == (
        "answered", "read-new", "read-old",
    )
    assert json.loads(recorded.answer_json)["other_entry_fqn"] == pair.other_entry_fqn


@pytest.mark.requirement("R-KR-08")
async def test_a_probe_asked_with_a_diff_reads_as_a_live_change_and_says_it_was_shown_one() -> None:
    """KC-2.30: a twin names the commit its entry was written over, not one to diff from. The run
    fetches that commit, stages the diff of the change before it, names the diff's start as where the
    entry was last checked — the form of every live change — and records that the answer was given
    with a diff, which is what lets the score tell it from an answer given without one."""
    twin = dataclasses.replace(_item("twin", from_commit="c-position"), diff_before="c-written")
    plain = _item("plain")
    world = _World(items=[twin, plain], verdicts=[
        _verdict(twin, KNOWLEDGE_REVIEW_ANSWERED), _verdict(plain, KNOWLEDGE_REVIEW_ANSWERED),
    ])

    await _run(world)

    [asks] = world.evidence
    assert [(a.request_fqn, a.diff_before, a.from_commit) for a in asks] == [
        (twin.request_fqn, "c-written", ""), (plain.request_fqn, "", ""),
    ]
    [job] = world.jobs
    asked = {i.request_fqn: i for i in job.items}
    assert (asked[twin.request_fqn].from_commit, asked[twin.request_fqn].evidence_ref) == (
        "base-of-c-written", "0.diff",
    ), "the task does not name where its diff starts"
    outcomes = _by_request(world)
    assert (outcomes[twin.request_fqn].diff_shown, outcomes[plain.request_fqn].diff_shown) == (True, False)
