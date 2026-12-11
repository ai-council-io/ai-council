from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    CancelledError,
    WorkflowAlreadyStartedError,
)
from temporalio.workflow import ParentClosePolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.analysis_contract import (
        ANALYSIS_WORKER_QUEUE,
        ExternalAnalysisInput,
        ExternalSourceSelectionInput,
        LayeredAnalysisInput,
        VectorizeProjectInput,
    )
    from ai_council_shared.git_http import is_transient_remote_error

    from orchestrator_service.activities.branch_sync_runs import TRIGGER_ANALYSIS
    from orchestrator_service.activities.clone_repo import clone_or_pull_repo
    from orchestrator_service.activities.detect_languages import (
        detect_and_persist_languages,
    )
    from orchestrator_service.activities.forge_credentials import (
        get_forge_push_credential,
    )
    from orchestrator_service.activities.notify import publish_event
    from orchestrator_service.activities.parse import parse_project
    from orchestrator_service.activities.persist_clone_path import (
        persist_local_clone_path,
    )
    from orchestrator_service.activities.persist_forge_identity import (
        persist_forge_identity,
    )
    from orchestrator_service.activities.prepare_project_root import (
        RepoToPrepare,
        prepare_project_root,
    )
    from orchestrator_service.activities.project_poll import (
        set_project_last_batch_sha,
        set_repository_batch_sha,
    )
    from orchestrator_service.activities.rebind_conventions import (
        REBIND_ACTIVITY_BUDGET_S,
        rebind_conventions,
    )
    from orchestrator_service.activities.rebind_knowledge import rebind_knowledge
    from orchestrator_service.activities.sync_branches import (
        SWEEP_TIMEOUT,
        RepoToSync,
        sync_project_branches,
    )
    from orchestrator_service.activities.update_progress import (
        create_analysis_job,
        update_job_progress,
    )
    from orchestrator_service.activities.update_repository import (
        update_repository_default_branch,
    )
    from orchestrator_service.activities.version_edges import version_project_edges
    from orchestrator_service.analysis_request import AnalyzeProjectInput
    from orchestrator_service.failure_messages import (
        activity_reason,
        clone_failure_message,
        human_reason,
    )
    from orchestrator_service.workflow_ids import branch_sync_workflow_id
    from orchestrator_service.workflows.described_commit_step import record_what_the_analysis_described
    from orchestrator_service.workflows.out_of_band import (
        execute_out_of_band_activity,
        probe_failure,
    )
    from orchestrator_service.workflows.source_scan import (
        ScanRoute,
        ScanUnitInput,
        ScanWorkerAnswer,
        scan_route,
    )
    from orchestrator_service.workflows.sync_branches import (
        SyncBranchesInput,
        SyncBranchesWorkflow,
    )

#: Wall-clock granted to each of the two rebind steps (2.5 conventions, 2.6 knowledge).
#:
#: Named because a test pins the RELATIONSHIP to the domain function's own budget rather than
#: either number: graph-service's ``REBIND_BUDGET_S`` must stay strictly below this, so the
#: function returns a coverage figure under its own budget instead of being killed here. A kill
#: is invisible — the ``except Exception`` below swallows it as "(non-critical)" — which is how a
#: rebind reaching 8 % of the entries went unnoticed for months. The seconds live beside the
#: activities, whose graph stubs derive their deadline from the same number.
REBIND_ACTIVITY_BUDGET = timedelta(seconds=REBIND_ACTIVITY_BUDGET_S)




#: Patch id gating the scan's degradation to its route's fallback (ADR-047 rule 1: gate a
#: command-sequence change AT INTRODUCTION; the id predates routes and is kept, it is recorded
#: in histories). The exception TYPE alone is not a safe gate: orchestrator and the scan worker
#: are separate deployments, so a rollout that restarts the worker
#: FIRST lets the degrading failure land in the history of a workflow still being driven
#: by the OLD orchestrator — which records no fallback command. Replaying that history
#: on the new code would schedule one, diverge, and (this workflow fails fast on
#: nondeterminism) kill the in-flight analysis. ``workflow.patched`` returns False for
#: exactly those histories, so they keep the sequence they were recorded with.
CSHARP_BUILD_DEGRADATION_PATCH = "csharp-build-degradation"

#: Patch id gating the external-phase progress reports (ADR-047 rule 1: gate a
#: command-sequence change AT INTRODUCTION). Step 2.8 gains ``update_job_progress``
#: activities per scan unit; a history recorded without them would diverge on
#: replay and, since this workflow fails fast on nondeterminism, die.
EXTERNAL_PHASE_PROGRESS_PATCH = "external-phase-progress"

#: Patch id gating the branch-graph sync (ADR-061 B1.5; ADR-047 rule 1 — gate a
#: command-sequence change AT INTRODUCTION). Step 2.6b adds one activity; a
#: history recorded without it would diverge on replay and, since this workflow
#: fails fast on nondeterminism, kill an in-flight analysis.
BRANCH_SYNC_PATCH = "branch-graph-sync"

#: Patch id RETIRING step 2.6b, the analysis's own branch writer (ADR-107).
#:
#: Removing a command needs a gate exactly as adding one does, and the polarity is what makes
#: it work: a history recorded before this shipped carries no marker, `patched` answers False,
#: `not False` runs the activity — so the old history replays against its own sequence. A new
#: run records the marker, answers True, and skips.
#:
#: What replaces it is not new: step 2.6d already starts the sweep workflow, which runs the
#: same activity after refreshing the refs and follows it with the overlay recompute and a
#: journal row. Keeping both meant two writers of one graph seconds apart, either of which
#: could also overlap the hourly schedule — and on a 2 590-branch repository neither finished.
INLINE_BRANCH_SWEEP_RETIRED_PATCH = "branch-sync-inline-retired"

#: Patch id gating the branch-overlay refresh request (audit AF-63/AF-66; ADR-047 rule 1 —
#: same reason as BRANCH_SYNC_PATCH). Step 2.6d starts one child workflow.
BRANCH_OVERLAY_REFRESH_PATCH = "branch-overlay-refresh"

#: Patch id gating edge versioning (AM-9.2, ADR-064; ADR-047 rule 1 — same reason as
#: BRANCH_SYNC_PATCH above). Step 2.6c adds one activity to the command sequence.
EDGE_VERSIONING_PATCH = "edge-versioning"

#: Patch id gating the scan-worker version pre-flight (ADR-047 rule 1). Step 2.8
#: gains one ``describe_scan_worker`` activity per scan; a history recorded
#: without it would diverge on replay and die.
SCAN_WORKER_PREFLIGHT_PATCH = "scan-worker-preflight"

#: Patch id gating the ``linking`` progress report before steps 2.5-2.7 (ADR-047 rule 1 — one
#: ``update_job_progress`` added to a live sequence). Those steps relink conventions and knowledge
#: and version the architecture's edges — 88 s on this project's own run (2026-09-30) — and
#: reported nothing, so the analysis page named the last layer as running all that time.
POST_ANALYSIS_PROGRESS_PATCH = "post-analysis-progress"

#: Where the external phase (scan + findings pull) lives on the job's progress
#: bar. The static layers occupy 0.20–0.65 (``_update_layer_progress`` in the
#: analysis worker) and post-pipeline vectorization reports 0.90, so the gap
#: between them belongs to Step 2.8. It used to report nothing at all: on
#: 2026-07-24 a 31-minute run sat frozen on "L7, 46%" for its last 25 minutes —
#: the last static layer to report before the phase that was actually running.
#: The ``linking`` stage before it (steps 2.5-2.7) reports the boundary itself.
_EXTERNAL_PHASE_START = 0.65
_EXTERNAL_PHASE_END = 0.90


def _failed_with(exc: BaseException, error_type: str) -> bool:
    """Did the scan fail with the error type its route degrades on (a broken build, say)?

    Temporal's default failure converter stamps the activity exception's CLASS NAME onto the
    ``ApplicationError`` it wraps, so the route can name it without the workflow importing the
    worker's code. An empty ``error_type`` degrades on nothing.

    This only says WHAT failed. Whether the fallback may be scheduled is a separate,
    replay-safety question — see :data:`CSHARP_BUILD_DEGRADATION_PATCH`.
    """
    cause = exc.__cause__
    return bool(error_type) and isinstance(cause, ApplicationError) and cause.type == error_type


def _probe_failure(route: ScanRoute, exc: BaseException) -> ApplicationError:
    """Why the route's worker could not be used, from the way its probe failed."""
    return probe_failure(route.queue, route.remedy, exc)


@dataclass(frozen=True)
class RebindReading:
    """What one rebind pass means for the job record: an error, a notice, or nothing.

    Two channels because the two cases ask different things of the reader. A pass that advanced
    its frontier and stopped at its budget is the mechanism working as designed (ADR-137): least
    recently bound first, and the next analysis continues it. Nothing is broken and nothing is for
    the reader to fix, so it is a NOTICE — the rest keep bindings from an older graph, and that is
    worth knowing. A pass that advanced NOTHING while there was work is a stuck frontier — exactly
    what big-crm had through every analysis from 2026-09-20 — and that is an ERROR.

    Until 2026-09-23 neither reached the job at all; from then until this split both were errors,
    which turned every analysis of a large project amber with "fix them and run the analysis
    again" (ai-council 2026-09-29: 184 of 1 949 knowledge entries, a healthy pass).

    A payload without both counts says nothing here, rather than being read as complete or as
    empty: a partial figure cannot be judged, and inventing one would be the worse lie.
    """

    errors: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


