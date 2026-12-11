"""Async analysis runner — multi-language L1-L10 pipeline.

Language-specific layers (L1, L2, L3, Data, L6) run once per detected language,
then results are merged.  Language-agnostic layers (L5, L4, L7-L10) run once
over the combined results.

Where the pipeline computes depends on the entry point. ``run_analysis_async`` —
the one services call — runs it in a layer process of its own and streams each
layer to ``on_layer_complete``, so no layer ever holds the caller's event loop
(``ai_council_plugins.layer_process``, ADR-216). ``run_analysis`` runs the same
``_run_pipeline`` in the calling process, for tests and the CLI.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.file_discovery import (
    LANGUAGE_EXTENSIONS,
    detect_languages,
    resolve_language_extensions,
    walk_source_files,
)

from ai_council_plugins.context import (
    AffectedScope,
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.hookspecs import get_plugin_manager
from ai_council_plugins.l0_stack.detector import detect_technology_stack
from ai_council_plugins.l1_structure.filesystem import scan_filesystem
from ai_council_plugins.layer_process import (
    LayerCallbacks,
    LayerCompleteCallback,
    LayerErrorCallback,
    PipelineRequest,
    ProgressCallback,
    run_in_layer_process,
)

if TYPE_CHECKING:
    import pluggy

from ai_council_plugins.ast_fingerprint_stamp import AstFingerprintStamp
from ai_council_plugins.call_coverage_stamp import CallCoverageStamp
from ai_council_plugins.data_layer.plugin import DataLayerPlugin
from ai_council_plugins.git_coupling.common import GitCouplingPlugin
from ai_council_plugins.l1_structure.c import CStructurePlugin
from ai_council_plugins.l1_structure.cpp import CppStructurePlugin
from ai_council_plugins.l1_structure.csharp import CSharpStructurePlugin
from ai_council_plugins.l1_structure.java import JavaStructurePlugin
from ai_council_plugins.l1_structure.kotlin import KotlinStructurePlugin
from ai_council_plugins.l1_structure.php import PHPStructurePlugin
from ai_council_plugins.l1_structure.python import PythonStructurePlugin
from ai_council_plugins.l1_structure.rust import RustStructurePlugin
from ai_council_plugins.l1_structure.typescript import TypeScriptStructurePlugin
from ai_council_plugins.l2_dependencies.c import CDependencyPlugin
from ai_council_plugins.l2_dependencies.cpp import CppDependencyPlugin
from ai_council_plugins.l2_dependencies.csharp import CSharpDependencyPlugin
from ai_council_plugins.l2_dependencies.java import JavaDependencyPlugin
from ai_council_plugins.l2_dependencies.kotlin import KotlinDependencyPlugin
from ai_council_plugins.l2_dependencies.php import PHPDependencyPlugin
from ai_council_plugins.l2_dependencies.python import PythonDependencyPlugin
from ai_council_plugins.l2_dependencies.rust import RustDependencyPlugin
from ai_council_plugins.l2_dependencies.typescript import TypeScriptDependencyPlugin
from ai_council_plugins.l3_metrics.c import CMetricsPlugin
from ai_council_plugins.l3_metrics.cpp import CppMetricsPlugin
from ai_council_plugins.l3_metrics.csharp import CSharpMetricsPlugin
from ai_council_plugins.l3_metrics.java import JavaMetricsPlugin
from ai_council_plugins.l3_metrics.kotlin import KotlinMetricsPlugin
from ai_council_plugins.l3_metrics.php import PHPMetricsPlugin
from ai_council_plugins.l3_metrics.python import PythonMetricsPlugin
from ai_council_plugins.l3_metrics.rust import RustMetricsPlugin
from ai_council_plugins.l3_metrics.typescript import TypeScriptMetricsPlugin
from ai_council_plugins.l4_architecture.common import ArchitecturePatternPlugin
from ai_council_plugins.l5_patterns.common import DesignPatternPlugin
from ai_council_plugins.l6_conventions.common import ConventionPlugin
from ai_council_plugins.l7_ddd.common import DDDAnalysisPlugin
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin
from ai_council_plugins.l9_quality.common import QualityAssessmentPlugin
from ai_council_plugins.l10_diagrams.common import DiagramPlugin

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class _PipelineState:
    """Bundles mutable state and config threaded through pipeline phases."""

    pm: pluggy.PluginManager
    project_id: str
    project_path: Path
    primary_lang: Language
    active_languages: list[Language]
    files_by_lang: dict[Language, list[Path]]
    all_files: list[Path]
    results: dict[str, AnalysisResult]
    lang_result_cache: dict[tuple[str, Language], AnalysisResult]
    affected_scope: AffectedScope | None
    on_layer_start: ProgressCallback | None
    on_layer_complete: LayerCompleteCallback | None
    on_layer_error: LayerErrorCallback | None = None
    smell_exclusions: tuple[str, ...] = ()


def collect_files(
    project_path: Path,
    language: Language,
    ext_map: dict[str, list[str]] | None = None,
) -> list[Path]:
    """Collect source files for the given language, respecting .gitignore.

    ``ext_map`` is the per-project extension map from
    ``resolve_language_extensions`` (which assigns ambiguous extensions such
    as ``.h`` to a single language).  When omitted the unambiguous
    ``LANGUAGE_EXTENSIONS`` map is used.
    """
    exts = (ext_map or LANGUAGE_EXTENSIONS).get(language.value)
    if not exts:
        return []
    files: list[Path] = []
    seen: set[Path] = set()
    for ext in exts:
        for f in walk_source_files(project_path, ext):
            if f not in seen:
                seen.add(f)
                files.append(f)
    files.sort()
    return files


#: Each language's structure, dependency and metrics plugins, then the layers over every language —
#: registered in this order.
_ANALYSIS_PLUGINS: tuple[type, ...] = (
    PythonStructurePlugin, PythonDependencyPlugin, PythonMetricsPlugin,
    PHPStructurePlugin, PHPDependencyPlugin, PHPMetricsPlugin,
    TypeScriptStructurePlugin, TypeScriptDependencyPlugin, TypeScriptMetricsPlugin,
    CSharpStructurePlugin, CSharpDependencyPlugin, CSharpMetricsPlugin,
    CppStructurePlugin, CppDependencyPlugin, CppMetricsPlugin,
    CStructurePlugin, CDependencyPlugin, CMetricsPlugin,
    JavaStructurePlugin, JavaDependencyPlugin, JavaMetricsPlugin,
    KotlinStructurePlugin, KotlinDependencyPlugin, KotlinMetricsPlugin,
    RustStructurePlugin, RustDependencyPlugin, RustMetricsPlugin,
    DataLayerPlugin,
    ArchitecturePatternPlugin,
    DesignPatternPlugin,
    ConventionPlugin,
    GitCouplingPlugin,
    DDDAnalysisPlugin,
    SmellDetectionPlugin,
    QualityAssessmentPlugin,
    DiagramPlugin,
)


def create_plugin_manager() -> pluggy.PluginManager:
    """Create a pluggy PluginManager with all registered plugins."""
    pm = get_plugin_manager()
    for plugin in _ANALYSIS_PLUGINS:
        pm.register(plugin())
    # Per-node stamps belong here and nowhere else: every road that analyses code builds its plugin
    # manager with this function (full analysis, branch overlay, the hook's per-file run), so a stamp
    # registered here reaches all of them without any of them knowing it exists.
    pm.register(CallCoverageStamp())
    pm.register(AstFingerprintStamp())
    return pm


# Language-specific steps: run once per detected language, then merge.
LANGUAGE_SPECIFIC_STEPS: list[tuple[str, str, str]] = [
    ("L1_structure", "L1", "analyze_structure"),
    ("L2_dependencies", "L2", "analyze_dependencies"),
    ("L3_metrics", "L3", "compute_metrics"),
    ("data_layer", "Data", "analyze_data_layer"),
    ("L6_conventions", "L6", "check_conventions"),
]

# Language-agnostic steps: run once over merged results.
# git_coupling runs after L1/L2 and before L8 (which reads its COUPLED_WITH
# edges for the scattered_functionality smell).
LANGUAGE_AGNOSTIC_STEPS: list[tuple[str, str, str]] = [
    ("L5_patterns", "L5", "detect_design_patterns"),
    ("L4_architecture", "L4", "detect_architecture_patterns"),
    ("L7_ddd", "L7", "analyze_ddd"),
    ("git_coupling", "GitCoupling", "analyze_git_coupling"),
    ("L8_smells", "L8", "detect_smells"),
    ("L9_quality", "L9", "assess_quality"),
    ("L10_diagrams", "L10", "generate_diagrams"),
]

# Combined list preserving execution order (used for layer key resolution).
PIPELINE_STEPS: list[tuple[str, str, str]] = (
    LANGUAGE_SPECIFIC_STEPS + LANGUAGE_AGNOSTIC_STEPS
)


def _accumulate_layer_results(
    per_lang: dict[Language, AnalysisResult],
) -> tuple[list[NodeData], list[EdgeData], list[str], dict[str, object], list[Language]]:
    """Accumulate nodes, edges, errors, and metadata from per-language results."""
    all_nodes: list[NodeData] = []
    all_edges: list[EdgeData] = []
    all_errors: list[str] = []
    merged_metadata: dict[str, object] = {}
    languages: list[Language] = []

    for lang, result in per_lang.items():
        _add_nodes_of_one_language(all_nodes, result.nodes)
        all_edges.extend(result.edges)
        all_errors.extend(result.errors)
        if result.metadata:
            if len(per_lang) > 1:
                merged_metadata[lang.value] = result.metadata
            else:
                merged_metadata = dict(result.metadata)
        languages.append(lang)

    return all_nodes, all_edges, all_errors, merged_metadata, languages


def _add_nodes_of_one_language(merged: list[NodeData], nodes: list[NodeData]) -> None:
    """Append one language's nodes; a node an EARLIER language already emitted is merged into it.

    Each language's pass inventories what it walks, so one directory arrives once per language
    (ai_council, 2026-10-01: `Directory tests` eight times in one L1 result). The graph would MERGE
    them anyway, the later row's properties winning key by key, so merging here changes nothing
    stored — it keeps a write from carrying a node twice, which the sender reports as two
    entities named alike (`graph_batch`).

    What it does not do: merge rows WITHIN one language. Two rows of one key from one pass are two
    entities the plugin named alike — a defect the sender's warning and the identity gate exist to
    show, and folding them here would hide it. The first appearance keeps its place.
    """
    earlier = {(node.label, node.fqn): index for index, node in enumerate(merged)}
    folded: set[tuple[str, str]] = set()
    for node in nodes:
        key = (node.label, node.fqn)
        index = earlier.get(key)
        if index is None or key in folded:
            merged.append(node)
            continue
        folded.add(key)
        first = merged[index]
        merged[index] = NodeData(
            fqn=first.fqn, label=first.label, properties={**first.properties, **node.properties},
        )


def _merge_layer_results(
    per_lang: dict[Language, AnalysisResult],
    layer_key: str,
) -> AnalysisResult:
    """Merge per-language results for the same layer into one AnalysisResult."""
    nodes, edges, errors, metadata, languages = _accumulate_layer_results(per_lang)
    primary = languages[0] if languages else Language.PYTHON
    return AnalysisResult(
        layer=layer_key,
        language=primary,
        nodes=nodes,
        edges=edges,
        metadata=metadata,
        errors=errors,
    )


def _resolve_languages(
    raw: list[Language | str] | None,
    project_path: Path,
) -> list[Language]:
    """Convert raw language input to a list of Language enums.

    If *raw* is empty or None, auto-detect from the project directory.
    Returns an empty list when no supported language is found — callers
    must then skip the language-specific L1-L10 phase. The previous
    "default to Python" fallback masked the genuine "no source files"
    case (workflow appeared to succeed but produced nothing); the
    L0_filesystem layer still runs unconditionally so users get a
    file-inventory tree for arbitrary repos (docs-only, .txt, etc.).
    """
    if raw:
        return [Language(lang.lower()) if isinstance(lang, str) else lang for lang in raw]

    return [Language(name) for name in detect_languages(project_path)]


def _collect_files_by_language(
    project_path: Path,
    resolved_languages: list[Language],
) -> tuple[dict[Language, list[Path]], list[Path]]:
    """Collect source files grouped by language.

    Returns:
        Tuple of (files_by_lang, all_files).
    """
    files_by_lang: dict[Language, list[Path]] = {}
    all_files: list[Path] = []
    ext_map = resolve_language_extensions(project_path)
    for lang in resolved_languages:
        lang_files = collect_files(project_path, lang, ext_map)
        if lang_files:
            files_by_lang[lang] = lang_files
            all_files.extend(lang_files)
    return files_by_lang, all_files


def _split_namespaced_metadata(
    merged_result: AnalysisResult,
    lang_value_to_enum: dict[str, Language],
) -> dict[tuple[str, Language], AnalysisResult]:
    """Split a merged result with language-namespaced metadata into per-language entries."""
    cache: dict[tuple[str, Language], AnalysisResult] = {}
    if not merged_result.metadata:
        return cache
    lang_keys = [k for k in merged_result.metadata if k in lang_value_to_enum]
    for lk in lang_keys:
        lang_enum = lang_value_to_enum[lk]
        lang_meta = merged_result.metadata[lk]
        if isinstance(lang_meta, dict):
            cache[(merged_result.layer, lang_enum)] = AnalysisResult(
                layer=merged_result.layer,
                language=lang_enum,
                nodes=[
                    n for n in merged_result.nodes
                    if n.properties.get("language") == lk
                ],
                edges=merged_result.edges,
                metadata=lang_meta,
            )
    return cache


def _split_preloaded_results(
    preloaded_results: dict[str, AnalysisResult] | None,
    files_by_lang: dict[Language, list[Path]],
) -> dict[tuple[str, Language], AnalysisResult]:
    """Split merged preloaded results back into per-language entries.

    Merged results namespace metadata by language (e.g. {"php": {...}}).
    Downstream per-language plugins expect flat metadata, so we split
    the merged result back into per-language entries.
    """
    cache: dict[tuple[str, Language], AnalysisResult] = {}
    if not preloaded_results:
        return cache

    lang_value_to_enum = {lang.value: lang for lang in Language}
    for key, merged_result in preloaded_results.items():
        if not merged_result.metadata:
            continue
        namespaced = _split_namespaced_metadata(merged_result, lang_value_to_enum)
        if namespaced:
            cache.update(namespaced)
        else:
            # Single-language: metadata is flat, use as-is for all languages
            for lang in files_by_lang:
                cache[(key, lang)] = merged_result

    return cache


def _resolve_run_layers(
    layers: list[str] | None,
) -> set[str]:
    """Resolve which layer keys to run from user-provided layer filter."""
    all_keys = {step[0] for step in PIPELINE_STEPS}
    if not layers:
        return all_keys

    display_to_key = {step[1]: step[0] for step in PIPELINE_STEPS}
    normalized: set[str] = set()
    for layer in layers:
        if layer in all_keys:
            normalized.add(layer)
        elif layer in display_to_key:
            normalized.add(display_to_key[layer])
    if not normalized:
        # A non-empty filter that resolves to nothing is a caller mistake, and
        # widening it to every layer is the most expensive possible answer: a
        # full pass measured 225-236 s on a real project, so a typo would run
        # the whole pipeline instead of the one layer asked for, silently.
        #
        # `layers=[]` / `None` keep meaning "all" — that is the deliberate way
        # the orchestrator requests a full run, and it is handled above.
        msg = (
            f"none of the requested layers exist: {sorted(layers)}. "
            f"Known layers: {sorted(all_keys)}"
        )
        raise ValueError(msg)
    return normalized


async def _run_l0_stack_detection(
    project_path: Path,
    project_id: str,
    results: dict[str, AnalysisResult],
    on_layer_complete: LayerCompleteCallback | None,
) -> None:
    """Run L0 technology stack detection if not already present."""
    if "L0_stack" in results:
        return
    l0_start = time.monotonic()
    l0_result = detect_technology_stack(project_path, project_id)
    l0_elapsed = time.monotonic() - l0_start
    results["L0_stack"] = l0_result
    logger.info(
        "[%s] L0 stack detection completed in %.1fs: %d technologies",
        project_id, l0_elapsed, len(l0_result.nodes),
    )
    if on_layer_complete is not None:
        await on_layer_complete("L0_stack", "L0", l0_result)


async def _run_l0_filesystem_scan(
    project_path: Path,
    project_id: str,
    results: dict[str, AnalysisResult],
    on_layer_complete: LayerCompleteCallback | None,
) -> None:
    """Run filesystem scan if not already present."""
    if "L0_filesystem" in results:
        return
    fs_start = time.monotonic()
    fs_result = await asyncio.to_thread(
        scan_filesystem, project_id, project_path,
    )
    fs_elapsed = time.monotonic() - fs_start
    results["L0_filesystem"] = fs_result
    logger.info(
        "[%s] Filesystem scan completed in %.1fs: %d nodes, %d edges",
        project_id, fs_elapsed, len(fs_result.nodes), len(fs_result.edges),
    )
    if on_layer_complete is not None:
        await on_layer_complete("L0_filesystem", "FS", fs_result)


async def _run_l0_layers(
    project_path: Path,
    project_id: str,
    results: dict[str, AnalysisResult],
    on_layer_complete: LayerCompleteCallback | None,
) -> None:
    """Run L0 stack detection and filesystem scan if not already present."""
    await _run_l0_stack_detection(
        project_path, project_id, results, on_layer_complete,
    )
    await _run_l0_filesystem_scan(
        project_path, project_id, results, on_layer_complete,
    )


def _build_lang_previous_results(
    key: str,
    lang: Language,
    lang_result_cache: dict[tuple[str, Language], AnalysisResult],
    results: dict[str, AnalysisResult],
) -> dict[str, AnalysisResult]:
    """Build per-language previous_results for a language-specific layer.

    Uses per-language results from earlier layers so metadata stays flat
    (not namespaced by language as in the merged result).  Also includes
    merged results for agnostic layers that may have been preloaded.
    """
    if key == "L1_structure":
        return {}

    lang_previous = {
        lk: lr
        for (lk, ll), lr in lang_result_cache.items()
        if ll == lang
    }
    for rk, rv in results.items():
        if rk not in lang_previous:
            lang_previous[rk] = rv
    return lang_previous


async def _run_layer_for_all_languages(
    state: _PipelineState, key: str, hook_name: str,
) -> dict[Language, AnalysisResult]:
    """Execute a single language-specific layer for all active languages."""
    per_lang_results: dict[Language, AnalysisResult] = {}
    for lang in state.active_languages:
        lang_previous = _build_lang_previous_results(
            key, lang, state.lang_result_cache, state.results,
        )
        context = AnalysisContext(
            project_id=state.project_id,
            project_path=state.project_path,
            language=lang,
            files=state.files_by_lang[lang],
            previous_results=lang_previous,
            languages=state.active_languages,
            smell_exclusions=state.smell_exclusions,
        )
        hook_fn = getattr(state.pm.hook, hook_name)
        hook_results = await asyncio.to_thread(hook_fn, context=context)
        result = _first_non_none(hook_results)
        if result:
            per_lang_results[lang] = result
    return per_lang_results


def _log_lang_specific_result(
    project_id: str,
    display: str,
    elapsed: float,
    merged: AnalysisResult,
    per_lang_results: dict[Language, AnalysisResult],
) -> None:
    """Log completion details for a language-specific layer."""
    lang_info = ", ".join(
        f"{plang.value}={len(r.nodes)}n"
        for plang, r in per_lang_results.items()
    )
    errors_info = f", errors={merged.errors}" if merged.errors else ""
    logger.info(
        "[%s] Layer %s completed in %.1fs: nodes=%d, edges=%d (%s)%s",
        project_id, display, elapsed,
        len(merged.nodes), len(merged.edges), lang_info, errors_info,
    )


#: Never swallowed by the per-layer guard below: these mean the RUN is going
#: away (Temporal cancelling the activity, interpreter shutdown), not that one
#: analyzer is broken.
_RUN_IS_OVER = (asyncio.CancelledError, KeyboardInterrupt, SystemExit)


async def _report_layer_failure(
    state: _PipelineState, key: str, display: str, exc: BaseException,
) -> None:
    """Record one layer's crash; the pipeline continues without it.

    Blast radius, not politeness: a native extension can raise a bare
    ``BaseException``, which would unwind the whole activity, and the retry
    would then mistake a previous run's layer metadata for this job's progress
    (2026-07-24, `knowledge/decision/a11a9c42d99b426dbbcd64a8f8fe72cd`).
    A single analyzer's bug must cost its own layer and be NAMED, the
    same way a failed C# build or a dead SonarQube already degrade the run to
    ``completed_with_errors``.

    The layer is deliberately left un-stored: no ``on_layer_complete`` means no
    ``LayerMetadata``, so the next run genuinely re-runs it instead of
    resuming past it.
    """
    logger.exception(
        "[%s] Layer %s FAILED — continuing with the remaining layers",
        state.project_id, display,
    )
    if state.on_layer_error is not None:
        await state.on_layer_error(key, display, exc)


async def _process_lang_specific_step(
    state: _PipelineState, key: str, display: str, hook_name: str,
) -> tuple[int, int]:
    """Execute one language-specific step: run per-language, merge, store."""
    layer_start = time.monotonic()
    try:
        per_lang_results = await _run_layer_for_all_languages(state, key, hook_name)
    except _RUN_IS_OVER:
        raise
    except BaseException as exc:  # noqa: BLE001 — see _report_layer_failure
        await _report_layer_failure(state, key, display, exc)
        return 0, 0
    elapsed = time.monotonic() - layer_start

    if not per_lang_results:
        logger.info(
            "[%s] Layer %s completed in %.1fs: no results from any language",
            state.project_id, display, elapsed,
        )
        return 0, 0

    for lang, result in per_lang_results.items():
        state.lang_result_cache[(key, lang)] = result
    merged = _merge_layer_results(per_lang_results, key)
    state.results[key] = merged
    _log_lang_specific_result(state.project_id, display, elapsed, merged, per_lang_results)
    if state.on_layer_complete is not None:
        replacement = await state.on_layer_complete(key, display, merged)
        if replacement is not None:
            state.results[key] = replacement
    return len(merged.nodes), len(merged.edges)


async def _run_language_specific_layers(
    state: _PipelineState,
    steps: list[tuple[str, str, str]],
    total_steps: int,
    step_idx: int,
) -> tuple[int, int, int]:
    """Run language-specific layers (per language, then merge)."""
    total_nodes = 0
    total_edges = 0
    for key, display, hook_name in steps:
        if state.on_layer_start is not None:
            await state.on_layer_start(display, step_idx, total_steps)
        logger.info(
            "[%s] Starting layer %s (%d/%d) for %d language(s) ...",
            state.project_id, display, step_idx + 1, total_steps,
            len(state.active_languages),
        )
        n, e = await _process_lang_specific_step(state, key, display, hook_name)
        total_nodes += n
        total_edges += e
        step_idx += 1
    return total_nodes, total_edges, step_idx


async def _run_single_agnostic_layer(
    state: _PipelineState, hook_name: str, all_files_sorted: list[Path],
) -> AnalysisResult | None:
    """Execute a single language-agnostic layer and return its result."""
    context = AnalysisContext(
        project_id=state.project_id,
        project_path=state.project_path,
        language=state.primary_lang,
        files=all_files_sorted,
        previous_results=state.results,
        languages=state.active_languages,
        affected_scope=state.affected_scope,
        smell_exclusions=state.smell_exclusions,
    )
    hook_fn = getattr(state.pm.hook, hook_name)
    hook_results = await asyncio.to_thread(hook_fn, context=context)
    return _first_non_none(hook_results)


async def _process_agnostic_step(
    state: _PipelineState,
    key: str, display: str, hook_name: str,
    all_files_sorted: list[Path],
) -> tuple[int, int]:
    """Execute one language-agnostic step: run hook, store result."""
    layer_start = time.monotonic()
    try:
        result = await _run_single_agnostic_layer(state, hook_name, all_files_sorted)
    except _RUN_IS_OVER:
        raise
    except BaseException as exc:  # noqa: BLE001 — see _report_layer_failure
        await _report_layer_failure(state, key, display, exc)
        return 0, 0
    elapsed = time.monotonic() - layer_start

    if not result:
        logger.info(
            "[%s] Layer %s completed in %.1fs: no result",
            state.project_id, display, elapsed,
        )
        return 0, 0

    state.results[key] = result
    errors_info = f", errors={result.errors}" if result.errors else ""
    logger.info(
        "[%s] Layer %s completed in %.1fs: nodes=%d, edges=%d%s",
        state.project_id, display, elapsed,
        len(result.nodes), len(result.edges), errors_info,
    )
    if state.on_layer_complete is not None:
        replacement = await state.on_layer_complete(key, display, result)
        if replacement is not None:
            # Incremental: downstream layers must see the full persisted set.
            state.results[key] = replacement
    return len(result.nodes), len(result.edges)


async def _run_language_agnostic_layers(
    state: _PipelineState,
    steps: list[tuple[str, str, str]],
    all_files_sorted: list[Path],
    total_steps: int,
    step_idx: int,
) -> tuple[int, int, int]:
    """Run language-agnostic layers (single run over merged results)."""
    total_nodes = 0
    total_edges = 0
    for key, display, hook_name in steps:
        if state.on_layer_start is not None:
            await state.on_layer_start(display, step_idx, total_steps)
        logger.info(
            "[%s] Starting layer %s (%d/%d) ...",
            state.project_id, display, step_idx + 1, total_steps,
        )
        n, e = await _process_agnostic_step(
            state, key, display, hook_name, all_files_sorted,
        )
        total_nodes += n
        total_edges += e
        step_idx += 1
    return total_nodes, total_edges, step_idx


def _prepare_pipeline(
    project_path: Path,
    languages: list[Language | str] | None,
    preloaded_results: dict[str, AnalysisResult] | None,
) -> tuple[
    list[Language],
    pluggy.PluginManager,
    dict[Language, list[Path]],
    list[Path],
    dict[str, AnalysisResult],
]:
    """Resolve languages, create plugin manager, collect files, init results.

    Returns:
        Tuple of (resolved_languages, pm, files_by_lang, all_files, results).
    """
    resolved_languages = _resolve_languages(languages, project_path)
    pm = create_plugin_manager()
    files_by_lang, all_files = _collect_files_by_language(
        project_path, resolved_languages,
    )
    results: dict[str, AnalysisResult] = dict(preloaded_results or {})
    return resolved_languages, pm, files_by_lang, all_files, results


def _log_pipeline_summary(
    project_id: str,
    active_languages: list[Language],
    results: dict[str, AnalysisResult],
    total_steps: int,
    total_nodes: int,
    total_edges: int,
    pipeline_elapsed: float,
) -> None:
    """Log final pipeline summary."""
    logger.info(
        "Analysis pipeline finished: project=%s, languages=%s, layers=%d/%d, "
        "total_nodes=%d, total_edges=%d, elapsed=%.1fs",
        project_id,
        [lang.value for lang in active_languages],
        len(results), total_steps,
        total_nodes, total_edges, pipeline_elapsed,
    )


def _filter_steps_to_run(
    layers: list[str] | None,
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Filter pipeline steps based on requested layers.

    Returns (lang_specific_to_run, agnostic_to_run).
    """
    run_layers = _resolve_run_layers(layers)
    return (
        [s for s in LANGUAGE_SPECIFIC_STEPS if s[0] in run_layers],
        [s for s in LANGUAGE_AGNOSTIC_STEPS if s[0] in run_layers],
    )


