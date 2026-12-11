"""Temporal workflow: evaluate outcomes for closed agent sessions.

Scheduled hourly (via Temporal Schedule — configured externally, not
auto-created). For each closed session with ``edited_files``, triggers
incremental reanalysis, computes smell delta, and stores the outcome.

Per-file attribution: when multiple sessions edited the same file, only
the session with the latest ``last_activity_at`` owns the smell delta
for that file. Earlier sessions get those files filtered out.

After evaluating all sessions, starts a ``CheckReworkWorkflow`` for each
evaluated session as a fire-and-forget child workflow (24h durable timer).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.analysis_contract import (
        ANALYSIS_WORKER_QUEUE,
        LayeredAnalysisInput,
    )

    from orchestrator_service.activities.outcomes import (
        compute_smell_delta,
        find_closed_sessions_without_outcome,
        store_session_outcome,
    )
    from orchestrator_service.failure_messages import human_reason



@dataclass
class EvaluateOutcomesInput:
    """Input for the outcome evaluation workflow."""

    max_sessions: int = 50
    start_rework_checks: bool = True
    # Re-run analysis on the edited files before computing the smell delta.
    # DEFAULT OFF: ``run_full_analysis(changed_files=...)`` performs a
    # project-wide stale-node cleanup but skips L8 arch-smell detection in
    # the incremental path, so it DELETES existing ArchSmells without
    # regenerating them (observed: ai_council 775 -> 191 smells in one run).
    # With this off the workflow reads the current graph state produced by
    # the normal analysis pipeline — non-destructive. Re-enable only once
    # incremental smell re-detection is non-destructive (see backlog).
    reanalyze: bool = False


@dataclass
class EvaluateOutcomesOutput:
    """Result of the outcome evaluation workflow."""

    sessions_found: int = 0
    sessions_evaluated: int = 0
    sessions_skipped: int = 0
    errors: list[str] = field(default_factory=list)
    rework_checks_started: int = 0


@workflow.defn
class EvaluateSessionOutcomesWorkflow:
    """Evaluate outcomes for closed sessions that have edited files.

    Orchestration only — all business logic is in activities.

    Steps per session:
    1. Reanalyze edited files (incremental analysis on analysis-worker)
    2. Compute smell delta from graph-service
    3. Store outcome via telemetry-service
    4. Optionally start CheckReworkAfter24hWorkflow (fire-and-forget child)
    """

    @workflow.run
    async def run(self, input: EvaluateOutcomesInput) -> EvaluateOutcomesOutput:
        """Execute the outcome evaluation workflow."""
        output = EvaluateOutcomesOutput()

        # Step 1: find closed sessions without outcome
        workflow.logger.info("Finding closed sessions without outcome (max=%d)", input.max_sessions)
        sessions_raw: list[dict[str, Any]] = await workflow.execute_activity(
            find_closed_sessions_without_outcome,
            args=[input.max_sessions],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=2),
            ),
        )
        output.sessions_found = len(sessions_raw)

        if not sessions_raw:
            workflow.logger.info("No closed sessions need outcome evaluation")
            return output

        # Per-file attribution: build a map of file -> session with latest last_activity_at
        # so only the last writer gets the smell delta for each file.
        file_owner: dict[str, dict[str, Any]] = {}
        for session in sessions_raw:
            edited_files = list(session.get("edited_files") or [])
            last_activity = str(session.get("last_activity_at", ""))
            for f in edited_files:
                current_owner = file_owner.get(f)
                if current_owner is None or str(current_owner.get("last_activity_at", "")) < last_activity:
                    file_owner[f] = session

        # Collect sessions that need rework checks
        rework_candidates: list[tuple[str, list[str], str]] = []

        # Step 2: process each session
        for session in sessions_raw:
            session_id = str(session.get("session_id", ""))
            project_id = str(session.get("project_id", ""))
            edited_files = list(session.get("edited_files") or [])
            ended_at = str(session.get("ended_at", ""))

            if not edited_files:
                workflow.logger.info("Session %s has no edited files, skipping", session_id)
                output.sessions_skipped += 1
                continue

            # Per-file attribution: only keep files where this session is the owner
            attributed_files = [
                f for f in edited_files
                if file_owner.get(f, {}).get("session_id") == session_id
            ]

            if not attributed_files:
                workflow.logger.info(
                    "Session %s: all %d files attributed to later sessions, skipping",
                    session_id,
                    len(edited_files),
                )
                output.sessions_skipped += 1
                continue

            try:
                await self._process_session(
                    session_id=session_id,
                    project_id=project_id,
                    attributed_files=attributed_files,
                    reanalyze=input.reanalyze,
                )
                output.sessions_evaluated += 1
                if ended_at:
                    rework_candidates.append((session_id, edited_files, ended_at))
            except Exception as exc:
                error_msg = f"Session {session_id}: {human_reason(exc)}"
                workflow.logger.warning("Failed to evaluate session %s: %s", session_id, exc)
                output.errors.append(error_msg)

        # Step 3: start rework check child workflows (fire-and-forget)
        if input.start_rework_checks:
            for session_id, edited_files, ended_at in rework_candidates:
                try:
                    await self._start_rework_check(session_id, edited_files, ended_at)
                    output.rework_checks_started += 1
                except Exception as exc:
                    workflow.logger.warning(
                        "Failed to start rework check for session %s: %s",
                        session_id,
                        exc,
                    )

        workflow.logger.info(
            "Outcome evaluation complete: found=%d, evaluated=%d, skipped=%d, errors=%d, rework_checks=%d",
            output.sessions_found,
            output.sessions_evaluated,
            output.sessions_skipped,
            len(output.errors),
            output.rework_checks_started,
        )
        return output

    async def _process_session(
        self,
        *,
        session_id: str,
        project_id: str,
        attributed_files: list[str],
        reanalyze: bool = False,
    ) -> None:
        """Process a single session: (optionally reanalyze,) compute delta, store outcome."""
        workflow.logger.info(
            "Processing session %s: project=%s, attributed_files=%d",
            session_id,
            project_id,
            len(attributed_files),
        )

        # 2a. Reanalyze edited files via analysis-worker. Gated off by
        # default — see EvaluateOutcomesInput.reanalyze: the current
        # incremental path is destructive to ArchSmells.
        if project_id and reanalyze:
            try:
                await workflow.execute_activity(
                    "run_full_analysis",
                    # The SECOND caller of this activity, and it used to send six
                    # positional arguments where the analysis pipeline sent seven —
                    # two shapes for one signature, with nothing able to see they
                    # disagreed (AF-205). The comments below were placeholders for
                    # arguments that had to be passed; now they are defaults.
                    LayeredAnalysisInput(
                        project_id=project_id,
                        changed_files=attributed_files,
                    ),
                    task_queue=ANALYSIS_WORKER_QUEUE,
                    start_to_close_timeout=timedelta(minutes=30),
                    retry_policy=RetryPolicy(
                        maximum_attempts=2,
                        initial_interval=timedelta(seconds=10),
                    ),
                    heartbeat_timeout=timedelta(minutes=10),
                )
            except Exception as exc:
                workflow.logger.warning(
                    "Reanalysis failed for session %s (continuing with delta): %s",
                    session_id,
                    exc,
                )

        # 2b. Compute smell delta
        delta_raw: dict[str, Any] = await workflow.execute_activity(
            compute_smell_delta,
            args=[project_id, attributed_files],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(
                maximum_attempts=2,
                initial_interval=timedelta(seconds=2),
            ),
        )

        # 2c. Store outcome
        outcome_data: dict[str, Any] = {
            "session_id": session_id,
            "smells_before": int(delta_raw.get("smells_before", 0)),
            "smells_after": int(delta_raw.get("smells_after", 0)),
            "smells_introduced_fqns": list(delta_raw.get("smells_introduced_fqns") or []),
            "smells_resolved_fqns": list(delta_raw.get("smells_resolved_fqns") or []),
            "reanalysis_duration_ms": 0,
        }
        await workflow.execute_activity(
            store_session_outcome,
            args=[outcome_data],
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=2),
            ),
        )

    async def _start_rework_check(
        self,
        session_id: str,
        edited_files: list[str],
        ended_at: str,
    ) -> None:
        """Start a CheckReworkWorkflow as a fire-and-forget child."""
        from orchestrator_service.workflows.check_rework import (
            CheckReworkInput,
            CheckReworkWorkflow,
        )
        await workflow.start_child_workflow(
            CheckReworkWorkflow.run,
            CheckReworkInput(
                session_id=session_id,
                edited_files=edited_files,
                ended_at=ended_at,
            ),
            id=f"rework-check-{session_id}",
            parent_close_policy=ParentClosePolicy.ABANDON,
        )
