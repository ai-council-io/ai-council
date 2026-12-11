"""Temporal workflow: detect and report knowledge gaps.

Scheduled weekly (alongside the telemetry report). Finds high-importance
entities without KnowledgeEntry nodes and stores a gap report when
issues are found.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.knowledge_gaps import (
        find_knowledge_gaps,
        store_knowledge_gaps_report,
    )
    from orchestrator_service.failure_messages import human_reason


@dataclass
class KnowledgeLintingInput:
    """Input for the knowledge linting workflow."""

    project_id: str
    min_importance: int = 5


@dataclass
class KnowledgeLintingOutput:
    """Result of the knowledge linting workflow."""

    gaps_found: int = 0
    report_stored: bool = False
    error: str = ""


@workflow.defn
class KnowledgeLintingWorkflow:
    """Find undocumented high-importance entities and store a gap report.

    Orchestration only -- all business logic is in activities.
    """

    @workflow.run
    async def run(self, input: KnowledgeLintingInput) -> KnowledgeLintingOutput:
        workflow.logger.info(
            "Starting knowledge linting for project %s (min_importance=%d)",
            input.project_id,
            input.min_importance,
        )

        try:
            # Step 1: find entities without knowledge entries
            gaps: list[dict[str, object]] = await workflow.execute_activity(
                find_knowledge_gaps,
                args=[input.project_id, input.min_importance],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    initial_interval=timedelta(seconds=5),
                ),
            )

            gaps_count = len(gaps)
            workflow.logger.info(
                "Knowledge linting found %d gaps for project %s",
                gaps_count,
                input.project_id,
            )

            if gaps_count == 0:
                return KnowledgeLintingOutput(
                    gaps_found=0, report_stored=False
                )

            # Step 2: store the gap report as a knowledge entry
            await workflow.execute_activity(
                store_knowledge_gaps_report,
                args=[gaps, input.project_id],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    initial_interval=timedelta(seconds=5),
                ),
            )

            workflow.logger.info(
                "Knowledge linting report stored for project %s",
                input.project_id,
            )
            return KnowledgeLintingOutput(
                gaps_found=gaps_count, report_stored=True
            )

        except Exception as exc:
            error_msg = f"Knowledge linting failed: {human_reason(exc)}"
            workflow.logger.error(error_msg)
            return KnowledgeLintingOutput(error=error_msg)
