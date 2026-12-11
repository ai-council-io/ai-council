"""Temporal workflow: check if edited files were reworked within 24 hours.

Started as a child workflow by ``EvaluateSessionOutcomesWorkflow``
for each evaluated session. Uses a Temporal durable timer
(``workflow.sleep``) to wait 24 hours, then checks for rework.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.rework import rework_rate

    from orchestrator_service.activities.outcomes import (
        check_files_touched_again,
        update_rework_rate,
    )


@dataclass
class CheckReworkInput:
    """Input for the rework check workflow."""

    session_id: str
    edited_files: list[str] = field(default_factory=list)
    ended_at: str = ""  # ISO-8601


@dataclass
class CheckReworkOutput:
    """Result of the rework check workflow."""

    session_id: str
    files_touched_again: list[str] = field(default_factory=list)
    # None, never 0.0: an empty edited-file list means the rate was measured over nothing,
    # and 0.0 is the healthiest value it can take. Adding a defaulted field and widening a
    # type are ARGUMENT changes, which Temporal's determinism check does not compare — only
    # the command sequence, which this change leaves untouched.
    rework_rate: float | None = None


@workflow.defn
class CheckReworkWorkflow:
    """Check if files edited by a session were reworked within 24h.

    Steps:
    1. Sleep 24h (Temporal durable timer).
    2. Query telemetry-service for file_edit events on the same files.
    3. Update the session outcome with rework rate.
    """

    @workflow.run
    async def run(self, input: CheckReworkInput) -> CheckReworkOutput:
        """Execute the rework check after 24h delay."""
        workflow.logger.info(
            "Rework check scheduled for session %s (%d files), sleeping 24h",
            input.session_id,
            len(input.edited_files),
        )

        # Step 1: durable 24h timer
        await workflow.sleep(timedelta(hours=24))

        workflow.logger.info("Rework check waking up for session %s", input.session_id)

        if not input.edited_files or not input.ended_at:
            return CheckReworkOutput(session_id=input.session_id)

        # Compute the 24h window: from session end to +24h
        from datetime import datetime
        ended_at_dt = datetime.fromisoformat(input.ended_at)
        before_dt = ended_at_dt + timedelta(hours=24)

        # Step 2: check which files were touched again
        files_touched: list[str] = await workflow.execute_activity(
            check_files_touched_again,
            args=[
                input.session_id,
                input.edited_files,
                input.ended_at,
                before_dt.isoformat(),
            ],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=2),
            ),
        )

        rate = rework_rate(len(files_touched), len(input.edited_files))

        # Step 3: update outcome with rework rate
        await workflow.execute_activity(
            update_rework_rate,
            args=[input.session_id, files_touched, len(input.edited_files)],
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=2),
            ),
        )

        workflow.logger.info(
            "Rework check complete for session %s: %s (%d/%d files)",
            input.session_id,
            "not measurable" if rate is None else f"{rate:.2f}",
            len(files_touched),
            len(input.edited_files),
        )

        return CheckReworkOutput(
            session_id=input.session_id,
            files_touched_again=files_touched,
            rework_rate=rate,
        )
