"""The orchestrator's Temporal worker: the open workflows and activities, plus what the build's extension adds.

`OPEN_WORKFLOWS` and `OPEN_ACTIVITIES` are read by `tests/unit/test_orchestrator/test_branch_activities_registered.py`:
a workflow or activity registered anywhere else is outside that gate.
"""

from __future__ import annotations

from collections.abc import Callable

from temporalio.client import Client
from temporalio.worker import Worker

from orchestrator_service.activities.analysis_job_reconciliation import (
    reconcile_analysis_jobs,
)
from orchestrator_service.activities.analysis_queue import (
    enqueue_analysis,
    enqueue_and_await_analysis,
    read_main_poll_retry_sha,
)
from orchestrator_service.activities.analysis_queue_reconciliation import (
    sweep_orphan_analysis_queues,
)
from orchestrator_service.activities.archive_old_partitions import (
    archive_old_partitions_activity,
)
from orchestrator_service.activities.branch_sync_runs import (
    record_branch_sync_run,
)
from orchestrator_service.activities.build_export_bundle import build_export_bundle
from orchestrator_service.activities.capture_task_knowledge import (
    capture_knowledge_after_merge,
)
from orchestrator_service.activities.claim_review_sweep import sweep_claim_reviews
from orchestrator_service.activities.clone_repo import clone_or_pull_repo
from orchestrator_service.activities.close_stale_sessions import (
    close_stale_sessions_activity,
)
from orchestrator_service.activities.defect_fix_commits import find_defect_fix_commits
from orchestrator_service.activities.described_commit import record_described_commits
from orchestrator_service.activities.detect_languages import (
    detect_and_persist_languages,
)
from orchestrator_service.activities.dev_server import (
    allocate_dev_server_port,
    get_dev_server_status,
    list_running_dev_servers,
    reconcile_dev_server,
    start_dev_server,
    stop_dev_server,
)
from orchestrator_service.activities.discover_local_origin import (
    discover_local_origin,
)
from orchestrator_service.activities.dispatch_agent import dispatch_to_agent
from orchestrator_service.activities.dispatch_local_bundle import (
    dispatch_local_bundle,
)
from orchestrator_service.activities.export_bundle import export_project_bundle
from orchestrator_service.activities.export_subgraph import (
    export_convention_knowledge_subgraph,
)
from orchestrator_service.activities.forge_credentials import (
    get_forge_push_credential,
)
from orchestrator_service.activities.host_job_token import mint_ingest_token
from orchestrator_service.activities.knowledge_gaps import (
    find_knowledge_gaps,
    store_knowledge_gaps_report,
)
from orchestrator_service.activities.knowledge_review import (
    drop_knowledge_review_material,
    knowledge_reviewer_of,
    lease_knowledge_review_probes,
    lease_knowledge_reviews,
    list_due_knowledge_reviews,
    mint_blind_knowledge_review_token,
    mint_knowledge_review_token,
    record_knowledge_review,
    record_knowledge_review_probes,
    report_knowledge_review_impediments,
    stage_knowledge_review_bodies,
    stage_knowledge_review_evidence,
)
from orchestrator_service.activities.mentor_activities import (
    set_task_session_id,
)
from orchestrator_service.activities.mr_review_sweep import (
    dispatch_mr_review,
    list_mr_review_watermarks,
    list_open_mrs_for_repo,
    list_open_review_requests,
    list_projects_for_mr_watch,
    record_mr_sweep,
    settle_review_request,
    stamp_mr_review_dispatched,
)
from orchestrator_service.activities.notify import publish_event
from orchestrator_service.activities.outcomes import (
    check_files_touched_again,
    compute_smell_delta,
    find_closed_sessions_without_outcome,
    store_session_outcome,
    update_rework_rate,
)
from orchestrator_service.activities.parse import parse_project
from orchestrator_service.activities.persist_clone_path import (
    persist_local_clone_path,
)
from orchestrator_service.activities.persist_forge_identity import (
    persist_forge_identity,
)
from orchestrator_service.activities.prepare_project_root import prepare_project_root
from orchestrator_service.activities.project_poll import (
    list_all_projects_for_analysis,
    list_forge_projects_for_poll,
    poll_project_commits,
    poll_repository_commits,
    set_project_last_batch_sha,
    set_project_watermark,
    set_repository_batch_sha,
    set_repository_watermark,
)
from orchestrator_service.activities.project_purge import (
    archive_project_knowledge,
    delete_project_row,
    finish_project_clear,
    name_stalled_purges,
    purge_project_graph,
    purge_project_roles,
    purge_project_vectors,
    record_purge_failure,
    remove_project_disk,
    stop_project_writers,
    sweep_orphan_data,
)
from orchestrator_service.activities.provision_deployment import (
    provision_task_deployment,
)
from orchestrator_service.activities.rebind_conventions import rebind_conventions
from orchestrator_service.activities.rebind_knowledge import rebind_knowledge
from orchestrator_service.activities.record_turn_error import record_turn_error
from orchestrator_service.activities.record_user_message import record_user_message
from orchestrator_service.activities.resolve_analyze_input import resolve_analyze_input
from orchestrator_service.activities.resolve_authors import resolve_authors_to_emails
from orchestrator_service.activities.review_change import (
    measure_review_change,
)
from orchestrator_service.activities.review_hunks import (
    measure_review_hunks,
)
from orchestrator_service.activities.review_identity import (
    resolve_review_identity,
)
from orchestrator_service.activities.review_material import (
    release_review_checkout,
    resolve_review_bases,
    stand_up_review_checkout,
    sweep_stale_review_material,
)
from orchestrator_service.activities.review_rules import stage_review_rules
from orchestrator_service.activities.rollup_knowledge_access import (
    rollup_knowledge_access_activity,
)
from orchestrator_service.activities.rollup_search_followups import (
    rollup_search_followups_activity,
)
from orchestrator_service.activities.seed_knowledge_from_history import (
    seed_knowledge_from_history_activity,
)
from orchestrator_service.activities.seed_runs import (
    list_repositories_to_seed,
    record_seed_run,
)
from orchestrator_service.activities.session_recovery_brief import (
    build_session_recovery_brief,
)
from orchestrator_service.activities.sync_branches import (
    cleanup_branch_export,
    export_branch_tree,
    plan_overlay_recompute,
    plan_overlay_recompute_v2,
    refresh_branch_refs,
    refresh_branch_refs_v2,
    register_task_branch,
    resolve_repos_to_sync,
    sync_project_branches,
)
from orchestrator_service.activities.task_analysis import (
    cleanup_task_snapshot,
    fetch_task_changed_paths,
    fetch_work_tree_snapshot,
    persist_task_analysis,
    sweep_orphan_task_snapshots,
)
from orchestrator_service.activities.task_lifecycle_reconciliation import (
    sweep_orphan_task_lifecycle_workflows,
)
from orchestrator_service.activities.task_mr_poll import (
    list_submitted_tasks_for_poll,
    poll_task_mr_state,
    set_task_mr_after_poll,
)
from orchestrator_service.activities.ticket_distill_controls import ticket_distill_controls
from orchestrator_service.activities.ticket_source_poll import (
    advance_ticket_distill,
    list_named_ticket_sources,
    list_ticket_sources_for_poll,
    mint_ticket_distill_token,
    record_ticket_distill_run,
    set_ticket_source_poll_status,
    sync_ticket_source,
)
from orchestrator_service.activities.toolkit import (
    begin_toolkit_update,
    dispatch_update_toolkit,
    get_vm_toolkit_state,
    record_toolkit_update_result,
)
from orchestrator_service.activities.update_progress import (
    create_analysis_job,
    update_job_progress,
)
from orchestrator_service.activities.update_repository import (
    update_repository_default_branch,
)
from orchestrator_service.activities.update_task import update_task_state
from orchestrator_service.activities.upload_export import upload_export_bundle
from orchestrator_service.activities.vector_reconcile import reconcile_vector_index
from orchestrator_service.activities.version_edges import version_project_edges
from orchestrator_service.config import settings
from orchestrator_service.extension import OrchestratorExtension
from orchestrator_service.work_allowance_interceptor import WorkAllowanceInterceptor
from orchestrator_service.workflows.analysis_job_reconciliation import (
    AnalysisJobReconciliationSweepWorkflow,
)
from orchestrator_service.workflows.analysis_queue import AnalysisQueueWorkflow
from orchestrator_service.workflows.analysis_queue_reconciliation import (
    AnalysisQueueReconciliationSweepWorkflow,
)
from orchestrator_service.workflows.analyze_project import AnalyzeProjectWorkflow
from orchestrator_service.workflows.apoc_export_debouncer import (
    ApocExportDebouncerWorkflow,
)
from orchestrator_service.workflows.archive_old_partitions import (
    ArchiveOldPartitionsWorkflow,
)
from orchestrator_service.workflows.branch_overlay_sweep import (
    BranchOverlaySweepWorkflow,
)
from orchestrator_service.workflows.check_rework import CheckReworkWorkflow
from orchestrator_service.workflows.claim_review_sweep import (
    ClaimReviewSweepWorkflow,
)
from orchestrator_service.workflows.claude_connection_check import (
    ClaudeConnectionCheckWorkflow,
)
from orchestrator_service.workflows.claude_models import ReadClaudeModelsWorkflow
from orchestrator_service.workflows.close_stale_sessions import (
    CloseStaleSessionsWorkflow,
)
from orchestrator_service.workflows.defect_fix_commits import FindDefectFixCommitsWorkflow
from orchestrator_service.workflows.dev_server_lifecycle import (
    StartDevServerWorkflow,
    StopDevServerWorkflow,
)
from orchestrator_service.workflows.dev_server_reconciliation import (
    DevServerReconciliationSweepWorkflow,
)
from orchestrator_service.workflows.evaluate_outcomes import EvaluateSessionOutcomesWorkflow
from orchestrator_service.workflows.knowledge_linting import KnowledgeLintingWorkflow
from orchestrator_service.workflows.knowledge_review import (
    KnowledgeReviewDispatchWorkflow,
    KnowledgeReviewRunWorkflow,
)
from orchestrator_service.workflows.mr_review_sweep import (
    MrReviewSweepWorkflow,
)
from orchestrator_service.workflows.nightly_analysis import (
    NightlyAnalysisSweepWorkflow,
)
from orchestrator_service.workflows.project_main_poll import (
    ProjectMainPollSweepWorkflow,
)
from orchestrator_service.workflows.project_purge import (
    OrphanDataSweepWorkflow,
    OrphanPurgeWorkflow,
    ProjectPurgeWorkflow,
)
from orchestrator_service.workflows.resolve_review_bases import (
    ResolveReviewBasesWorkflow,
)
from orchestrator_service.workflows.review_change import (
    ReviewChangeWorkflow,
)
from orchestrator_service.workflows.review_groups import (
    ReviewGroupsWorkflow,
)
from orchestrator_service.workflows.review_hunks import (
    ReviewHunksWorkflow,
)
from orchestrator_service.workflows.review_material_cleanup import (
    ReviewMaterialCleanupSweepWorkflow,
)
from orchestrator_service.workflows.rollup_knowledge_access import (
    RollupKnowledgeAccessWorkflow,
)
from orchestrator_service.workflows.rollup_search_followups import (
    RollupSearchFollowupsWorkflow,
)
from orchestrator_service.workflows.second_pass import (
    SecondPassWorkflow,
)
from orchestrator_service.workflows.seed_knowledge_sweep import (
    SeedKnowledgeSweepWorkflow,
)
from orchestrator_service.workflows.seed_project_knowledge import (
    SeedProjectKnowledgeWorkflow,
)
from orchestrator_service.workflows.suggest_branch_name import (
    SuggestBranchNameWorkflow,
)
from orchestrator_service.workflows.sync_branches import SyncBranchesWorkflow
from orchestrator_service.workflows.task_analysis import TaskAnalysisWorkflow
from orchestrator_service.workflows.task_lifecycle import TaskLifecycleWorkflow
from orchestrator_service.workflows.task_lifecycle_reconciliation import (
    TaskLifecycleReconciliationSweepWorkflow,
)
from orchestrator_service.workflows.task_mr_poll import TaskMrPollSweepWorkflow
from orchestrator_service.workflows.task_snapshot_cleanup import (
    TaskSnapshotCleanupSweepWorkflow,
)
from orchestrator_service.workflows.ticket_source_poll import (
    TicketSourcePollSweepWorkflow,
)
from orchestrator_service.workflows.update_toolkit import UpdateToolkitWorkflow
from orchestrator_service.workflows.vector_reconcile import (
    VectorIndexReconcileWorkflow,
)

