"""Seed one project's knowledge base from the history of ALL its repositories (AM-11.3).

A project connected today should not have an empty knowledge base tomorrow. The forward
trigger (AM-11.2) only captures merges from now on, which for a repository with years of
history leaves nearly everything behind.

Why a workflow of its own
-------------------------

The obvious place looked like ``AnalyzeProjectWorkflow`` — it already runs on onboarding. It
was rejected for two reasons:

1. **Replay.** Adding a command to a live workflow breaks replay of every in-flight history,
   which is what ADR-047 and the four analyze fixtures exist to catch. AM-11.2 already paid
   that cost once, deliberately, with a patch marker. Paying it again for a one-off would be
   a poor trade when a separate workflow has ZERO replay exposure.
2. **Cardinality.** The seed is once per repository; analysis runs on every change.

A project, not a repository (audit AF-3)
----------------------------------------

The first version took ONE repository, which made "re-run it after connecting a second
repository" the operator's problem rather than the product's — while a project has been a
container of 0..N repositories since ADR-046. This walks every repository the project has —
every one, not only the forge-backed: a row with no forge identity has its history read as
commits. Each is isolated: one repository whose history cannot be read costs that repository,
and the journal says which one and why.

The cap is per repository for the same reason. A project-wide cap would let a busy first
repository consume the whole allowance and leave the second looking like it had no history.

Safe to run more than once
--------------------------

The work-reference slot (AM-11.3) means a second run captures nothing new: one unit of work
gets at most one draft, and the slot stays taken even after the draft is promoted. So this is
idempotent by construction rather than by a guard it has to remember — which is what lets the
explicit re-run button exist without a confirmation dialog.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.seed_knowledge_from_history import (
        HISTORY_READ,
        HISTORY_TRUNCATED,
        SeedInput,
        can_list_merge_requests,
        seed_knowledge_from_history_activity,
    )
    from orchestrator_service.activities.seed_runs import (
        SeedRunReport,
        list_repositories_to_seed,
        record_seed_run,
    )
    from orchestrator_service.failure_messages import human_reason

#: Per repository. The sweep makes up to `MAX_SEED_MRS` forge round-trips plus a notes fetch
#: and a graph write each. Generous, and still bounded: an onboarding step that never returns
#: is worse than one that covers less.
_SEED_TIMEOUT = timedelta(minutes=30)

#: One retry only. The sweep is idempotent (the work-reference slot), so a retry is safe — but
#: a forge that is down stays down, and hammering it through an onboarding is not helpful.
_SEED_RETRY = RetryPolicy(maximum_attempts=2)

#: State-service owns the durable truth for this workflow, so a transient failure there is
#: worth retrying rather than dropping.
_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)


def seed_run_status(report: Mapping[str, Any]) -> str:
    """``succeeded`` or ``failed`` for one repository's seed report.

    WHAT THIS CANNOT SEE: whether the run was USEFUL. A repository whose whole history
    was read and yielded nothing succeeds, exactly as one that captured a hundred drafts
    does — the journal's `captured` column is where usefulness lives.

    The activity never raises: a forge outage and a repository with no merged MRs both
    come back as a report of zeros carrying a `reason`. The first must be retried, the
    second must not, and `reason` cannot separate them — it is set in both cases. That is
    not hypothetical: classifying on `reason` marked 21 repositories `failed` on every
    pass for eleven days over empty histories (209 of 231 journalled failures, measured
    2026-08-27), so the sweep re-walked them daily forever and the operator's journal
    buried 22 genuine OAuth failures under them.

    So the question is the producer's own: did this run REACH the forge and enumerate its
    history? `HISTORY_READ` answers it, and a report that does not carry the key reads as
    "no" — the cost of a wrong `failed` is one extra sweep, the cost of a wrong
    `succeeded` is the repository leaving the eligibility JOIN permanently.
    """
    return "succeeded" if report.get(HISTORY_READ) else "failed"


#: What one repository's report says about the cap, when it can say anything at all. `None` is
#: the third state and is not a synonym for "complete": the run never enumerated the history, so
#: nobody looked. See `HISTORY_TRUNCATED` for why the answer is a flag rather than a count.
COVERAGE_UNKNOWN: bool | None = None


def seed_history_coverage(report: Mapping[str, Any]) -> bool | None:
    """Did the cap cut this repository's history short? ``None`` when nobody could tell.

    One definition, held here rather than at each reader, for the reason `seed_run_status`
    exists: two predicates answering one question drift apart, and the drift is invisible
    because each looks right on its own.

    WHAT THIS CANNOT SEE: how much was left out. The activity asks the forge for `cap + 1`
    merge requests so it can report the FACT of truncation cheaply, and one row past the cap is
    the whole of the evidence. The field that preceded this one carried the answer as an
    integer named `skipped_over_cap`, which is why the journal reported `1` for a repository
    with 5 705 merges outside the window (audit AF-71).

    A report with no `HISTORY_TRUNCATED` key returns `None`, deliberately and without a
    fallback: the paths that omit it are the ones that never reached the forge, and answering
    `False` there would put "this run covered everything" in a permanent journal row on the
    strength of a listing that never arrived.
    """
    truncated = report.get(HISTORY_TRUNCATED)
    return bool(truncated) if isinstance(truncated, bool) else COVERAGE_UNKNOWN


@dataclass
class SeedProjectKnowledgeInput:
    """Which project to seed, and on whose behalf."""

    project_id: str
    #: Fallback identity only. Repositories are walked under the project OWNER's forge token
    #: (ADR-024 §3); this is who asked, which the journal records.
    user_id: str = ""
    #: ``sweep`` for the automatic pass, otherwise the id of the user who pressed the button.
    triggered_by: str = "sweep"
    #: True for the explicit re-run: it walks repositories that already have a successful run.
    #: Seeding is idempotent, so a human asking again must not be answered "already done".
    include_seeded: bool = False


@dataclass
class SeedProjectKnowledgeResult:
    """Aggregate across the project's repositories, plus the per-repository detail."""

    project_id: str = ""
    repositories: int = 0
    captured: int = 0
    already_captured: int = 0
    failed_units: int = 0
    #: Repositories whose history the cap cut short. A count of REPOSITORIES, not of dropped
    #: merge requests — the latter is not measurable from a listing that asks for `cap + 1`
    #: (see `seed_history_coverage`). Summing per-repository flags into a merge-request total
    #: is exactly the lie the field this replaced told.
    repositories_truncated: int = 0
    #: Repositories where coverage could not be judged at all, because the run never
    #: enumerated the history. Separate from zero: "nothing was left out" and "nobody looked"
    #: are different news to whoever decides whether to re-run.
    repositories_coverage_unknown: int = 0
    #: Repositories that could not be walked at all, each with its reason. Named rather than
    #: folded into a count: "two repositories failed" is not an answer anyone can act on.
    errors: list[str] = field(default_factory=list)
    #: Repositories skipped because their project has no forge identity. A separate list
    #: because the fix is different — connect an owner, not retry.
    without_identity: list[str] = field(default_factory=list)


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class SeedProjectKnowledgeWorkflow:
    """Walk every repository of one project, once per repository.

    Fails fast on nondeterminism rather than retrying forever: this run is disposable and
    re-startable (by the sweep on its next fire, or by the button), so the zombie-retry mode
    that cost this project four days in 2026-07 buys nothing here.
    """

    @workflow.run
    async def run(self, inp: SeedProjectKnowledgeInput) -> SeedProjectKnowledgeResult:
        targets = await workflow.execute_activity(
            list_repositories_to_seed,
            args=[inp.project_id, inp.include_seeded],
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_STATE_RETRY,
        )
        result = SeedProjectKnowledgeResult(project_id=inp.project_id)
        if not targets.resolved:
            result.errors.append(f"could not read the repository list: {targets.error}")
            return result

        for target in targets.targets:
            label = target.repository_name or target.repository_id
            seed_input = SeedInput(
                project_id=target.project_id,
                user_id=target.owner_id,
                provider=target.provider,
                provider_repo_id=target.provider_repo_id,
                repository_id=target.repository_id,
                # The seed reads this repository's own clone for the file list a merge commit
                # touched. Without the NAME the activity can only guess among the project's
                # repositories, and guessing across repositories is measured to land on the
                # wrong one.
                repo_name=target.repository_name,
            )
            # A forge identity is needed to LIST MERGE REQUESTS and for nothing else on this
            # path: `user_id` reaches exactly two calls, both of them forge calls, and the
            # ticket resolver keys on the PROJECT. So a repository whose history is read from
            # its own clone is seedable with no owner, and refusing it here would be the
            # product declining work it can do.
            if not target.owner_id and can_list_merge_requests(seed_input):
                # Not a failure to retry: no forge identity means no token to list merge
                # requests with, and the next fire would learn exactly the same thing. Named
                # so an operator can see WHY a project's base stays empty.
                result.without_identity.append(label)
                continue
            result.repositories += 1
            started = workflow.now().isoformat()
            try:
                report = await workflow.execute_activity(
                    seed_knowledge_from_history_activity,
                    args=[seed_input],
                    start_to_close_timeout=_SEED_TIMEOUT,
                    retry_policy=_SEED_RETRY,
                )
            except Exception as exc:  # noqa: BLE001 — one repository must not cost the rest
                workflow.logger.warning(
                    "Knowledge seed failed for repository %s: %s", label, exc,
                )
                result.errors.append(f"{label}: {human_reason(exc)}")
                await self._journal(
                    inp, started,
                    SeedRunReport(
                        project_id=target.project_id,
                        repository_id=target.repository_id,
                        provider=target.provider,
                        provider_repo_id=target.provider_repo_id,
                        status="failed",
                        reason=human_reason(exc),
                    ),
                )
                continue

            result.captured += int(report.get("captured", 0))
            result.already_captured += int(report.get("already_captured", 0))
            result.failed_units += int(report.get("failed", 0))
            coverage = seed_history_coverage(report)
            if coverage is COVERAGE_UNKNOWN:
                result.repositories_coverage_unknown += 1
            elif coverage:
                result.repositories_truncated += 1
            reason = str(report.get("reason", "") or "")
            status = seed_run_status(report)
            if status == "failed":
                result.errors.append(f"{label}: {reason}")
            await self._journal(
                inp, started,
                SeedRunReport(
                    project_id=target.project_id,
                    repository_id=target.repository_id,
                    provider=target.provider,
                    provider_repo_id=target.provider_repo_id,
                    status=status,
                    captured=int(report.get("captured", 0)),
                    already_captured=int(report.get("already_captured", 0)),
                    failed_units=int(report.get("failed", 0)),
                    history_truncated=coverage,
                    reason=reason,
                ),
            )

        workflow.logger.info(
            "Knowledge seed finished for project %s: %s", inp.project_id, result,
        )
        return result

    async def _journal(
        self,
        inp: SeedProjectKnowledgeInput,
        started: str,
        report: SeedRunReport,
    ) -> None:
        """Append the run to the journal. Best-effort: the drafts are already written."""
        report.triggered_by = inp.triggered_by or "sweep"
        report.started_at = started
        report.finished_at = workflow.now().isoformat()
        await workflow.execute_activity(
            record_seed_run,
            args=[report],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_STATE_RETRY,
        )
