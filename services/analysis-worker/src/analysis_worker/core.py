"""Shared analysis engine for the two-speed pipeline (ADR-027).

This module is the single home for the layered-analysis machinery: per-layer
persistence, incremental scope computation, dependency pre-loading, resume
logic, and the orphan purge. The three Temporal activity entry points
(``full_analysis.run_full_analysis``, ``hot.run_hot_analysis``,
``batch.run_batch_analysis``) are thin wrappers that call
``run_layered_analysis`` with a different layer set:

- **full** — ``layers=None`` (every layer), the historical behaviour.
- **hot**  — ``HOT_LAYERS`` (structure + deps + code symbols + convention
  bindings; the layers enforcement tools depend on).
- **batch** — ``BATCH_LAYERS`` (retrospective quality: patterns, architecture,
  DDD, smells, quality, diagrams).

ADR-027 reconciliation note (see knowledge entry
``adr-027-hot-batch-layer-sets-reconciled-to-plugin-keys``):
ADR-027 describes the hot/batch split using a conceptual L1-L10 numbering that
does NOT line up with the plugin step keys (``L1_structure`` … ``L10_diagrams``)
or the analysis-layers note (``knowledge/note/edb25d2f1c0346c78e024f6d39cb4781``).
The authoritative ``LAYER_DEPENDENCIES`` graph in
``storage.py`` forces the actual assignment: the hot path's purpose — convention
bindings (``L6_conventions``) and code-element similarity embeddings — depends on
the ``Class``/``Function`` nodes produced by ``L3_metrics``, so ``L3_metrics`` must
be hot even though ADR-027's prose puts "metrics" in batch. The hot set is chosen
to be dependency-closed so it can run standalone on a freshly-created project.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ai_council_plugins.context import AffectedScope, AnalysisResult

from ai_council_proto.ai_council.state.v1 import (
    JobStatus,
    StateServiceStub,
    UpdateJobStatusRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from analysis_worker.analysed_heads import analysed_heads, stamp_analysed_heads
from analysis_worker.config import settings
from analysis_worker.project_settings import fetch_smell_exclusions
from analysis_worker.repo_paths import normalize_incremental_path
from analysis_worker.storage import (
    get_completed_layers,
    get_missing_dependencies,
    load_layer_result,
    store_layer_results,
    vectorize_project_from_graph,
)

logger = logging.getLogger(__name__)


@dataclass
class _AnalysisAccumulator:
    """Mutable accumulator for analysis statistics collected across phases."""

    total_nodes: int = 0
    total_edges: int = 0
    total_vectors: int = 0
    layers_completed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class _IncrementalScopeResult:
    """Result of incremental scope computation."""

    affected_scope: AffectedScope | None = None
    skipped_layers: set[str] = field(default_factory=set)
    content_hashes: dict[str, str] = field(default_factory=dict)


async def _update_layer_progress(
    job_id: str,
    layer_name: str,
    layer_index: int,
    total_layers: int,
) -> None:
    """Update job progress in state-service for current layer."""
    # Map layer index to progress range 0.2 - 0.65 (analysis occupies 20%-65%)
    progress = 0.2 + (layer_index / total_layers) * 0.45

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.update_job_status(
            UpdateJobStatusRequest(
                id=job_id,
                status=JobStatus.RUNNING,
                current_layer=layer_name,
                progress=progress,
            )
        )
        logger.info(
            "Layer progress: job=%s, layer=%s (%d/%d), progress=%.2f",
            job_id, layer_name, layer_index + 1, total_layers, progress,
        )
    except Exception:
        logger.warning("Failed to update layer progress for %s", layer_name)
    finally:
        await close_channel_safely(channel)

    activity.heartbeat(f"{layer_name} ({layer_index + 1}/{total_layers})")


async def _compute_incremental_scope(
    project_id: str,
    changed_files: list[str],
    static_layers: list[str] | None,
) -> _IncrementalScopeResult:
    """Compute incremental analysis scope and content-hash skips.

    Returns affected scope, layers to skip, and content hashes for layers
    that need re-computation.
    """
    from analysis_worker.scope import (
        compute_affected_scope,
        compute_layer_input_hash,
        get_layer_content_hash,
    )

    activity.heartbeat("computing incremental scope")
    affected_scope = await compute_affected_scope(project_id, changed_files)

    skipped_layers: set[str] = set()
    content_hashes: dict[str, str] = {}

    # Content-hash skip for L4, L7, L8 arch smells
    for skip_layer in ("L4_architecture", "L7_ddd"):
        if static_layers and skip_layer not in (static_layers or []):
            continue  # not in requested layers anyway
        if affected_scope.structural_change:
            continue  # must re-run on structural changes

        new_hash = await compute_layer_input_hash(project_id, skip_layer)
        stored_hash = await get_layer_content_hash(project_id, skip_layer)
        if new_hash and stored_hash and new_hash == stored_hash:
            skipped_layers.add(skip_layer)
            logger.info(
                "Skipping %s: content hash unchanged (%s...)",
                skip_layer, new_hash[:12],
            )
        else:
            content_hashes[skip_layer] = new_hash

    logger.info(
        "Incremental analysis: scope=%d files, skipping=%s",
        len(changed_files), skipped_layers or "none",
    )

    return _IncrementalScopeResult(
        affected_scope=affected_scope,
        skipped_layers=skipped_layers,
        content_hashes=content_hashes,
    )


def _determine_remaining_layers(
    static_layers: list[str] | None,
    explicit_layers: bool,
    completed: list[str],
    all_step_keys: list[str],
    *,
    is_retry: bool = False,
) -> list[str]:
    """Decide which layers still need to run given completion state.

    Returns the remaining layer list (may be empty if all are done in resume mode).

    ``is_retry=True`` means this activity invocation is a Temporal-driven
    retry (``activity.info().attempt > 1``) of a still-active workflow,
    NOT a fresh user-triggered analysis. In that case the ``static_layers
    is None`` (full pipeline) path resumes from the last persisted layer
    instead of re-running everything from L0 — otherwise a 6-hour activity
    that times out would loop forever, replaying L0–L5 every retry without
    ever touching L6+. A user-initiated full analysis (``layers=None``)
    on attempt 1 still re-runs everything (the existing semantics — useful
    for "rebuild the whole pipeline from scratch").
    """
    completed_set = set(completed)

    if explicit_layers:
        # User explicitly requested these layers — always run them
        remaining = list(static_layers)  # type: ignore[arg-type]
        logger.info(
            "Force re-run of explicitly requested layers: %s "
            "(already completed: %s)",
            remaining, [k for k in remaining if k in completed_set],
        )
        return remaining

    if static_layers is None:
        if is_retry and completed_set:
            remaining = [k for k in all_step_keys if k not in completed_set]
            logger.info(
                "Resume on retry (attempt > 1): %d layers already completed "
                "(%s), %d remaining (%s)",
                len(completed), completed,
                len(remaining), remaining,
            )
            return remaining
        # First attempt (or retry with nothing persisted yet) — full
        # re-analysis: run all layers regardless of completion. LayerMetadata
        # persists across runs; filtering them out would cause subsequent
        # full analyses to silently do nothing.
        logger.info(
            "Full re-analysis requested: running all %d layers "
            "(previously completed: %s)",
            len(all_step_keys),
            [k for k in all_step_keys if k in completed_set],
        )
        return list(all_step_keys)

    # Resume mode: only run layers not yet completed
    remaining = [k for k in static_layers if k not in completed_set]
    if remaining:
        logger.info(
            "Resuming: %d layers already completed (%s), "
            "%d remaining (%s)",
            len(completed), completed,
            len(remaining), remaining,
        )
    return remaining


async def _preload_dependency_results(
    project_id: str,
    layers_to_run: list[str],
) -> dict[str, object]:
    """Pre-load completed layer results that are dependencies of *layers_to_run*."""
    preloaded: dict[str, object] = {}
    missing = get_missing_dependencies(layers_to_run)
    for dep_key in missing:
        dep_result = await load_layer_result(project_id, dep_key)
        if dep_result:
            preloaded[dep_key] = dep_result
            logger.info(
                "Pre-loaded %s from Neo4j: %d nodes, %d edges",
                dep_key, len(dep_result.nodes), len(dep_result.edges),
            )
    if preloaded:
        logger.info(
            "Pre-loaded %d dependency layers from Neo4j: %s",
            len(preloaded), list(preloaded.keys()),
        )
    return preloaded


async def _resolve_layers_to_run(
    project_id: str,
    static_layers: list[str] | None,
    explicit_layers: bool,
    skipped_layers: set[str],
    pipeline_steps: list[tuple[str, str, str]],
    *,
    is_retry: bool = False,
    job_id: str | None = None,
) -> tuple[list[str] | None, dict[str, object]]:
    """Determine which layers to run and pre-load their dependencies.

    Returns (layers_to_run, preloaded_results). ``layers_to_run=None``
    means "all layers"; an empty list means "nothing to run".

    See ``_determine_remaining_layers`` for the role of ``is_retry``.
    """
    layers_to_run = static_layers

    # Check completion state and determine remaining layers
    if static_layers is None or static_layers:
        # A retry of a FULL pipeline resumes what THIS JOB persisted — nothing
        # else. ``LayerMetadata`` outlives the run that wrote it, so reading it
        # project-wide let a previous job's completion stand in for this one's:
        # on 2026-07-24 attempt 1 crashed at L7, attempt 2 saw "14 layers
        # completed, 0 remaining" from a run days earlier, stored nothing, and
        # the job went green with L7–L10 never executed. Job-scoped, the same
        # retry re-runs exactly what this job still owes. Without a job id
        # (job-less internal runs) the old project-wide behaviour stands: it is
        # what keeps the 2026-04-29 timeout incident fixed for them.
        resume_within_job = is_retry and static_layers is None and bool(job_id)
        scope_job_id = job_id if resume_within_job else ""
        completed = await get_completed_layers(project_id, job_id=scope_job_id or "")
        if completed:
            all_step_keys = [step[0] for step in pipeline_steps]
            remaining = _determine_remaining_layers(
                static_layers, explicit_layers, completed, all_step_keys,
                is_retry=is_retry,
            )
            if remaining:
                layers_to_run = remaining
            else:
                logger.info("All layers already completed, skipping static analysis")
                layers_to_run = []

    # Pre-load dependency results for the layers we're about to run
    preloaded: dict[str, object] = {}
    if layers_to_run:
        preloaded = await _preload_dependency_results(project_id, layers_to_run)

    # Remove content-hash-skipped layers from the run list
    if skipped_layers and layers_to_run:
        layers_to_run = [k for k in layers_to_run if k not in skipped_layers]

    return layers_to_run, preloaded


# Layers that store SURGICALLY on incremental — their in-memory result is only
# the affected-entity delta, but the graph (post-store) holds the full current
# set. Downstream aggregate layers (L9 fitness/scores, L10) must see the full set,
# so we reload it from the graph and hand it back to the runner.
_SURGICAL_DELTA_LAYERS = ("L5_patterns", "L8_smells")

#: The layer whose scores the health score compares with an external rating — stamped with the
#: commit of the tree it was computed from on its way to the store (`analysed_heads`).
_QUALITY_LAYER = "L9_quality"


async def _store_completed_layer(
    project_id: str,
    layer_key: str,
    result: object,
    acc: _AnalysisAccumulator,
    affected_scope: AffectedScope | None,
    content_hashes: dict[str, str],
    job_id: str = "",
) -> AnalysisResult | None:
    """Persist a completed layer's results and update the accumulator.

    Returns a replacement AnalysisResult when the just-stored layer was an
    incremental delta, so the runner can give downstream layers the full
    persisted set (None otherwise — keep the in-memory result).
    """
    from ai_council_plugins.context import AnalysisResult

    if not isinstance(result, AnalysisResult):
        return None

    # Determine surgical cleanup FQNs for incremental mode
    incremental = affected_scope is not None
    cleanup_fqns: set[str] | None = None
    if incremental and layer_key in _SURGICAL_DELTA_LAYERS:
        cleanup_fqns = set(
            affected_scope.affected_class_fqns
            | affected_scope.affected_function_fqns
        )

    stats = await store_layer_results(
        project_id, layer_key, result,
        incremental_cleanup_fqns=cleanup_fqns,
        content_hash=content_hashes.get(layer_key),
        job_id=job_id,
    )
    acc.total_nodes += stats.nodes_stored
    acc.total_edges += stats.edges_stored
    acc.total_vectors += stats.vectors_stored
    acc.layers_completed.append(layer_key)

    # A layer whose data graph-service REFUSED reports zeros exactly like a layer that found
    # nothing, and the workflow folds `errors` into the job's `error_message` — the only thing
    # that makes the analysis page render this run as incomplete rather than green (AF-384).
    # Same channel as `on_layer_error` uses for a crashed layer, and as vectorization uses for
    # its own failure: the run is degraded, not failed, because the layers that DID store are
    # real and usable.
    if stats.store_error:
        acc.errors.append(f"Layer {layer_key} was not stored: {stats.store_error}")

    if result.errors:
        acc.errors.extend(result.errors)
    # Per-layer plugin metadata (e.g. L1's file_fqns / module_fqns / namespace_fqns
    # maps for thousands of files) is needed *between plugins inside the runner*,
    # but it is never consumed by the orchestrator workflow. Forwarding it through
    # the Temporal activity boundary inflates the activity result past Temporal's
    # 2 MiB hard cap on large projects and fails the whole job. Keep it local.

    activity.heartbeat(
        f"stored {layer_key}: {stats.nodes_stored}n/{stats.edges_stored}e/{stats.vectors_stored}v"
    )

    # On incremental, the in-memory result is a delta; reload the FULL set from
    # the graph so aggregate consumers (L9 counts ISO scores + fitness functions
    # from the smell set, not the changed slice) don't read stale/zero counts.
    if incremental and layer_key in _SURGICAL_DELTA_LAYERS:
        return await load_layer_result(project_id, layer_key)
    return None


def _normalize_static_layers(
    layers: list[str],
    pipeline_steps: list[tuple[str, str, str]],
) -> list[str] | None:
    """Normalize display layer keys to internal keys.

    Returns ``None`` when the normalized list is empty (meaning "run all").
    """
    display_to_key = {step[1]: step[0] for step in pipeline_steps}
    all_keys = {step[0] for step in pipeline_steps}
    normalized: list[str] = []
    for name in layers:
        if name in all_keys:
            normalized.append(name)
        elif name in display_to_key:
            normalized.append(display_to_key[name])
    return normalized or None


@dataclass
class _LayerHooks:
    """What the runner calls around each static layer: progress, storing, and a crashed layer."""

    project_id: str
    project_path: str
    job_id: str | None
    scope: _IncrementalScopeResult
    acc: _AnalysisAccumulator
    current_layer_ref: list[str]

    async def start(self, layer_name: str, idx: int, total: int) -> None:
        self.current_layer_ref[0] = layer_name
        if self.job_id:
            await _update_layer_progress(self.job_id, layer_name, idx, total)

    async def complete(
        self, layer_key: str, display_name: str, result: object,
    ) -> AnalysisResult | None:
        from ai_council_plugins.context import AnalysisResult

        self.current_layer_ref[0] = f"storing {display_name}"
        if layer_key == _QUALITY_LAYER and isinstance(result, AnalysisResult):
            stamp_analysed_heads(result, await analysed_heads(self.project_path))
        return await _store_completed_layer(
            self.project_id, layer_key, result, self.acc,
            self.scope.affected_scope, self.scope.content_hashes, self.job_id or "",
        )

    async def error(self, layer_key: str, display_name: str, exc: BaseException) -> None:
        """Carry a crashed layer out as an error the USER sees.

        The workflow folds ``errors`` into ``completed_with_errors`` and
        persists them on the job, so a broken analyzer reads as "L7 failed:
        …" on the analysis page instead of a run that is either green or
        entirely dead.
        """
        self.acc.errors.append(f"Layer {display_name} failed: {exc}")


async def _run_static_layers(
    project_path: str,
    project_id: str,
    languages: list[str],
    static_layers: list[str] | None,
    layers: list[str] | None,
    job_id: str | None,
    scope_result: _IncrementalScopeResult,
    acc: _AnalysisAccumulator,
    current_layer_ref: list[str],
    pipeline_steps: list[tuple[str, str, str]],
    *,
    is_retry: bool = False,
    smell_exclusions: tuple[str, ...] = (),
) -> None:
    """Resolve layers, pre-load dependencies, and run the static analysis layers."""
    from ai_council_plugins.runner import run_analysis_async

    hooks = _LayerHooks(project_id, project_path, job_id, scope_result, acc, current_layer_ref)

    layers_to_run, preloaded = await _resolve_layers_to_run(
        project_id=project_id,
        static_layers=static_layers,
        explicit_layers=layers is not None and static_layers is not None and len(static_layers) > 0,
        skipped_layers=scope_result.skipped_layers,
        pipeline_steps=pipeline_steps,
        is_retry=is_retry,
        job_id=job_id,
    )

    if layers_to_run is None or layers_to_run:
        await run_analysis_async(
            project_path=project_path,
            project_id=project_id,
            languages=languages or None,
            layers=layers_to_run,
            on_layer_start=hooks.start,
            on_layer_complete=hooks.complete,
            preloaded_results=preloaded,  # type: ignore[arg-type]
            affected_scope=scope_result.affected_scope,
            smell_exclusions=smell_exclusions,
            on_layer_error=hooks.error,
        )


async def _purge_orphans_best_effort(
    project_id: str,
    project_path: str,
    acc: _AnalysisAccumulator,
) -> None:
    """Run the orphan purge and record a summary in the accumulator.

    Never raises — a purge failure must not block the pipeline, since
    downstream layer cleanup can still run and the next successful purge
    will catch up. The stats are attached to ``acc.metadata['purge']`` so
    operators can see what was removed.
    """
    from analysis_worker.activities.purge_orphans import purge_orphaned_file_nodes

    try:
        stats = await purge_orphaned_file_nodes(project_id, project_path)
    except Exception as exc:
        logger.warning(
            "Orphan purge failed for project %s: %s "
            "(continuing — layer cleanup will still run)",
            project_id, exc, exc_info=True,
        )
        acc.errors.append(f"purge_orphans: {exc}")
        return

    acc.metadata["purge"] = {
        "files_deleted": stats.files_deleted,
        "modules_deleted": stats.modules_deleted,
        "classes_deleted": stats.classes_deleted,
        "functions_deleted": stats.functions_deleted,
        "smells_deleted": stats.smells_deleted,
        "packages_deleted": stats.packages_deleted,
        "arch_groups_deleted": stats.arch_groups_deleted,
        "vectors_deleted": stats.vectors_deleted,
        "total": stats.total(),
    }
    if stats.total():
        logger.info(
            "Purged %d orphan nodes before analysis (project=%s)",
            stats.total(), project_id,
        )


async def _register_native_source_best_effort(project_id: str) -> None:
    """Upsert the native ``:AnalysisSource`` node so it lists with externals.

    Never raises — a registration failure must not fail the analysis; the
    findings are already stored and the next run retries (idempotent MERGE).
    """
    from analysis_worker.external_findings import store_native_source

    try:
        await store_native_source(project_id)
    except Exception as exc:
        logger.warning(
            "Native source registration failed for project %s: %s (non-critical)",
            project_id, exc,
        )


def _build_analysis_result(acc: _AnalysisAccumulator) -> dict[str, Any]:
    """Build the lightweight statistics dict returned through Temporal."""
    return {
        "layers_completed": acc.layers_completed,
        "errors": acc.errors,
        "metadata": acc.metadata,
        "stats": {
            "nodes": acc.total_nodes,
            "edges": acc.total_edges,
            "vectors": acc.total_vectors,
        },
    }


async def run_layered_analysis(
    project_path: str,
    project_id: str,
    languages: list[str],
    layers: list[str] | None = None,
    job_id: str | None = None,
    changed_files: list[str] | None = None,
    vectorize: bool = True,
) -> dict[str, Any]:
    """Run a subset of the analysis pipeline with per-layer persistence.

    ``layers=None`` runs the whole pipeline (full mode). An explicit layer
    list (e.g. ``HOT_LAYERS`` / ``BATCH_LAYERS``) force-runs exactly those
    layers and pre-loads any of their dependencies that live outside the set
    from Neo4j.

    Each layer's results are stored directly in Neo4j and Qdrant immediately
    after computation, then freed from memory. Only lightweight statistics are
    returned through Temporal. Uses MERGE/upsert — safe for retries without
    duplicates.

    Must be invoked from within a Temporal activity context (the entry-point
    wrappers in ``full_analysis``/``hot``/``batch`` provide it) — it calls
    ``activity.heartbeat`` and reads ``activity.info().attempt``.
    """
    activity.heartbeat(f"Starting analysis: {project_id}, languages={languages}")

    # ``activity.info().attempt`` is 1 on the first run and increments on
    # every Temporal-driven retry (start_to_close timeout, heartbeat
    # timeout, worker crash). Outside Temporal (unit tests calling the
    # awaited function directly) ``activity.info()`` raises — hence the
    # defensive try/except, which falls back to attempt=1.
    try:
        attempt = activity.info().attempt
    except Exception:  # noqa: BLE001 — outside Temporal context
        attempt = 1
    is_retry = attempt > 1

    logger.info(
        "run_layered_analysis: project=%s, path=%s, languages=%s, layers=%s, "
        "job=%s, changed_files=%s, attempt=%d",
        project_id, project_path, languages, layers, job_id,
        len(changed_files) if changed_files else None, attempt,
    )

    from ai_council_plugins.runner import PIPELINE_STEPS

    static_layers = _normalize_static_layers(layers, PIPELINE_STEPS) if layers is not None else None

    # Mutable ref for heartbeat loop to read current layer name
    current_layer_ref = ["initializing"]
    stop_event = asyncio.Event()

    async def heartbeat_loop() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=30.0)
            except TimeoutError:
                activity.heartbeat(f"working on {current_layer_ref[0]}")

    heartbeat_task = asyncio.create_task(heartbeat_loop())
    acc = _AnalysisAccumulator()

    try:
        # --- Self-heal: purge nodes whose file_path no longer exists ---
        # Runs unconditionally (full AND incremental) so the graph invariant
        # "every node's file_path must exist on disk" is enforced on every
        # pipeline run — not just via hooks. See activities/purge_orphans.py.
        current_layer_ref[0] = "purging orphans"
        await _purge_orphans_best_effort(project_id, project_path, acc)

        # --- Incremental scope computation ---
        scope_result = _IncrementalScopeResult()
        if changed_files:
            current_layer_ref[0] = "computing scope"
            # ADR-046 (M2.6): session-batch paths from hooks are repo-blind;
            # map them onto the multi-repo root so the scope queries match
            # the graph's prefixed paths (no-op for legacy roots).
            root = Path(project_path)
            changed_files = [
                normalize_incremental_path(root, f) for f in changed_files
            ]
            scope_result = await _compute_incremental_scope(
                project_id, changed_files, static_layers,
            )

        # --- Static analysis layers ---
        # Per-project finding suppression (ADR-035). Read once per run so the
        # layers that emit findings drop the excluded paths BEFORE storage; it
        # never changes what is parsed or what enters the graph otherwise.
        smell_exclusions = await fetch_smell_exclusions(project_id)
        if smell_exclusions:
            logger.info(
                "Project %s excludes findings under %d path pattern(s): %s",
                project_id, len(smell_exclusions), ", ".join(smell_exclusions),
            )
        await _run_static_layers(
            project_path, project_id, languages,
            static_layers, layers, job_id,
            scope_result, acc, current_layer_ref, PIPELINE_STEPS,
            is_retry=is_retry,
            smell_exclusions=smell_exclusions,
        )

        # --- Vectorize ONCE from the MERGED graph (post-pipeline) ---
        # Each entity is embedded from its full accumulated properties (every
        # layer's contribution), not per-layer fragments that overwrote each
        # other. Content-hash skip keeps this cheap: unchanged entities aren't
        # re-embedded, so repeated/partial (hot) runs only embed what actually
        # changed, and entities from layers not run this pass keep their
        # vectors. Best-effort: the graph is the source of truth — a failure
        # here just defers vectors to the next run, it never fails analysis.
        #
        # ``vectorize=False`` moves this step out of the analysis activity: the
        # orchestrator runs the ``vectorize_project`` activity as its own
        # pipeline step right after (still BEFORE the job is marked
        # ``completed`` — a completed job guarantees vectors are stored, with a
        # visible "vectorizing" phase in between). Small/hot runs keep
        # ``vectorize=True`` (inline) — their delta is sub-second, so a
        # separate step would only delay search visibility.
        if vectorize:
            current_layer_ref[0] = "vectorizing"
            try:
                acc.total_vectors += await vectorize_project_from_graph(project_id)
            except Exception:
                logger.exception(
                    "Post-pipeline vectorization failed (project=%s) — graph stored; "
                    "vectors backfill next run",
                    project_id,
                )

        # --- Register the native engine as a first-class source (ADR-040) ---
        # So ``get_analysis_sources`` lists ai-council alongside external engines
        # and the UI source selector stays generic. Idempotent + best-effort.
        current_layer_ref[0] = "registering native source"
        await _register_native_source_best_effort(project_id)

    finally:
        stop_event.set()
        await heartbeat_task

    logger.info(
        "Analysis complete: project=%s, nodes=%d, edges=%d, vectors=%d, layers=%s",
        project_id, acc.total_nodes, acc.total_edges, acc.total_vectors,
        acc.layers_completed,
    )

    return _build_analysis_result(acc)