OPEN_WORKFLOWS: tuple[type, ...] = (
    AnalyzeProjectWorkflow,
    AnalysisQueueWorkflow,
    EvaluateSessionOutcomesWorkflow,
    CheckReworkWorkflow,
    CloseStaleSessionsWorkflow,
    RollupKnowledgeAccessWorkflow,
    RollupSearchFollowupsWorkflow,
    ArchiveOldPartitionsWorkflow,
    KnowledgeLintingWorkflow,
    ApocExportDebouncerWorkflow,
    ProjectMainPollSweepWorkflow,
    TicketSourcePollSweepWorkflow,
    NightlyAnalysisSweepWorkflow,
    BranchOverlaySweepWorkflow,
    TaskLifecycleWorkflow,
    TaskMrPollSweepWorkflow,
    MrReviewSweepWorkflow,
    TaskAnalysisWorkflow,
    TaskSnapshotCleanupSweepWorkflow,
    ReviewMaterialCleanupSweepWorkflow,
    TaskLifecycleReconciliationSweepWorkflow,
    AnalysisQueueReconciliationSweepWorkflow,
    AnalysisJobReconciliationSweepWorkflow,
    ClaimReviewSweepWorkflow,
    KnowledgeReviewDispatchWorkflow,
    KnowledgeReviewRunWorkflow,
    ProjectPurgeWorkflow,
    OrphanPurgeWorkflow,
    OrphanDataSweepWorkflow,
    VectorIndexReconcileWorkflow,
    SeedProjectKnowledgeWorkflow,
    SeedKnowledgeSweepWorkflow,
    DevServerReconciliationSweepWorkflow,
    StartDevServerWorkflow,
    StopDevServerWorkflow,
    UpdateToolkitWorkflow,
    SyncBranchesWorkflow,
    SuggestBranchNameWorkflow,
    ReviewGroupsWorkflow,
    ReviewChangeWorkflow,
    ReviewHunksWorkflow,
    ResolveReviewBasesWorkflow,
    FindDefectFixCommitsWorkflow,
    # Asked of the host worker: the CLI's model names, and «Check now» (RN-1.0).
    ReadClaudeModelsWorkflow,
    ClaudeConnectionCheckWorkflow,
    SecondPassWorkflow,
)