def read_rebind(
    what: str, result: object, processed_key: str, available_key: str, noun: str,
) -> RebindReading:
    """Classify one rebind pass's answer — see :class:`RebindReading`."""
    if not isinstance(result, dict):
        return RebindReading()
    done, total = result.get(processed_key), result.get(available_key)
    if not isinstance(done, int) or not isinstance(total, int) or done >= total:
        return RebindReading()
    if done <= 0:
        return RebindReading(errors=(
            f"{what} rebind covered 0 of {total} {noun} within its budget: the pass could not "
            f"finish even the first one, so every {noun[:-1]} keeps bindings from an older graph "
            "and the next analysis would stop at the same place. Root cause is in the "
            "graph-service log (a pattern that takes too long to count is named there). "
            "Next step: narrow that pattern, then run the analysis again",
        ))
    return RebindReading(notices=(
        f"{what} bindings refreshed for {done} of {total} {noun} this run; the other "
        f"{total - done} keep their current bindings and are refreshed by the next runs, "
        "least recently refreshed first",
    ))


def _is_cancellation(exc: BaseException) -> bool:
    """Is this exception a workflow cancellation (bare, or wrapped by an activity)?

    ``temporalio.exceptions.CancelledError`` IS an ``Exception`` subclass, so a
    bare one is caught by ``except Exception`` and has no ``__cause__`` — testing
    only the cause would fold a cancellation into ``errors`` and keep scheduling
    activities during it. Same two-part check the ``run`` handlers use.
    """
    return isinstance(exc, CancelledError) or isinstance(exc.__cause__, CancelledError)


# ADR-027 two-speed analysis: the workflow runs one of three layer-set
# pipelines, selected by ``AnalyzeProjectInput.mode``:
#   "full"  → every layer (``run_full_analysis``; honours ``input.layers``
#             for incremental subsets) — the historical default.
#   "hot"   → enforcement-critical subset (``run_hot_analysis``, HOT_LAYERS:
#             structure + deps + code symbols/embeddings + convention bindings).
#   "batch" → retrospective-quality subset (``run_batch_analysis``,
#             BATCH_LAYERS: patterns, architecture, ddd, smells, quality, diagrams).
# The hot/batch activities hard-code their layer set and do NOT take a
# ``layers`` arg, so the dispatched args shape differs from "full".
_ANALYSIS_ACTIVITY_BY_MODE = {
    "full": "run_full_analysis",
    "hot": "run_hot_analysis",
    "batch": "run_batch_analysis",
}
# Per-mode (start_to_close, heartbeat) timeouts. ``start_to_close`` stays
# generous (full/batch first-runs over a whole tree can take a long time);
# ``heartbeat`` is the hang backstop.
#
# A 30-s background heartbeat loop runs inside the activity. Until ADR-216 it
# shared the event loop with the layers, so a CPU-bound layer froze it for
# minutes and heartbeat_timeout had to tolerate that — hence 10 min, not 30 s.
# The layers now compute in a layer process of their own and the loop keeps
# beating through them; 10 min stays as the hang backstop, sized against the
# store side (a large layer's batches) rather than against computation. The
# earlier 1 h value (full/batch) meant a real hang — e.g. a deadline-less gRPC
# store call against a half-open connection — was not recovered for up to an
# hour; the shared-client per-call deadline now turns such hangs into fast
# failures.
_ANALYSIS_TIMEOUTS = {
    "full": (timedelta(hours=6), timedelta(minutes=10)),
    "hot": (timedelta(hours=1), timedelta(minutes=10)),
    "batch": (timedelta(hours=6), timedelta(minutes=10)),
}

# Clone retry policy. The clone activity packs every git/forge failure into
# its result envelope (``errors-as-data``) — Temporal's per-activity
# RetryPolicy never sees a raised exception, so it cannot retry on its own.
# The workflow runs its own retry loop here, with backoff that's long enough
# to ride out short forge outages but short enough to surface persistent
# breakage to the user within ~1 minute. Backoff is between attempts, so 3
# attempts means waits at attempts 2 and 3 only.
#: What a reader of an ANALYSIS failure should do once the cause is repaired.
#: Named rather than repeated at four call sites, and passed explicitly rather
#: than defaulted in the helper: the reviewer shares that helper and needs a
#: different verb, and a default is how it would have silently inherited this one.
_ANALYSIS_RETRY_VERB = "run the analysis again"

_CLONE_MAX_ATTEMPTS = 3
_CLONE_BACKOFF_SECONDS = (5, 15)


@dataclass
class AnalyzeProjectOutput:
    """Result of the project analysis workflow."""

    project_id: str
    status: str
    layers_completed: list[str]
    errors: list[str]
    #: What the run wants its reader to know that is NOT a failure — see :class:`RebindReading`.
    #: Never decides ``status``: that is the errors' job alone.
    notices: list[str] = field(default_factory=list)