async def _execute_l1_l10_pipeline(
    state: _PipelineState, layers: list[str] | None,
) -> tuple[int, int]:
    """Execute L1-L10 layers (language-specific then agnostic)."""
    lang_specific, agnostic = _filter_steps_to_run(layers)
    total_steps = len(lang_specific) + len(agnostic)

    ls_nodes, ls_edges, step_idx = await _run_language_specific_layers(
        state, lang_specific, total_steps, 0,
    )
    all_files_sorted = sorted(set(state.all_files))
    la_nodes, la_edges, _ = await _run_language_agnostic_layers(
        state, agnostic, all_files_sorted, total_steps, step_idx,
    )
    return ls_nodes + la_nodes, ls_edges + la_edges


def _build_pipeline_state(
    pm: pluggy.PluginManager,
    project_id: str,
    project_path: Path,
    files_by_lang: dict[Language, list[Path]],
    all_files: list[Path],
    results: dict[str, AnalysisResult],
    preloaded_results: dict[str, AnalysisResult] | None,
    affected_scope: AffectedScope | None,
    on_layer_start: ProgressCallback | None,
    on_layer_complete: LayerCompleteCallback | None,
    smell_exclusions: tuple[str, ...] = (),
    on_layer_error: LayerErrorCallback | None = None,
) -> _PipelineState:
    """Create pipeline state from resolved pipeline inputs."""
    primary_lang = max(files_by_lang, key=lambda lang: len(files_by_lang[lang]))
    preloaded_lang_cache = _split_preloaded_results(preloaded_results, files_by_lang)
    return _PipelineState(
        pm=pm, project_id=project_id, project_path=project_path,
        primary_lang=primary_lang, active_languages=list(files_by_lang.keys()),
        files_by_lang=files_by_lang, all_files=all_files,
        results=results, lang_result_cache=dict(preloaded_lang_cache),
        affected_scope=affected_scope,
        on_layer_start=on_layer_start, on_layer_complete=on_layer_complete,
        on_layer_error=on_layer_error,
        smell_exclusions=smell_exclusions,
    )