OPEN_ACTIVITIES: tuple[Callable[..., object], ...] = (
    parse_project,
    detect_and_persist_languages,
    publish_event,
    update_job_progress,
    create_analysis_job,
    rebind_conventions,
    rebind_knowledge,
    version_project_edges,
    record_described_commits,
    sync_project_branches,
    resolve_repos_to_sync,
    record_branch_sync_run,
    plan_overlay_recompute,
    plan_overlay_recompute_v2,
    refresh_branch_refs,
    refresh_branch_refs_v2,
    export_branch_tree,
    cleanup_branch_export,
    register_task_branch,
    close_stale_sessions_activity,
    rollup_knowledge_access_activity,
    rollup_search_followups_activity,
    archive_old_partitions_activity,
    find_closed_sessions_without_outcome,
    compute_smell_delta,
    store_session_outcome,
    check_files_touched_again,
    update_rework_rate,
    find_knowledge_gaps,
    store_knowledge_gaps_report,
    export_convention_knowledge_subgraph,
    resolve_authors_to_emails,
    build_export_bundle,
    upload_export_bundle,
    export_project_bundle,
    list_forge_projects_for_poll,
    mint_ingest_token,
    list_named_ticket_sources,
    list_ticket_sources_for_poll,
    sync_ticket_source,
    set_ticket_source_poll_status,
    mint_ticket_distill_token,
    ticket_distill_controls,
    advance_ticket_distill,
    record_ticket_distill_run,
    list_all_projects_for_analysis,
    poll_project_commits,
    poll_repository_commits,
    set_repository_batch_sha,
    set_repository_watermark,
    update_repository_default_branch,
    set_project_watermark,
    set_project_last_batch_sha,
    list_submitted_tasks_for_poll,
    poll_task_mr_state,
    capture_knowledge_after_merge,
    seed_knowledge_from_history_activity,
    list_repositories_to_seed,
    record_seed_run,
    set_task_mr_after_poll,
    fetch_work_tree_snapshot,
    cleanup_task_snapshot,
    fetch_task_changed_paths,
    resolve_review_bases,
    find_defect_fix_commits,
    stand_up_review_checkout,
    release_review_checkout,
    stage_review_rules,
    resolve_review_identity,
    measure_review_change,
    measure_review_hunks,
    persist_task_analysis,
    sweep_orphan_task_snapshots,
    sweep_stale_review_material,
    list_projects_for_mr_watch,
    list_mr_review_watermarks,
    list_open_mrs_for_repo,
    dispatch_mr_review,
    stamp_mr_review_dispatched,
    record_mr_sweep,
    list_open_review_requests,
    settle_review_request,
    sweep_orphan_task_lifecycle_workflows,
    sweep_orphan_analysis_queues,
    sweep_claim_reviews,
    list_due_knowledge_reviews,
    lease_knowledge_reviews,
    knowledge_reviewer_of,
    lease_knowledge_review_probes,
    stage_knowledge_review_bodies,
    stage_knowledge_review_evidence,
    mint_knowledge_review_token,
    mint_blind_knowledge_review_token,
    record_knowledge_review,
    record_knowledge_review_probes,
    report_knowledge_review_impediments,
    drop_knowledge_review_material,
    reconcile_analysis_jobs,
    stop_project_writers,
    archive_project_knowledge,
    purge_project_graph,
    purge_project_vectors,
    remove_project_disk,
    purge_project_roles,
    delete_project_row,
    finish_project_clear,
    name_stalled_purges,
    record_purge_failure,
    sweep_orphan_data,
    reconcile_vector_index,
    dispatch_to_agent,
    dispatch_local_bundle,
    record_turn_error,
    record_user_message,
    build_session_recovery_brief,
    set_task_session_id,
    update_task_state,
    clone_or_pull_repo,
    prepare_project_root,
    discover_local_origin,
    get_forge_push_credential,
    persist_local_clone_path,
    provision_task_deployment,
    persist_forge_identity,
    # ADR-052 per-project analysis queue: enqueue seams + the late
    # resolve that reads the project as it is when the analysis starts.
    enqueue_analysis,
    enqueue_and_await_analysis,
    read_main_poll_retry_sha,
    resolve_analyze_input,
    # T10.4.c.2.a dev-server lifecycle activities.  Each one is
    # independently invocable by workflows; the per-task signal
    # workflow that wires them together lands in T10.4.d.
    allocate_dev_server_port,
    start_dev_server,
    stop_dev_server,
    get_dev_server_status,
    reconcile_dev_server,
    list_running_dev_servers,
    # T-VMU remote toolkit-update activities.
    begin_toolkit_update,
    dispatch_update_toolkit,
    get_vm_toolkit_state,
    record_toolkit_update_result,
)


def build_worker(client: Client, extension: OrchestratorExtension) -> Worker:
    """The worker on the orchestrator's queue: the open lists first, then the extension's."""
    return Worker(
        client,
        task_queue=settings.task_queue,
        workflows=[*OPEN_WORKFLOWS, *extension.workflows()],
        activities=[*OPEN_ACTIVITIES, *extension.activities()],
        # Every activity attempt opens an allowance from its own start_to_close, so each
        # subprocess wait inside it ends before Temporal ends the activity (deadline
        # convention, case 5). Without it a git allowed 1 800 s inside a 600 s activity was
        # cancelled mid-download on every heavy pass — 171 half-received packs filled the
        # production disk on 2026-09-20. The tracing interceptor rides on the client.
        interceptors=[WorkAllowanceInterceptor()],
    )