# ``failure_exception_types``: a nondeterministic replay (code deployed over
# an in-flight run without a replay guard) FAILS the run instead of retrying
# the workflow task forever. Analyses are disposable — re-triggerable (hot:
# next poll; batch: next night) and idempotent — so fail-fast beats the
# default infinite retry, which zombified runs at ~1 task/min for 4 days and
# bloated temporal_visibility in the 2026-07-08 prod incident. Long-lived
# workflows (task_lifecycle, dev_server) deliberately KEEP the default:
# infinite retry lets a worker rollback resume them, which is worth more
# than a fast failure for state that took days to build.
@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class AnalyzeProjectWorkflow:
    """Project analysis workflow (ADR-027 two-speed: full / hot / batch).

    Steps:
    1. Parse source code (parse_project) — orchestrator queue
    2. Run the analysis pipeline with per-layer persistence — analysis-worker
       queue. The activity is selected by ``input.mode``: ``run_full_analysis``
       (all layers / incremental), ``run_hot_analysis`` (HOT_LAYERS), or
       ``run_batch_analysis`` (BATCH_LAYERS). Stores results directly in
       Neo4j/Qdrant.
    3. Rebind conventions + knowledge; for full/batch embed post-pipeline from
       the merged graph (``vectorize_project``, hash-synced) — still on the
       critical path, so a completed job means graph AND vectors are stored.
    4. Publish completion event — orchestrator queue.

    Graph/vector storage happens inside the analysis activity per-layer,
    not as separate workflow steps. This avoids the Temporal 4MB payload
    limit for large projects.
    """

    @workflow.run
    async def run(self, input: AnalyzeProjectInput) -> AnalyzeProjectOutput:
        """Execute the analysis workflow."""
        errors: list[str] = []
        notices: list[str] = []
        layers_completed: list[str] = []
        # ADR-046 (M3.2): per-repo analysed heads captured by the prepare
        # step; stamped as repo batch watermarks + the job's repo_heads
        # snapshot on a COMPLETE run.
        self._prepared_heads: dict[str, str] = {}
        # ADR-203: the commit each repository stands on as the run starts, sent on the "parsing"
        # update — `{repo: {sha, subject, committed_at}}`. Separate from `_prepared_heads`, which
        # holds CLONE heads only and stamps the batch watermark (M3.2).
        self._start_commits: dict[str, dict[str, str]] = {}
        job_id = input.job_id
        # ADR-041 phase 7.3: record the tenant scope for traceability — every analysis
        # run is attributable to a company (empty = owner-less / legacy project).
        workflow.logger.info(
            "Analysis run: project=%s company=%s mode=%s",
            input.project_id, input.company_id or "<none>", input.mode,
        )
        # Sweep-initiated runs (nightly full sweep, push-poll hot) start this
        # workflow directly with no job_id — create the job row here so every
        # analysis is visible in the UI dashboard regardless of the initiator.
        # An empty return means state-service was unreachable: proceed without
        # progress reporting rather than fail the analysis.
        if not job_id:
            job_id = await workflow.execute_activity(
                create_analysis_job,
                args=[input.project_id],
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=RetryPolicy(maximum_attempts=2),
            ) or None
        # ``effective_repository_url`` is what parser/analysis-worker walk.
        # For local projects it's the input as-is; for forge projects we
        # overwrite it with the clone-activity's ``local_clone_path`` after
        # a successful clone (T2.5.d).
        effective_repository_url = input.repository_url

        try:
            # Step 0 (ADR-046, M2.2): multi-repo project-root preparation.
            # Callers that resolved ``project.repositories`` set
            # ``repos_resolved=True`` and the analysis root becomes the
            # container directory ``/clones/<project_id>`` with one
            # subdirectory (clone or local symlink) per repository.
            if input.repos_resolved:
                if not input.repos:
                    # A code-less project is valid (knowledge/chat only) —
                    # nothing to parse, complete the job with a marker layer
                    # the UI can render as an empty-state.
                    workflow.logger.info(
                        "Project %s has no repositories — completing without "
                        "analysis", input.project_id,
                    )
                    if job_id:
                        await self._update_progress(
                            job_id, "completed", "no_repositories", 1.0,
                        )
                    return AnalyzeProjectOutput(
                        project_id=input.project_id,
                        status="completed",
                        layers_completed=[],
                        errors=[],
                    )
                if job_id:
                    await self._update_progress(job_id, "running", "cloning", 0.05)
                project_root, prepare_error = await self._prepare_multi_repo_root(
                    input,
                )
                if project_root is None:
                    error_msg = prepare_error or (
                        f"Project root preparation failed for {input.project_id}"
                    )
                    errors.append(error_msg)
                    if job_id:
                        await self._update_progress(
                            job_id, "failed", "", 0.0, error_msg,
                        )
                    return AnalyzeProjectOutput(
                        project_id=input.project_id,
                        status="failed",
                        layers_completed=layers_completed,
                        errors=errors,
                    )
                effective_repository_url = project_root
            # Legacy step 0 (T2.5.d): pre-ADR-046 single-repo path, kept for
            # in-flight runs started by not-yet-migrated callers. Clones
            # forge-based projects Council-side so parser-service finds a
            # real filesystem tree under ``/clones``. Local projects skip
            # this — their ``repository_url`` already IS the on-host path.
            elif input.provider and input.provider != "local":
                if job_id:
                    await self._update_progress(job_id, "running", "cloning", 0.05)
                clone_path, clone_error = await self._clone_forge_project(input)
                if clone_path is None:
                    error_msg = clone_error or (
                        f"Clone failed for forge project {input.project_id}"
                    )
                    errors.append(error_msg)
                    if job_id:
                        await self._update_progress(
                            job_id, "failed", "", 0.0, error_msg,
                        )
                    return AnalyzeProjectOutput(
                        project_id=input.project_id,
                        status="failed",
                        layers_completed=layers_completed,
                        errors=errors,
                    )
                effective_repository_url = clone_path

            # Step 1: parse source code
            workflow.logger.info("Step 1: parsing project %s", input.project_id)
            if job_id:
                # The start commits ride the first update after the clone, so a run that stops in
                # any layer still names what it started from. One more ARGUMENT of the same
                # activity — replay compares commands, not arguments (no patch gate).
                await self._update_progress(
                    job_id, "running", "parsing", 0.1,
                    commits_json=(
                        json.dumps(self._start_commits, sort_keys=True)
                        if self._start_commits else ""
                    ),
                )

            parse_result = await workflow.execute_activity(
                parse_project,
                args=[input.project_id, effective_repository_url, input.languages],
                start_to_close_timeout=timedelta(minutes=30),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    initial_interval=timedelta(seconds=5),
                ),
            )

            if not parse_result.get("success"):
                error_msg = f"Parse error: {parse_result.get('error', 'unknown')}"
                errors.append(error_msg)
                if job_id:
                    await self._update_progress(
                        job_id, "failed", "", 0.0, error_msg
                    )
                return AnalyzeProjectOutput(
                    project_id=input.project_id,
                    status="failed",
                    layers_completed=layers_completed,
                    errors=errors,
                )

            project_path = parse_result.get("project_path", effective_repository_url)

            # Step 1.5 (ADR-040): back-fill the project's languages from the
            # cloned tree when the row has none. Forge projects are created with
            # an empty ``languages`` list and nothing else populates it, which
            # makes the external-sources step (2.8) route a C#/Java/C++ project
            # to the source-text ``cli`` scanner — which excludes exactly those
            # build-required languages, so SonarQube analyses nothing. Detecting
            # + persisting here (before step 2.8 reads the row) fixes scan-flavor
            # routing for the SAME run. Gated on an empty input so an explicit
            # operator-set language list is never overwritten; best-effort so a
            # detection/persist hiccup never fails the analysis.
            if not input.languages:
                workflow.logger.info("Step 1.5: detecting project languages")
                try:
                    await workflow.execute_activity(
                        detect_and_persist_languages,
                        args=[input.project_id, project_path],
                        start_to_close_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
                except Exception:
                    workflow.logger.warning(
                        "Language detection failed (non-critical)"
                    )

            # Step 2: run the analysis pipeline (ADR-027 mode-selected layer
            # set; stores results per-layer in Neo4j/Qdrant). Storage happens
            # inside the activity to avoid the Temporal payload limit.
            mode = input.mode or "full"
            if mode not in _ANALYSIS_ACTIVITY_BY_MODE:
                # Unknown mode is a programming error at a call site, not user
                # input — fail loud and non-retryable rather than silently
                # falling back to a full pipeline.
                raise ApplicationError(
                    f"Unknown analysis mode {mode!r} "
                    f"(expected one of {sorted(_ANALYSIS_ACTIVITY_BY_MODE)})",
                    non_retryable=True,
                )
            activity_name = _ANALYSIS_ACTIVITY_BY_MODE[mode]
            start_to_close, heartbeat = _ANALYSIS_TIMEOUTS[mode]
            workflow.logger.info(
                "Step 2: running %s analysis (%s) with per-layer storage",
                mode, activity_name,
            )
            if job_id:
                await self._update_progress(job_id, "running", "analyzing", 0.2)

            # Heavy modes (full/batch) embed POST-pipeline in one merged-graph
            # pass (Step 3): the analysis activity stores only the graph, and
            # ``vectorize_project`` then embeds each entity once from its merged
            # Neo4j node. The pass stays ON the critical path — the job is
            # ``completed`` only after it — so a completed job means both graph
            # and vectors are in place. The content-hash sync keeps re-runs
            # cheap: only a first run / large drift pays the full embedding
            # cost. Hot runs embed inline — their delta is sub-second and a
            # separate pass would only delay search visibility.
            post_pipeline_vectorize = mode in ("full", "batch")

            # One shape for all three modes (AF-205). It used to be two argument
            # lists, because hot/batch hard-code their layer set and took no
            # ``layers`` — so the wire format differed per mode, and nothing could
            # see that a SECOND caller of ``run_full_analysis`` was sending a third
            # shape. ``layers`` is simply not read by hot/batch (ADR-027).
            # Timeouts sized for the largest projects we've seen
            # (big-crm ~27 min on 6k files; full/batch can run hours).
            analysis_result = await workflow.execute_activity(
                activity_name,
                LayeredAnalysisInput(
                    project_path=project_path,
                    project_id=input.project_id,
                    languages=input.languages,
                    layers=input.layers,
                    job_id=job_id,
                    changed_files=input.changed_files,
                    vectorize=not post_pipeline_vectorize,
                ),
                task_queue=ANALYSIS_WORKER_QUEUE,
                start_to_close_timeout=start_to_close,
                retry_policy=RetryPolicy(
                    maximum_attempts=2,
                    initial_interval=timedelta(seconds=10),
                ),
                heartbeat_timeout=heartbeat,
            )
            layers_completed = analysis_result.get("layers_completed", [])
            if analysis_result.get("errors"):
                errors.extend(analysis_result["errors"])

            stats = analysis_result.get("stats", {})
            workflow.logger.info(
                "Analysis stored: nodes=%d, edges=%d, vectors=%d",
                stats.get("nodes", 0), stats.get("edges", 0), stats.get("vectors", 0),
            )

            # Steps 2.5-2.7 report as one stage, at the band boundary: every layer is done and
            # the external phase has not begun. Reported BEFORE they start, or it names the past.
            if job_id and workflow.patched(POST_ANALYSIS_PROGRESS_PATCH):
                await self._update_progress(
                    job_id, "running", "linking", _EXTERNAL_PHASE_START,
                )

            # Step 2.5: rebind conventions (non-critical — but never silent: a pass that did not
            # cover everything, or did not return, is on the job record; see `RebindReading`)
            workflow.logger.info("Step 2.5: rebinding conventions")
            try:
                rebound_conventions = await workflow.execute_activity(
                    rebind_conventions,
                    args=[input.project_id],
                    start_to_close_timeout=REBIND_ACTIVITY_BUDGET,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
                reading = read_rebind(
                    "Convention", rebound_conventions,
                    "conventions_processed", "conventions_available", "conventions",
                )
                errors.extend(reading.errors)
                notices.extend(reading.notices)
            except Exception as exc:
                if _is_cancellation(exc):
                    raise
                reason = activity_reason(exc)
                workflow.logger.warning("Convention rebinding failed, non-critical: %s", reason)
                errors.append(
                    f"Convention rebind failed: {reason} — every convention keeps the bindings "
                    "the previous pass left",
                )

            # Step 2.6: rebind knowledge entries (non-critical)
            workflow.logger.info("Step 2.6: rebinding knowledge entries")
            try:
                rebound = await workflow.execute_activity(
                    rebind_knowledge,
                    args=[input.project_id],
                    start_to_close_timeout=REBIND_ACTIVITY_BUDGET,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
                # The activity's answer is read, not discarded. It carries how much of the base
                # the pass actually covered, and that figure is the only thing that would have
                # revealed a rebind reaching 8 % of the entries — which it did, silently,
                # through 1 440 completed analyses.
                if isinstance(rebound, dict):
                    workflow.logger.info(
                        "Step 2.6 covered %s of %s knowledge entries",
                        rebound.get("entries_processed"),
                        rebound.get("entries_available"),
                    )
                reading = read_rebind(
                    "Knowledge", rebound, "entries_processed", "entries_available", "entries",
                )
                errors.extend(reading.errors)
                notices.extend(reading.notices)
            except Exception as exc:
                if _is_cancellation(exc):
                    raise
                # The cause, never just the degradation. A bare "(non-critical)" is
                # indistinguishable between a timeout, an unreachable graph-service and a bad
                # payload, and an operator reading it at 3am has nowhere to go next.
                reason = activity_reason(exc)
                workflow.logger.warning("Knowledge rebinding failed, non-critical: %s", reason)
                errors.append(
                    f"Knowledge rebind failed: {reason} — every entry keeps the bindings the "
                    "previous pass left",
                )

            # There is no Step 2.6a. One existed for a few hours on 2026-08-23 — a pass that
            # gave anchors back to seeded entries that had none — and it was removed after
            # session 0d measured what it would actually reach:
            #
            #   anchorless live entries        497
            #     provenance_source='seed'     389   <- the pass's target
            #       ALSO provisional           389   <- every one of them
            #     would deliver once anchored  107   <- and none of these is a seed
            #
            # `delivery_visibility_filter` excludes an entry on the PRESENCE of
            # `provisional_until`, not on its expiry, and nothing removes that stamp. So the
            # pass would have anchored 388 entries, logged a repair, and left the delivered
            # set unchanged — while the 107 that anchoring would actually reach carry no merge
            # commit for `git show` to answer about, and yield an inferred anchor in 15 cases
            # out of 107 (measured on their full bodies).
            #
            # It was justified in its own docstring by "380 of the 500 are recoverable this
            # way" — a number session 0d had already retracted. The retraction did not travel
            # with the citation, which is why this note stays here rather than in a commit
            # message.
            #
            # And the trap for whoever reads this next: NEITHER HALF WORKS ALONE. Measured on
            # the live graph — provisional entries that DO have anchors: **zero**, out of
            # 1 805 live entries.
            #
            #   provisional + anchorless   390        provisional + anchored     0
            #   live + anchorless          107        live + anchored        1 308
            #
            # So clearing the stamp on its own leaves 390 entries bound to no file and
            # therefore delivered nowhere, exactly as anchoring on its own left them filtered
            # out. The removed pass did one half and returned zero; the obvious "fix" —
            # dropping `provisional_until` — is the other half and returns zero too.
            #
            # If both are ever done, the delivery budget is NOT the obstacle, which reverses
            # the first objection raised here: these entries are short. Median body 491 B
            # against 3 429 B for entries delivered today, and 368 of the 390 fit the 8 000 B
            # budget whole, where only 2 of a typical live selection do.
            #
            # The open question is therefore one question, not two: should a machine draft
            # from merge history ever stop being provisional? That is a product decision, and
            # both halves follow from it.

            # Step 2.6b (ADR-061 B1.5), RETIRED by ADR-107 — kept only so histories
            # recorded before the retirement replay against their own sequence.
            #
            # It mirrored the repositories' branches into the graph inline. Step 2.6d, three
            # steps below, starts the sweep workflow, which runs the SAME activity — so every
            # analysis wrote the branch graph twice, and either write could land on top of the
            # hourly schedule's. On the largest repository in production neither finished
            # inside its budget, and two writers made "the sweep is slow" indistinguishable
            # from "the sweep is fighting itself".
            #
            # The one piece of judgement this step carried — send only repositories the graph
            # can address (ADR-046) — is not lost: the sweep's own `resolve_repos_to_sync`
            # reads the same `repositories` rows and filters on `r.id`. It asks the authority
            # where this re-derived the answer from the analysis input.
            if (
                input.repos_resolved
                and workflow.patched(BRANCH_SYNC_PATCH)
                and not workflow.patched(INLINE_BRANCH_SWEEP_RETIRED_PATCH)
            ):
                workflow.logger.info("Step 2.6b: syncing the branch graph")
                try:
                    await workflow.execute_activity(
                        sync_project_branches,
                        args=[
                            input.project_id,
                            [
                                RepoToSync(
                                    name=r.name,
                                    repo_id=r.repository_id,
                                    default_branch=r.branch,
                                    provider=r.provider,
                                    provider_repo_id=r.provider_repo_id,
                                )
                                for r in input.repos
                                if r.repository_id
                            ],
                            None,
                            input.clone_user_id,
                        ],
                        start_to_close_timeout=SWEEP_TIMEOUT,
                        retry_policy=RetryPolicy(maximum_attempts=1),
                    )
                except Exception:
                    workflow.logger.warning(
                        "Branch graph sync failed (non-critical)",
                    )

            # Step 2.6c (AM-9.2, ADR-064): record what the architecture looks
            # like now, so "how did it look in June" has an answer later.
            #
            # ``full_scope`` is the whole safety question and is derived, never
            # defaulted: only a run given no changed-file list looked at
            # everything and may therefore conclude that an edge it did not see
            # is GONE. An incremental run saw a handful of files; letting it
            # retire what it did not look at would stamp `valid_until` on live
            # edges — a silent lie about history. Observing is always safe, so a
            # partial run still records what appeared and changed.
            if workflow.patched(EDGE_VERSIONING_PATCH):
                workflow.logger.info("Step 2.6c: versioning architecture edges")
                try:
                    await workflow.execute_activity(
                        version_project_edges,
                        args=[input.project_id, not input.changed_files],
                        start_to_close_timeout=timedelta(minutes=10),
                        retry_policy=RetryPolicy(maximum_attempts=1),
                    )
                except Exception:
                    workflow.logger.warning(
                        "Edge versioning failed (non-critical)",
                    )

            # Step 2.6d (audit AF-63/AF-66): ask for the branch overlays this run just
            # invalidated to be rebuilt.
            #
            # This analysis moved the BASE line, and an overlay is a branch's difference from
            # that base — so every branch overlay in this project is now measured against a
            # commit that is no longer the base. Until AF-66 that was invisible (staleness
            # compared the branch only), and until this step the correction waited for a human
            # to press a button on the branches screen.
            #
            # Started and ABANDONED rather than awaited. A first overlay pass is a full analysis
            # of a branch tree, and a project with twenty stale branches would otherwise extend
            # this analysis by twenty analyses — turning a correctness fix into a wall-clock
            # regression for the person waiting on THIS run. The child's id is deterministic, so
            # a sweep already in flight absorbs the request instead of racing it, and what the
            # child may do in one pass is bounded in graph-service.
            if input.repos_resolved and workflow.patched(BRANCH_OVERLAY_REFRESH_PATCH):
                workflow.logger.info("Step 2.6d: requesting a branch overlay refresh")
                try:
                    await workflow.start_child_workflow(
                        SyncBranchesWorkflow.run,
                        SyncBranchesInput(
                            project_id=input.project_id,
                            user_id=input.clone_user_id,
                            # Named so the journal — and the branches screen reading it —
                            # can tell an analysis-driven refresh from the schedule and from
                            # a human's click (audit AF-204).
                            trigger=TRIGGER_ANALYSIS,
                        ),
                        id=branch_sync_workflow_id(input.project_id),
                        task_queue=workflow.info().task_queue,
                        parent_close_policy=ParentClosePolicy.ABANDON,
                        id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                    )
                except WorkflowAlreadyStartedError:
                    # A sweep is already running for this project; it will pick up what this
                    # analysis invalidated. Not an error — the deterministic id doing its job.
                    workflow.logger.info(
                        "Branch overlay refresh already in flight for %s", input.project_id,
                    )
                except Exception:
                    workflow.logger.warning(
                        "Could not request a branch overlay refresh (non-critical)",
                    )

            # Step 2.7 (T11.3.b): stamp the nightly-batch dedup watermark AND the
            # "Metrics as of X" freshness timestamp, but ONLY on a COMPLETE
            # batch-layer run — "batch" mode, or "full" with no explicit layer
            # subset (``layers is None`` = every layer ran). A partial full run
            # (explicit ``layers=[subset]``, e.g. incremental L1-L3) must NOT
            # stamp: marking it batched would make the nightly dedup false-skip
            # and leave L4-L10 stale. hot never stamps. Write-after-success: a
            # failed analysis never reaches here. ``commit_sha`` is "" for git-less
            # LOCAL projects — we STILL stamp (the freshness banner reads
            # ``last_batch_at``); an empty ``last_batch_sha`` just reads as "never
            # batched" to the nightly dedup, which is correct as local projects are
            # excluded from the nightly sweep anyway.
            stamp_batch_watermark = (
                mode == "batch" or (mode == "full" and input.layers is None)
            )
            if stamp_batch_watermark:
                workflow.logger.info("Step 2.7: stamping batch watermark")
                try:
                    await workflow.execute_activity(
                        set_project_last_batch_sha,
                        args=[input.project_id, input.commit_sha or ""],
                        start_to_close_timeout=timedelta(seconds=15),
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
                except Exception:
                    workflow.logger.warning(
                        "Batch watermark stamp failed (non-critical)"
                    )
                # ADR-046 (M3.2): per-repo batch watermarks — each repo is
                # stamped with its ACTUAL analysed head from the prepare
                # step (more truthful than the polled guess). Best-effort.
                if self._prepared_heads and input.repos_resolved:
                    repo_ids = {
                        r.name: r.repository_id
                        for r in input.repos if r.repository_id
                    }
                    for repo_name, head in self._prepared_heads.items():
                        repository_id = repo_ids.get(repo_name, "")
                        if not repository_id:
                            continue
                        try:
                            await workflow.execute_activity(
                                set_repository_batch_sha,
                                args=[repository_id, head],
                                start_to_close_timeout=timedelta(seconds=15),
                                retry_policy=RetryPolicy(maximum_attempts=2),
                            )
                        except Exception:  # noqa: BLE001 — best-effort stamp
                            workflow.logger.warning(
                                "Repo batch watermark stamp failed "
                                "(non-critical) for %s",
                                repo_name,
                            )

            # Step 2.8 (ADR-040): external analysis sources — pull already-computed
            # findings from the project's enabled external analyzers and store them
            # source-scoped. Source-first + generic: the workflow asks which sources
            # are selected (global ∩ per-project opt-in) and loops, with no vendor
            # name hard-coded here. Retrospective + best-effort, so only on
            # full/batch (not the latency-sensitive hot path); an empty selection
            # (no external source configured/enabled) means the step does nothing
            # (optionality invariant).
            if mode in ("full", "batch"):
                workflow.logger.info("Step 2.8: external analysis sources")
                try:
                    selections = await workflow.execute_activity(
                        "get_enabled_external_sources",
                        # ``project_path`` lets the resolver inspect the tree to
                        # route C# to the right flavor (dotnet vs Windows dotnet-fw).
                        # The repo names come along because each repo is its OWN scan
                        # unit (ADR-046): the project's scan exclusions are relative
                        # to a REPO root, so the resolver must match them there — at
                        # the project root every path carries the repo-name prefix
                        # and the globs would silently match nothing.
                        ExternalSourceSelectionInput(
                            project_id=input.project_id,
                            project_path=project_path,
                            repo_dirs=[r.name for r in input.repos]
                            if input.repos_resolved
                            else [],
                        ),
                        task_queue=ANALYSIS_WORKER_QUEUE,
                        start_to_close_timeout=timedelta(seconds=30),
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
                except Exception:
                    workflow.logger.warning(
                        "Resolving external analysis sources failed (non-critical)"
                    )
                    selections = []

                any_scan = any(s.get("scan") == "true" for s in selections)
                if input.repos_resolved and input.repos:
                    # Scan units (ADR-046, M3.3): under repos-mode every
                    # repository scans as its OWN SonarQube project
                    # (``<base_key>-<repo_name>``) rooted at its subdirectory,
                    # and its findings import with the repo-name path prefix
                    # so they match the multi-repo graph paths. This branch
                    # can only appear in histories written by code that
                    # already has it (``repos_resolved`` inputs did not exist
                    # before ADR-046), so its command sequence needs no
                    # replay guard.
                    # Unit tuple: (path, key_suffix, path_prefix, clone_url,
                    #              provider, provider_repo_id).
                    scan_units: list[tuple[str, str, str, str, str, str]] = []
                    # Every unit of this run, by path_prefix — the store's
                    # unit-scoped cleanup prunes units outside this set (a
                    # removed repo, the legacy unit-less scheme). Args-only
                    # extension of run_external_analysis: replay-safe.
                    known_units = [repo.name for repo in input.repos]
                    for repo in input.repos:
                        is_forge = repo.provider not in ("", "local")
                        scan_units.append((
                            f"{project_path}/{repo.name}",
                            repo.name,
                            repo.name,
                            repo.canonical_url if is_forge else "",
                            repo.provider if is_forge else "",
                            repo.provider_repo_id if is_forge else "",
                        ))
                    # Progress denominator: every (source × repo) pair this
                    # step will work through, so the bar advances per repo.
                    unit_total = max(len(selections) * len(scan_units), 1)
                    unit_no = 0
                    for selection in selections:
                        base_key = selection.get("project_key", "")
                        for (
                            unit_path, key_suffix, path_prefix,
                            unit_clone_url, unit_provider,
                            unit_provider_repo_id,
                        ) in scan_units:
                            unit_no += 1
                            unit_key = f"{base_key}-{key_suffix}"
                            # Re-clone source delivery: an off-host scan
                            # worker (the Windows dotnet-fw VM) can't read
                            # /clones, so it clones the repo itself. Mint a
                            # short-lived credential per forge unit;
                            # best-effort — on failure the worker tries an
                            # anonymous clone (works for public repos).
                            clone_username = clone_token = ""
                            clone_branch = clone_commit = ""
                            if any_scan and unit_clone_url:
                                clone_branch = input.default_branch or "main"
                                # The commit the GRAPH was built from — what
                                # prepare_project_root checked out for this
                                # repository — so the scan and the graph describe
                                # one tree. `input.commit_sha` is what the trigger
                                # saw earlier, of ONE repository; the branch may
                                # have moved since, and in a multi-repo project it
                                # names nothing in the others. Args only, so the
                                # command sequence (and replay) is untouched.
                                clone_commit = (
                                    self._prepared_heads.get(path_prefix)
                                    or input.commit_sha or ""
                                )
                                try:
                                    scan_creds = await workflow.execute_activity(
                                        get_forge_push_credential,
                                        args=[
                                            input.clone_user_id,
                                            unit_provider,
                                            unit_provider_repo_id,
                                            unit_clone_url,
                                        ],
                                        start_to_close_timeout=timedelta(
                                            seconds=30,
                                        ),
                                        retry_policy=RetryPolicy(
                                            maximum_attempts=2,
                                        ),
                                    )
                                    clone_username = scan_creds.username
                                    clone_token = scan_creds.token
                                except Exception:
                                    workflow.logger.warning(
                                        "Minting scan clone credential "
                                        "failed (non-critical) — worker will "
                                        "try an anonymous clone"
                                    )
                            errors.extend(await self._scan_and_pull_source(
                                input, selection, unit_key, unit_path,
                                path_prefix, unit_clone_url, clone_branch,
                                clone_commit, clone_username, clone_token,
                                known_units, job_id or "", unit_no, unit_total,
                            ))
                else:
                    # Legacy single-repo path — REPLAY-PINNED (do not
                    # reorder): in-flight runs started by pre-ADR-046 code
                    # recorded this exact command sequence — ONE credential
                    # mint BEFORE the selections loop, then scan → pull per
                    # selection. Moving the mint into the loop (as the
                    # repos branch above does per unit) would shift the
                    # command slots and nondeterminism-break their replay
                    # on the next deploy (the 2026-07-08 zombie-workflow
                    # incident class). Safe to restructure only when no
                    # pre-ADR-046 history can still be in flight.
                    clone_repo_url = clone_branch = clone_commit = ""
                    clone_username = clone_token = ""
                    if (
                        any_scan
                        and input.provider
                        and input.provider != "local"
                    ):
                        clone_repo_url = input.canonical_url
                        clone_branch = input.default_branch or "main"
                        clone_commit = input.commit_sha or ""
                        try:
                            scan_creds = await workflow.execute_activity(
                                get_forge_push_credential,
                                args=[
                                    input.clone_user_id,
                                    input.provider,
                                    input.provider_project_id,
                                    input.canonical_url,
                                ],
                                start_to_close_timeout=timedelta(seconds=30),
                                retry_policy=RetryPolicy(maximum_attempts=2),
                            )
                            clone_username = scan_creds.username
                            clone_token = scan_creds.token
                        except Exception:
                            workflow.logger.warning(
                                "Minting scan clone credential failed "
                                "(non-critical) — worker will try an "
                                "anonymous clone"
                            )
                    for unit_no, selection in enumerate(selections, start=1):
                        errors.extend(await self._scan_and_pull_source(
                            input, selection,
                            selection.get("project_key", ""), project_path,
                            "", clone_repo_url, clone_branch, clone_commit,
                            clone_username, clone_token, [""],
                            job_id or "", unit_no, max(len(selections), 1),
                        ))

            # Step 3: post-pipeline embedding (full/batch). ON the critical
            # path so ``completed`` guarantees the vectors are in Qdrant. The
            # work is idempotent (content-hash sync skips unchanged entities),
            # so the activity's retry policy is duplicate-safe. A failure does
            # NOT fail the run — the graph is intact and the next run's hash
            # sync backfills — but it is surfaced: the run finishes as
            # ``completed_with_errors`` and the job carries the error message,
            # instead of a silent log warning.
            if post_pipeline_vectorize:
                workflow.logger.info("Step 3: vectorization")
                if job_id:
                    await self._update_progress(job_id, "running", "vectorizing", 0.9)
                try:
                    await workflow.execute_activity(
                        "vectorize_project",
                        # One VERSIONED payload, not a bare id (AF-254).
                        args=[VectorizeProjectInput(project_id=input.project_id)],
                        task_queue=ANALYSIS_WORKER_QUEUE,
                        start_to_close_timeout=timedelta(hours=2),
                        heartbeat_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
                    await workflow.execute_activity(
                        publish_event,
                        args=[input.project_id, "vectors_ready", []],
                        start_to_close_timeout=timedelta(seconds=30),
                    )
                except (CancelledError, ActivityError) as exc:
                    # A cancellation must keep propagating to the outer
                    # handler; only genuine activity failures are absorbed.
                    if isinstance(exc, CancelledError) or isinstance(
                        exc.__cause__, CancelledError
                    ):
                        raise
                    error_msg = f"Vectorization failed: {human_reason(exc)}"
                    workflow.logger.error(
                        "Vectorization failed for project %s: %r",
                        input.project_id, exc,
                    )
                    errors.append(error_msg)
            errors.extend(await record_what_the_analysis_described(input, self._start_commits))

            # Step 4: publish completion event
            status = "completed" if not errors else "completed_with_errors"
            workflow.logger.info("Step 4: publishing event (status=%s)", status)

            if job_id:
                await self._update_progress(
                    job_id, "completed", "", 1.0, "; ".join(errors),
                    repo_heads_json=(
                        json.dumps(self._prepared_heads, sort_keys=True)
                        if self._prepared_heads else ""
                    ),
                    notices=notices,
                )

            await workflow.execute_activity(
                publish_event,
                args=[input.project_id, status, errors],
                start_to_close_timeout=timedelta(seconds=30),
            )

            return AnalyzeProjectOutput(
                project_id=input.project_id,
                status=status,
                layers_completed=layers_completed,
                errors=errors,
                notices=notices,
            )

        except (CancelledError, ActivityError) as exc:
            # ActivityError wraps CancelledError when an activity is cancelled
            is_cancel = isinstance(exc, CancelledError) or isinstance(
                exc.__cause__, CancelledError
            )
            if is_cancel:
                workflow.logger.info(
                    "Workflow cancelled: project=%s, job=%s",
                    input.project_id, job_id,
                )
                # Status already set to CANCELLED by the cancel endpoint
                raise

            # Non-cancellation ActivityError — treat as failure.
            # ``str(exc)`` on an ActivityError is Temporal's own "Activity task
            # failed", which tells the person reading the analysis page nothing.
            # The activity's own message lives on the cause.
            if job_id:
                try:
                    await self._update_progress(
                        job_id, "failed", "", 0.0, human_reason(exc),
                    )
                except Exception:
                    workflow.logger.warning("Could not update job status on failure")
            raise

        except Exception as exc:
            if job_id:
                try:
                    await self._update_progress(
                        job_id, "failed", "", 0.0, human_reason(exc),
                    )
                except Exception:
                    workflow.logger.warning("Could not update job status on failure")
            raise

    async def _update_progress(
        self,
        job_id: str,
        status: str,
        current_layer: str,
        progress: float,
        error_message: str = "",
        repo_heads_json: str = "",
        notices: list[str] | None = None,
        commits_json: str = "",
    ) -> None:
        """Helper to update job progress via activity.

        ``notices``: ``None`` leaves the job's notices alone (every running update); a list
        replaces them (the final one). It travels as one more ARGUMENT of the same activity, which
        the nondeterminism check does not compare (convention on replay determinism, rule 5) — no
        patch gate.
        """
        await workflow.execute_activity(
            update_job_progress,
            args=[job_id, status, current_layer, progress, error_message,
                  repo_heads_json, None if notices is None else list(notices), commits_json],
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(maximum_attempts=2),
        )

    async def _report_external_progress(
        self, job_id: str, phase: str, unit_no: int, unit_total: int, *,
        half: float = 0.0,
    ) -> None:
        """Report where Step 2.8 is, as a fraction of its own progress band.

        ``unit_no``/``unit_total`` count the (source × scan unit) pairs of this
        run, so a 26-repo project advances 26 times instead of appearing hung;
        ``half`` splits each unit between its scan and its pull.

        Gated by :data:`EXTERNAL_PHASE_PROGRESS_PATCH` — these are extra
        commands inside a replay-pinned sequence (ADR-047 rule 1). A job-less
        run reports nothing, exactly as before.
        """
        if not job_id or not workflow.patched(EXTERNAL_PHASE_PROGRESS_PATCH):
            return
        span = _EXTERNAL_PHASE_END - _EXTERNAL_PHASE_START
        done = (unit_no - 1 + half) / max(unit_total, 1)
        await self._update_progress(
            job_id, "running", phase, _EXTERNAL_PHASE_START + span * min(done, 1.0),
        )

    async def _check_scan_worker(self, route: ScanRoute) -> None:
        """Fail fast, and legibly, when the route's worker is absent or out of date.

        A worker deployed apart from the stack can lag the orchestrator by any amount; asking
        first costs one cheap activity and turns an arity error deep in a build into a sentence.
        Three shapes fail three ways — a worker too old to have the probe (Temporal fails the
        task against it), one that answers a contract version below the route's, and no worker
        at all (the pickup bound of :func:`execute_out_of_band_activity`). All raise
        :class:`ApplicationError` naming the queue and the route's own remedy; the caller folds it
        into the run's errors like any other external-source failure.
        """
        try:
            answer: ScanWorkerAnswer = await execute_out_of_band_activity(
                route.probe_activity,
                task_queue=route.queue,
                remedy=route.remedy,
                # Dispatch is by NAME, so the SDK has no return type to decode into.
                result_type=ScanWorkerAnswer,
                start_to_close_timeout=timedelta(seconds=30),
                # The worker either answers or it does not; retrying only delays the verdict.
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        except Exception as exc:
            if _is_cancellation(exc):
                raise
            raise _probe_failure(route, exc) from exc
        if answer.contract_version < route.contract_version:
            raise ApplicationError(
                f"scan worker on queue '{route.queue}' speaks scan contract "
                f"v{answer.contract_version}, this release sends "
                f"v{route.contract_version} — it would ignore part of every "
                f"request. {route.remedy.out_of_date}",
                non_retryable=True,
            )

    async def _run_scan(self, job: ScanUnitInput, route: ScanRoute) -> None:
        """Dispatch one scan to its flavor's worker queue.

        No retry: a scan drives a full build and can run for tens of minutes, so a
        blind re-attempt doubles the cost of an already-doomed run. Recovery is
        deliberate instead — see the C#-build degradation in
        :meth:`_scan_and_pull_source`.

        Bounded for pickup even though the pre-flight has just answered: a probe
        proves a worker was polling a moment ago, not that it still is, and a box
        that dies in between would leave this queued with nothing to stop it. The
        bound cannot misfire on a legitimately busy worker — scan-service takes
        the SDK's default activity concurrency, so a worker running a scan still
        picks the next task up at once.
        """
        if route.probe_activity and workflow.patched(SCAN_WORKER_PREFLIGHT_PATCH):
            await self._check_scan_worker(route)
        await execute_out_of_band_activity(
            route.activity,
            job,
            task_queue=route.queue,
            remedy=route.remedy,
            start_to_close_timeout=timedelta(minutes=30), heartbeat_timeout=route.heartbeat_timeout,
            retry_policy=RetryPolicy(maximum_attempts=1),
        )

    async def _scan_and_pull_source(
        self,
        input: AnalyzeProjectInput,
        selection: dict[str, str],
        unit_key: str,
        unit_path: str,
        path_prefix: str,
        clone_url: str,
        clone_branch: str,
        clone_commit: str,
        clone_username: str,
        clone_token: str,
        known_units: list[str],
        job_id: str = "",
        unit_no: int = 1,
        unit_total: int = 1,
    ) -> list[str]:
        """Step 2.8 unit of work: optional scan, then findings pull.

        Command sequence (scan → pull) is REPLAY-PINNED — both the legacy
        and the repos-mode branch schedule exactly these activities in this
        order per selection/unit; do not insert commands between them.
        Collecting the failures into a returned list adds no command, so it
        is replay-safe. The progress reports interleaved below DO add
        commands, which is why each one is gated by
        :data:`EXTERNAL_PHASE_PROGRESS_PATCH` (ADR-047 rule 1).

        Self-hosted source (scan_self): run the scan-service to FEED the
        instance before the pull (§6.7). Routed by flavor (cli / dotnet).
        Best-effort + no retry (a scan/build is expensive): on failure we
        still attempt the pull (it may read a prior analysis).

        A failed C# BUILD is the one failure that DEGRADES instead of dying:
        Roslyn needs a compiled project, so a broken build submits nothing at
        all and the whole repository loses its findings — Python and TypeScript
        included, though neither needed the build. We re-run the unit on the
        ``cli`` (source-text) queue, which excludes C# and keeps every other
        language's findings. The build failure is still reported, so the run
        ends ``completed_with_errors``: degraded, never silent.

        Returns one operator-readable error per failed step. A failure here
        does NOT fail the run — the native graph is intact — but it is no
        longer swallowed into a log line: the caller folds these into the
        workflow's ``errors``, which finishes the run as
        ``completed_with_errors`` and persists the reason on the job. A dead
        SonarQube used to produce a GREEN run with zero findings and no
        explanation (the 2026-07-11 incident).
        """
        errors: list[str] = []
        source_id = selection.get("source_id", "")
        if selection.get("scan") == "true":
            scan_job = ScanUnitInput(
                project_id=input.project_id,
                source_id=source_id,
                project_key=unit_key,
                project_path=unit_path,
                language=selection.get("language", ""),
                build_command=selection.get("build_command", ""),
                repo_url=clone_url,
                branch=clone_branch,
                commit=clone_commit,
                clone_username=clone_username,
                clone_token=clone_token,
                scan_exclusions=selection.get("scan_exclusions", ""),
            )
            await self._report_external_progress(
                job_id, "scanning", unit_no, unit_total,
            )
            errors.extend(await self._scan_unit(selection, scan_job))
        await self._report_external_progress(
            job_id, "findings", unit_no, unit_total, half=0.5,
        )
        try:
            await workflow.execute_activity(
                "run_external_analysis",
                # ``unit_key`` is what the SCANNER calls the project; the field is
                # named for the scanner rather than for this local (AF-205 — a
                # positional list let the two names disagree in silence).
                ExternalAnalysisInput(
                    project_id=input.project_id,
                    source_id=source_id,
                    project_key=unit_key,
                    path_prefix=path_prefix,
                    known_units=known_units,
                ),
                task_queue=ANALYSIS_WORKER_QUEUE,
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
        except Exception as exc:
            if _is_cancellation(exc):
                raise
            reason = activity_reason(exc)
            workflow.logger.error(
                "External source %s (%s) failed: %s", source_id, unit_key, reason,
            )
            errors.append(
                f"Findings pull of {unit_key} from {source_id} failed: {reason}")
        return errors

    async def _scan_unit(
        self, selection: dict[str, str], scan_job: ScanUnitInput,
    ) -> list[str]:
        """Scan one unit on the route its source named; the failures, worded for the job record.

        The route's fallback is the one failure that DEGRADES instead of dying: a broken .NET
        build submits nothing at all, and the whole repository would lose its findings — the
        languages that needed no build included. :meth:`_after_failed_scan` re-runs the unit on the
        fallback and still reports the first failure, so the run is degraded, never silent.
        """
        unit = scan_job.project_key
        try:
            route = scan_route(selection)
        except ValueError as exc:
            return [f"Scan of {unit} via {scan_job.source_id} failed: {exc}"]
        job = replace(scan_job, contract_version=route.contract_version)
        workflow.logger.info(
            "Step 2.8: scanning %s via %s (key=%s)", job.source_id, route.queue, unit)
        try:
            await self._run_scan(job, route)
        except Exception as exc:
            if _is_cancellation(exc):
                raise
            return await self._after_failed_scan(job, route, exc)
        return []

    async def _after_failed_scan(
        self, job: ScanUnitInput, route: ScanRoute, exc: BaseException,
    ) -> list[str]:
        """The record of a failed scan, after re-running it on the route's fallback if it degrades."""
        unit, reason = job.project_key, activity_reason(exc)
        fallback = route.fallback
        if fallback is None or not (
            _failed_with(exc, route.degrade_on)
            # Gates the EXTRA command against a worker-first rollout.
            and workflow.patched(CSHARP_BUILD_DEGRADATION_PATCH)
        ):
            workflow.logger.error(
                "Scan for %s (%s) failed: %s; pulling anyway", job.source_id, unit, reason)
            return [f"Scan of {unit} via {job.source_id} failed: {reason}"]
        workflow.logger.error(
            "Scan for %s (%s) failed with %s: %s; re-running on %s",
            job.source_id, unit, route.degrade_on, reason, fallback.queue,
        )
        try:
            await self._run_scan(replace(job, contract_version=fallback.contract_version), fallback)
        except Exception as fallback_exc:
            if _is_cancellation(fallback_exc):
                raise
            return [
                f"Scan of {unit} via {job.source_id} failed: {reason}",
                f"The fallback scan of {unit} failed too: {activity_reason(fallback_exc)}",
            ]
        return [f"{route.degraded_note.replace('{unit}', unit)} Error: {reason}"]

    async def _prepare_multi_repo_root(
        self, input: AnalyzeProjectInput,
    ) -> tuple[str | None, str]:
        """ADR-046 step 0: materialise the multi-repo project root.

        Mints per-repo forge credentials (owner token with requester
        fallback — same model as the legacy clone step), then runs the
        ``prepare_project_root`` activity. Errors-as-data: the activity's
        ``error`` aggregates per-repo failures; ANY failure aborts the run
        (a partial root would violate the purge invariant). The workflow
        retries transient failures with the same backoff schedule as the
        legacy clone loop, re-minting credentials on each attempt.

        Returns ``(project_root, "")`` on success and ``(None, message)`` on
        failure — the message is what the user reads on the analysis page, so
        it must name the real cause. A swallowed credential failure is exactly
        how an outage came to read as "could not read Username" (2026-07-23).
        """
        result = None
        cred_error = ""
        for attempt in range(1, _CLONE_MAX_ATTEMPTS + 1):
            specs: list[RepoToPrepare] = []
            # Reset per attempt: credentials are re-minted every time, so a
            # failure from a previous attempt must not colour this one's report.
            cred_error = ""
            # ONE credential mint per provider per attempt (ADR-046, M5.4
            # live finding): GitLab push credentials are USER-scoped and
            # minted via ``grant_type=refresh_token`` — the rotation
            # REVOKES the previous access token, so a per-repo mint loop
            # invalidates repo #1's token before its clone runs. Cache the
            # mint by provider and reuse it across the project's repos.
            minted_by_provider: dict[str, tuple[str, str]] = {}
            for repo in input.repos:
                username, token = "", ""
                if repo.provider not in ("", "local"):
                    cached = minted_by_provider.get(repo.provider)
                    if cached is not None:
                        username, token = cached
                        specs.append(RepoToPrepare(
                            name=repo.name,
                            provider=repo.provider,
                            canonical_url=repo.canonical_url,
                            branch=repo.branch or "main",
                            local_path=repo.local_path,
                            git_username=username,
                            git_token=token,
                            provider_repo_id=repo.provider_repo_id,
                        ))
                        continue
                    creds = await workflow.execute_activity(
                        get_forge_push_credential,
                        args=[
                            input.clone_user_id,
                            repo.provider,
                            repo.provider_repo_id,
                            repo.canonical_url,
                        ],
                        start_to_close_timeout=timedelta(seconds=30),
                        retry_policy=RetryPolicy(maximum_attempts=2),
                    )
                    if creds.error and input.fallback_clone_user_id:
                        fallback = await workflow.execute_activity(
                            get_forge_push_credential,
                            args=[
                                # THE call the instance check exists for: a
                                # fallback user may sit on a different GitLab,
                                # and a token minted there would look valid and
                                # fail against this repo as an opaque auth error.
                                input.fallback_clone_user_id,
                                repo.provider,
                                repo.provider_repo_id,
                                repo.canonical_url,
                            ],
                            start_to_close_timeout=timedelta(seconds=30),
                            retry_policy=RetryPolicy(maximum_attempts=2),
                        )
                        if not fallback.error:
                            creds = fallback
                    if creds.error:
                        # Remember the cause. The run still proceeds anonymously
                        # — that is the whole point for public repos — but if
                        # the git step then fails, THIS is what broke, not the
                        # auth-shaped symptom git reports.
                        if not cred_error:
                            cred_error = f"{repo.name}: {creds.error}"
                        workflow.logger.warning(
                            "Cred fetch failed for repo %s of project %s "
                            "(attempt %d/%d) — retrying anonymously; a private "
                            "repo will surface this as a git auth error: %s",
                            repo.name, input.project_id, attempt,
                            _CLONE_MAX_ATTEMPTS, creds.error,
                        )
                    else:
                        username, token = creds.username, creds.token
                        minted_by_provider[repo.provider] = (username, token)
                specs.append(RepoToPrepare(
                    name=repo.name,
                    provider=repo.provider,
                    canonical_url=repo.canonical_url,
                    branch=repo.branch or "main",
                    local_path=repo.local_path,
                    git_username=username,
                    git_token=token,
                    provider_repo_id=repo.provider_repo_id,
                ))

            result = await workflow.execute_activity(
                prepare_project_root,
                args=[input.project_id, specs, input.project_name],
                start_to_close_timeout=timedelta(minutes=30),
                heartbeat_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            if not result.error:
                break
            # A transient credential failure makes the whole attempt worth
            # repeating even when the git error itself looks permanent — the
            # repo was reached anonymously, so "auth failed" says nothing about
            # whether the real credentials would work. Same rule as the legacy
            # single-repo path.
            transient = is_transient_remote_error(result.error) or (
                bool(cred_error) and is_transient_remote_error(cred_error)
            )
            if not transient or attempt == _CLONE_MAX_ATTEMPTS:
                workflow.logger.error(
                    "Project root preparation failed for %s (attempt %d/%d, "
                    "%s): %s",
                    input.project_id, attempt, _CLONE_MAX_ATTEMPTS,
                    "transient — retries exhausted" if transient
                    else "permanent — no retry",
                    result.error,
                )
                return None, clone_failure_message(
                    subject=(
                        f"Project root preparation for project "
                        f"{input.project_id}"
                    ),
                    reason=result.error,
                    credential_error=cred_error,
                    retry=_ANALYSIS_RETRY_VERB,
                )
            backoff = _CLONE_BACKOFF_SECONDS[attempt - 1]
            workflow.logger.warning(
                "Root preparation attempt %d/%d for project %s hit transient "
                "error, sleeping %ds before retry: %s",
                attempt, _CLONE_MAX_ATTEMPTS, input.project_id, backoff,
                result.error,
            )
            await workflow.sleep(timedelta(seconds=backoff))

        if result is None or result.error:
            # Defensive: the retry loop returns on every failure path above.
            return None, clone_failure_message(
                subject=f"Project root preparation for project {input.project_id}",
                reason=result.error if result else "no result from the activity",
                credential_error=cred_error,
                retry=_ANALYSIS_RETRY_VERB,
            )

        repo_ids = {r.name: r.repository_id for r in input.repos}
        for prepared in result.repos:
            if prepared.resolved_branch:
                # A repo's stored default_branch is stale (clone fell back to
                # the remote's real default) — persist the self-heal so the
                # poll sweep and UI stop pointing at a phantom branch.
                # Best-effort: a write failure never fails the analysis.
                repository_id = repo_ids.get(prepared.name, "")
                workflow.logger.info(
                    "Repo %s of project %s: self-healing default_branch -> %r",
                    prepared.name, input.project_id, prepared.resolved_branch,
                )
                if repository_id:
                    try:
                        await workflow.execute_activity(
                            update_repository_default_branch,
                            args=[repository_id, prepared.resolved_branch],
                            start_to_close_timeout=timedelta(seconds=15),
                            retry_policy=RetryPolicy(maximum_attempts=2),
                        )
                    except Exception:  # noqa: BLE001 — best-effort self-heal
                        workflow.logger.warning(
                            "Failed to persist self-healed branch for repo %s",
                            prepared.name,
                        )

        # Persist the root as the project's on-disk path (best-effort). All
        # downstream readers (parser snippet reads, MCP grep, bridge) resolve
        # source through this column; under ADR-046 it points at the
        # container directory rather than a single clone.
        try:
            await workflow.execute_activity(
                persist_local_clone_path,
                args=[input.project_id, result.project_root],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
        except Exception:  # noqa: BLE001 — best-effort, never fail the run on this
            workflow.logger.warning(
                "Persist project root failed for %s — root is on disk anyway",
                input.project_id,
            )

        self._prepared_heads = {
            r.name: r.head_sha for r in result.repos if r.head_sha
        }
        self._start_commits = {
            r.name: {
                "sha": r.commit_sha,
                "subject": r.commit_subject,
                "committed_at": r.commit_committed_at,
            }
            for r in result.repos if r.commit_sha
        }
        workflow.logger.info(
            "Project root prepared for %s: %s (%d repos)",
            input.project_id, result.project_root, len(result.repos),
        )
        return result.project_root, ""

    async def _clone_forge_project(
        self, input: AnalyzeProjectInput,
    ) -> tuple[str | None, str]:
        """T2.5.d clone-or-pull step for forge-origin projects.

        Returns ``(local_clone_path, "")`` on success and ``(None, message)``
        on failure — the message is what the caller shows the user, so it
        names the real cause rather than pointing at logs. Three
        sub-activities:

        1. ``get_forge_push_credential`` — best-effort cred fetch. A
           failure here doesn't abort the workflow: empty creds work for
           public repos and the clone activity will surface a clean
           "auth failed" error for private repos that need credentials —
           which is why a cred failure is carried into the final message,
           where it outranks git's auth-shaped symptom.
        2. ``clone_or_pull_repo`` — actual git work; idempotent re-entry
           is fetch+checkout under the hood (T2.5.c contract).
        3. ``persist_local_clone_path`` — best-effort stamp on the
           ``projects.local_clone_path`` column so subsequent runs reuse
           the same on-disk tree without re-cloning.

        Both sub-activities pack failures into their result envelope
        ("errors-as-data" — Temporal's per-activity RetryPolicy can't see
        them), so retry on transient network blips is implemented here as
        a workflow-level loop. The credential fetch is re-issued on each
        attempt because the same forge outage that broke the clone tends
        to break the cred mint too — recovering one usually recovers both.
        """
        # Default to ``main`` if the row has a blank default_branch — the
        # poll workflow uses the same defensive fallback.
        branch = input.default_branch or "main"

        clone_result = None
        last_error = ""
        for attempt in range(1, _CLONE_MAX_ATTEMPTS + 1):
            # 1. Mint short-lived push credential. Failures are non-fatal:
            #    public repos clone fine with empty creds; private repos
            #    will surface a clean "auth failed" at clone time which
            #    classifies as permanent and exits the loop.
            creds = await workflow.execute_activity(
                get_forge_push_credential,
                args=[input.clone_user_id, input.provider, input.provider_project_id],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            # Forge owner-token model: analysis clones under the project owner's
            # token. If the owner has no connected forge, fall back to the
            # requester's token (same company — set only for user-triggered runs,
            # never for sweeps, and never an admin).
            if creds.error and input.fallback_clone_user_id:
                fallback_creds = await workflow.execute_activity(
                    get_forge_push_credential,
                    args=[
                        input.fallback_clone_user_id,
                        input.provider,
                        input.provider_project_id,
                    ],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
                if not fallback_creds.error:
                    workflow.logger.info(
                        "Project %s owner has no forge token — using requester's "
                        "token for clone (same company)",
                        input.project_id,
                    )
                    creds = fallback_creds
            if creds.error:
                workflow.logger.warning(
                    "Forge cred fetch failed for project %s (attempt %d/%d) "
                    "— retrying anonymously; a private repo will surface this "
                    "as a git auth error: %s",
                    input.project_id, attempt, _CLONE_MAX_ATTEMPTS, creds.error,
                )

            # 2. Clone (or fetch+checkout if /clones/<id> already exists).
            clone_result = await workflow.execute_activity(
                clone_or_pull_repo,
                args=[
                    input.project_id,
                    input.canonical_url,
                    branch,
                    creds.username,
                    creds.token,
                ],
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(seconds=30),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
            if not clone_result.error:
                break  # success — exit retry loop

            last_error = clone_result.error
            transient = is_transient_remote_error(clone_result.error) or (
                bool(creds.error) and is_transient_remote_error(creds.error)
            )
            if not transient or attempt == _CLONE_MAX_ATTEMPTS:
                workflow.logger.error(
                    "Clone failed for project %s (attempt %d/%d, %s): %s",
                    input.project_id, attempt, _CLONE_MAX_ATTEMPTS,
                    "transient — retries exhausted" if transient else "permanent — no retry",
                    clone_result.error,
                )
                return None, clone_failure_message(
                    subject=f"Clone of project {input.project_id}",
                    reason=clone_result.error,
                    credential_error=creds.error,
                    retry=_ANALYSIS_RETRY_VERB,
                )

            backoff = _CLONE_BACKOFF_SECONDS[attempt - 1]
            workflow.logger.warning(
                "Clone attempt %d/%d for project %s hit transient error, "
                "sleeping %ds before retry: %s",
                attempt, _CLONE_MAX_ATTEMPTS, input.project_id, backoff,
                clone_result.error,
            )
            await workflow.sleep(timedelta(seconds=backoff))

        if clone_result is None or clone_result.error:
            # Should not happen — defensive guard for the retry loop logic.
            workflow.logger.error(
                "Clone retry loop exited without a result for project %s: %s",
                input.project_id, last_error,
            )
            return None, clone_failure_message(
                subject=f"Clone of project {input.project_id}",
                reason=last_error or "no result from the clone activity",
                retry=_ANALYSIS_RETRY_VERB,
            )

        # 3. Persist the path. Best-effort — if state-service is flaky
        #    or the project was deleted mid-flight, the on-disk clone is
        #    still usable for the current run; the row just won't carry
        #    the path until the next analysis (or a fixup activity).
        try:
            await workflow.execute_activity(
                persist_local_clone_path,
                args=[input.project_id, clone_result.local_clone_path],
                start_to_close_timeout=timedelta(seconds=15),
                retry_policy=RetryPolicy(maximum_attempts=2),
            )
        except Exception:  # noqa: BLE001 — best-effort, never fail the run on this
            workflow.logger.warning(
                "Persist local_clone_path failed for project %s — clone is on disk anyway",
                input.project_id,
            )

        # 4. Self-heal a stale ``default_branch``. The clone fell back to the
        #    repo's real default because the stored branch didn't exist; write
        #    it back so the poll path + UI stop using a phantom branch. Gated on
        #    a forge identity (provider_project_id) — the persist RPC needs it —
        #    and best-effort so a write failure never fails the analysis.
        if (
            clone_result.resolved_branch
            and clone_result.resolved_branch != branch
            and input.provider
            and input.provider_project_id
        ):
            try:
                await workflow.execute_activity(
                    persist_forge_identity,
                    args=[
                        input.project_id,
                        input.provider,
                        input.canonical_url,
                        input.provider_project_id,
                        clone_result.resolved_branch,
                    ],
                    start_to_close_timeout=timedelta(seconds=15),
                    retry_policy=RetryPolicy(maximum_attempts=2),
                )
                workflow.logger.info(
                    "Self-healed default_branch for project %s: %r -> %r",
                    input.project_id, branch, clone_result.resolved_branch,
                )
            except Exception:  # noqa: BLE001 — best-effort, never fail the run
                workflow.logger.warning(
                    "Failed to persist self-healed default_branch %r for "
                    "project %s — clone still succeeded",
                    clone_result.resolved_branch, input.project_id,
                )

        workflow.logger.info(
            "Clone success for project %s: path=%s head=%s",
            input.project_id,
            clone_result.local_clone_path,
            clone_result.head_sha,
        )
        return clone_result.local_clone_path, ""