async def _run_l1_l10_phase(state: _PipelineState, layers: list[str] | None) -> None:
    """Run language-specific L1-L10 phase and log its summary.

    L0 layers are always invoked from ``run_analysis_async`` so they fire
    even when no source-language files were detected (e.g. docs-only or
    text-only repos still get a ``:File``/``:Directory`` inventory).
    This function handles only the L1-L10 chain, which is meaningful
    only when ``state.files_by_lang`` has at least one language.
    """
    logger.info(
        "Analysis pipeline starting: project=%s, languages=%s, total_files=%d, path=%s",
        state.project_id, [lang.value for lang in state.active_languages],
        len(state.all_files), state.project_path,
    )
    pipeline_start = time.monotonic()
    total_nodes, total_edges = await _execute_l1_l10_pipeline(state, layers)
    total_steps = sum(len(s) for s in _filter_steps_to_run(layers))
    _log_pipeline_summary(
        state.project_id, state.active_languages, state.results, total_steps,
        total_nodes, total_edges, time.monotonic() - pipeline_start,
    )


async def _run_pipeline(
    request: PipelineRequest, callbacks: LayerCallbacks,
) -> dict[str, AnalysisResult]:
    """The pipeline itself, in whatever process calls it — the layer process, or a test.

    L0 (``L0_stack`` + ``L0_filesystem``) runs for every project, so even a repo
    whose extensions Council does not parse gets its file tree; the L1-L10 chain
    runs only when a source language is detected.
    """
    project_path = Path(request.project_path)
    _resolved, pm, files_by_lang, all_files, results = _prepare_pipeline(
        project_path, request.languages, request.preloaded_results,
    )
    await _run_l0_layers(project_path, request.project_id, results, callbacks.on_layer_complete)
    if not files_by_lang:
        logger.info(
            "No source-language files detected in %s — pipeline ends after "
            "L0 inventory (file/directory tree only)",
            project_path,
        )
        return results
    state = _build_pipeline_state(
        pm, request.project_id, project_path, files_by_lang, all_files,
        results, request.preloaded_results, request.affected_scope,
        callbacks.on_layer_start, callbacks.on_layer_complete, request.smell_exclusions,
        on_layer_error=callbacks.on_layer_error,
    )
    await _run_l1_l10_phase(state, request.layers)
    return results


