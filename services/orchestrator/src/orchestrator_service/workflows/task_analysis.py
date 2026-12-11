"""TaskAnalysisWorkflow — async task-local L1-L10 quality report (T11.5.c.2).

ADR-027 (amended, option C): task-local analysis runs on Council's engine, not
the VM. The agent ships the task work-tree (T11.5.b ``GetWorkTreeSnapshot``);
Council analyses it and produces the JSON-only report (T11.5.a/.c.1). The full
pipeline is minutes-long, so this is a Temporal workflow rather than a sync RPC.

Topology::

    TaskAnalysisWorkflow
      1. fetch_work_tree_snapshot   (orchestrator queue)  -> snapshot staged on /clones
      2. run_task_snapshot_analysis (analysis-worker queue) -> report dict
      3. cleanup_task_snapshot      (orchestrator queue, finally) -> drop the tarball

The snapshot tarball travels via the shared ``/clones`` volume (a path crosses
the Temporal boundary, never the multi-MB bytes — see ``activities.task_analysis``).

Delta-vs-main + persistence is T11.5.c.2.b; the trigger RPC + read surface is
T11.5.c.2.c. This block delivers the absolute report only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.analysis_contract import (
        ANALYSIS_WORKER_QUEUE,
        TaskSnapshotAnalysisInput,
    )

    from orchestrator_service.activities.task_analysis import (
        PERSIST_TASK_ANALYSIS_BUDGET_S,
        TASK_CHANGED_PATHS_BUDGET_S,
        WORK_TREE_SNAPSHOT_BUDGET_S,
        cleanup_task_snapshot,
        fetch_task_changed_paths,
        fetch_work_tree_snapshot,
        persist_task_analysis,
    )
    from orchestrator_service.coordinates import project_relative

# The analyze step runs on the analysis-worker queue (it owns the engine) and is
# dispatched BY NAME, so this workflow still needs no dependency on the
# analysis-worker package — only on the contract that names the queue.
_RUN_TASK_SNAPSHOT_ANALYSIS = "run_task_snapshot_analysis"


@dataclass
class TaskAnalysisInput:
    task_id: str
    project_id: str
    vm_id: str
    languages: list[str] = field(default_factory=list)
    # Carried for the T11.5.c.2.b delta-vs-main step (unused in .c.2.a).
    base_commit: str = ""


@dataclass
class TaskAnalysisOutput:
    report: dict[str, Any]
    head_sha: str
    file_count: int
    # Before/after smell delta vs main (T11.5.c.2.b), computed + persisted by
    # task-workspace-service: {added, resolved, unchanged, main_smell_count,
    # task_smell_count}. Empty when persistence was skipped/failed.
    delta: dict[str, int] = field(default_factory=dict)


@workflow.defn
class TaskAnalysisWorkflow:
    @workflow.run
    async def run(self, input: TaskAnalysisInput) -> TaskAnalysisOutput:
        # Deterministic report timestamp (survives activity retries / replay).
        generated_at = workflow.now().isoformat()

        snapshot = await workflow.execute_activity(
            fetch_work_tree_snapshot,
            # ARGS, not a new command: extending an activity's arguments is
            # replay-safe (ADR-047 rule 5), and the project is what lets the
            # activity say which coordinates the snapshot arrived in.
            args=[input.task_id, input.vm_id, input.project_id],
            start_to_close_timeout=timedelta(seconds=WORK_TREE_SNAPSHOT_BUDGET_S),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        snapshot_path = snapshot["snapshot_path"]
        # D2: the repository segment the snapshot is MISSING, "" when it has one.
        # A history recorded before the field existed carries no key, and "" is
        # the answer that reproduces that run exactly.
        repo_segment = str(snapshot.get("repo_segment", ""))

        # What the task differs from its base by — the overlay stores the
        # DIFFERENCE, not the tree (ADR-061 §5), and the snapshot carries a file
        # count rather than paths. Failure here costs the overlay, never the
        # report: the activity returns an empty list rather than raising.
        #
        # Gated at introduction (ADR-047): this ADDS a command to a live
        # sequence, and every execution already in flight was recorded without
        # it. Un-gated, their replay diverges at this point — and a replay that
        # diverges does not crash, it retries the workflow task forever.
        changed_paths: list[str] = []
        if workflow.patched("task-overlay-changed-paths"):
            changed_paths = await workflow.execute_activity(
                fetch_task_changed_paths,
                args=[input.task_id, input.base_commit],
                start_to_close_timeout=timedelta(seconds=TASK_CHANGED_PATHS_BUDGET_S),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            # The list must move with the TREE, and this is the silent half:
            # `overlay_difference` keeps a node only when its path is IN this
            # list, so extracting under the segment and leaving the list flat
            # yields an EMPTY overlay — read downstream as "this task changed
            # nothing" rather than as a broken computation. Pure, so it adds no
            # command to the sequence.
            changed_paths = project_relative(changed_paths, repo_segment)

        try:
            report = await workflow.execute_activity(
                _RUN_TASK_SNAPSHOT_ANALYSIS,
                TaskSnapshotAnalysisInput(
                    snapshot_path=snapshot_path,
                    project_id=input.project_id,
                    languages=input.languages,
                    generated_at=generated_at,
                    task_id=input.task_id,
                    changed_paths=changed_paths,
                    repo_segment=repo_segment,
                ),
                task_queue=ANALYSIS_WORKER_QUEUE,
                start_to_close_timeout=timedelta(minutes=15),
                retry_policy=RetryPolicy(
                    maximum_attempts=2,
                    initial_interval=timedelta(seconds=10),
                ),
            )
        finally:
            # Best-effort: never let a cleanup hiccup mask the real result/error,
            # and never leave a multi-MB tarball on the shared volume.
            try:
                await workflow.execute_activity(
                    cleanup_task_snapshot,
                    args=[snapshot_path],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
            except Exception as exc:  # noqa: BLE001 — cleanup is best-effort
                workflow.logger.warning(
                    "task snapshot cleanup failed for %s: %s", snapshot_path, exc,
                )

        # Hand the report to task-workspace-service: it computes the real
        # before/after smell delta vs main and caches report+delta. Runs only on
        # a successful analysis (a failed analyze raised out of the try above).
        delta = await workflow.execute_activity(
            persist_task_analysis,
            args=[
                input.task_id,
                input.project_id,
                input.base_commit,
                snapshot["head_sha"],
                generated_at,
                report,
            ],
            start_to_close_timeout=timedelta(seconds=PERSIST_TASK_ANALYSIS_BUDGET_S),
            retry_policy=RetryPolicy(
                maximum_attempts=3,
                initial_interval=timedelta(seconds=5),
            ),
        )

        return TaskAnalysisOutput(
            report=report,
            head_sha=snapshot["head_sha"],
            file_count=snapshot["file_count"],
            delta=delta,
        )