async def run_analysis_async(
    project_path: str | Path,
    project_id: str,
    languages: list[Language | str] | None = None,
    layers: list[str] | None = None,
    on_layer_start: ProgressCallback | None = None,
    on_layer_complete: LayerCompleteCallback | None = None,
    preloaded_results: dict[str, AnalysisResult] | None = None,
    affected_scope: AffectedScope | None = None,
    smell_exclusions: tuple[str, ...] = (),
    on_layer_error: LayerErrorCallback | None = None,
) -> None:
    """Run L0 inventory + L1-L10 analysis in a layer process; each layer reaches ``on_layer_complete``.

    It returns nothing: a layer crosses back from the layer process ONCE, to the
    callback, and the caller keeps what it wants. A caller that reads every layer
    at the end takes them with ``run_analysis_collected``; the worker's per-layer
    store keeps none, so a run never holds every layer twice (ADR-216).

    ``smell_exclusions`` carries the project's per-path finding suppression
    (ADR-035) to the layers that emit findings; it never changes WHAT is analysed.
    ``on_layer_error`` receives a layer that CRASHES, as a ``LayerCrashError`` with
    the original's text; the run goes on without it (``_report_layer_failure``).
    A layer process that dies ends the run with ``LayerProcessError``.
    """
    await run_in_layer_process(
        PipelineRequest(
            Path(project_path), project_id, languages, layers,
            preloaded_results, affected_scope, smell_exclusions,
        ),
        LayerCallbacks(on_layer_start, on_layer_complete, on_layer_error),
    )


async def run_analysis_collected(
    project_path: str | Path,
    project_id: str,
    *,
    languages: list[Language | str] | None = None,
    layers: list[str] | None = None,
    smell_exclusions: tuple[str, ...] = (),
) -> dict[str, AnalysisResult]:
    """``run_analysis_async`` for a caller that reads every layer at the end — an overlay, a report."""
    results: dict[str, AnalysisResult] = {}

    async def keep(key: str, _display: str, result: AnalysisResult) -> None:
        results[key] = result

    await run_analysis_async(
        project_path, project_id, languages, layers,
        on_layer_complete=keep, smell_exclusions=smell_exclusions,
    )
    return results


def run_analysis(
    project_path: str | Path,
    project_id: str,
    languages: list[Language | str] | None = None,
    layers: list[str] | None = None,
    preloaded_results: dict[str, AnalysisResult] | None = None,
) -> dict[str, AnalysisResult]:
    """Synchronous entry point (tests, CLI): the pipeline computes IN THIS PROCESS. No callbacks."""
    return asyncio.run(_run_pipeline(
        PipelineRequest(Path(project_path), project_id, languages, layers, preloaded_results),
        LayerCallbacks(),
    ))


def _first_non_none(results: list) -> AnalysisResult | None:
    """Return the first non-None result from a pluggy hook call."""
    for r in results:
        if r is not None:
            return r
    return None
