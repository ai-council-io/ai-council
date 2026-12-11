"""Tests for analysis_worker.activities.full_analysis module."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.analysis_contract import LayeredAnalysisInput
from analysis_worker.serialization import serialize_results

PATCH_TARGET = "ai_council_plugins.runner.run_analysis"

# All pipeline step keys in execution order (mirrors PIPELINE_STEPS)
ALL_STEP_KEYS = [
    "L1_structure", "L2_dependencies", "L3_metrics",
    "data_layer", "L6_conventions",
    "L5_patterns", "L4_architecture", "L7_ddd",
    "L8_smells", "L9_quality", "L10_diagrams",
]

PIPELINE_STEPS = [
    ("L1_structure", "L1", "analyze_structure"),
    ("L2_dependencies", "L2", "analyze_dependencies"),
    ("L3_metrics", "L3", "compute_metrics"),
    ("data_layer", "Data", "analyze_data_layer"),
    ("L6_conventions", "L6", "check_conventions"),
    ("L5_patterns", "L5", "detect_design_patterns"),
    ("L4_architecture", "L4", "detect_architecture_patterns"),
    ("L7_ddd", "L7", "analyze_ddd"),
    ("L8_smells", "L8", "detect_smells"),
    ("L9_quality", "L9", "assess_quality"),
    ("L10_diagrams", "L10", "generate_diagrams"),
]


@dataclass
class FakeNode:
    fqn: str
    label: str
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass
class FakeEdge:
    source_fqn: str
    target_fqn: str
    edge_type: str
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass
class FakeResult:
    layer: str
    language: str = "python"
    nodes: list[Any] = field(default_factory=list)
    edges: list[Any] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


class TestSerializeResults:
    """Test serialization of analysis results (previously tested via _run_analysis_sync)."""

    def test_serializes_nodes_and_edges(self) -> None:
        fake_results = {
            "L1_structure": FakeResult(
                layer="L1_structure",
                nodes=[FakeNode("p::a", "PythonPackage", {"loc": 10})],
                edges=[FakeEdge("p::a", "p::b", "CONTAINS")],
                metadata={"file_count": 1},
            ),
        }

        result = serialize_results(cast("Any", fake_results))

        assert result["layers_completed"] == ["L1_structure"]
        assert len(result["nodes"]) == 1
        assert len(result["edges"]) == 1
        assert result["nodes"][0]["fqn"] == "p::a"

    def test_specific_layers(self) -> None:
        fake_results = {
            "L3_metrics": FakeResult(
                layer="L3_metrics",
                nodes=[FakeNode("p::cls", "Class")],
                edges=[],
            ),
        }

        result = serialize_results(cast("Any", fake_results))

        assert result["layers_completed"] == ["L3_metrics"]

    def test_empty_results(self) -> None:
        result = serialize_results({})

        assert result["nodes"] == []
        assert result["edges"] == []
        assert result["layers_completed"] == []

    def test_errors_propagated(self) -> None:
        fake_results = {
            "L1_structure": FakeResult(
                layer="L1_structure",
                errors=["file not found"],
            ),
        }

        result = serialize_results(cast("Any", fake_results))

        assert result["errors"] == ["file not found"]


class TestRunAnalysisSync:
    """Test sync runner wrapper."""

    def test_calls_runner_and_serializes(self) -> None:
        fake_results = {
            "L1_structure": FakeResult(
                layer="L1_structure",
                nodes=[FakeNode("p::a", "PythonPackage", {"loc": 10})],
                edges=[FakeEdge("p::a", "p::b", "CONTAINS")],
                metadata={"file_count": 1},
            ),
        }

        with patch(PATCH_TARGET, return_value=fake_results):
            from ai_council_plugins.runner import run_analysis
            result = serialize_results(
                run_analysis("/tmp/project", "proj-1", ["python"], None)
            )

        assert result["layers_completed"] == ["L1_structure"]
        assert len(result["nodes"]) == 1


class TestResolveLayersToRun:
    """Tests for _resolve_layers_to_run — layer selection and resume logic."""

    @pytest.mark.asyncio
    async def test_full_rerun_when_static_layers_none_and_all_completed(self) -> None:
        """When static_layers=None (full analysis) and all layers completed,
        should run ALL layers (full re-analysis), not skip them."""
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=list(ALL_STEP_KEYS),
            ),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, preloaded = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
            )

        # Must include all pipeline steps — not empty, not None
        assert layers_to_run is not None, "layers_to_run should not be None"
        assert len(layers_to_run) == len(ALL_STEP_KEYS), (
            f"Expected all {len(ALL_STEP_KEYS)} layers, got {len(layers_to_run)}: {layers_to_run}"
        )
        assert layers_to_run == ALL_STEP_KEYS

    @pytest.mark.asyncio
    async def test_full_rerun_when_static_layers_none_and_some_completed(self) -> None:
        """When static_layers=None with partial completion,
        should still run ALL layers (not just remaining)."""
        completed = ["L1_structure", "L2_dependencies"]
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=completed,
            ),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, preloaded = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
            )

        assert layers_to_run is not None
        assert layers_to_run == ALL_STEP_KEYS

    @pytest.mark.asyncio
    async def test_full_rerun_when_nothing_completed(self) -> None:
        """When static_layers=None and nothing completed yet,
        layers_to_run should be None (meaning run all)."""
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, preloaded = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
            )

        # No completed layers → no resume logic triggered → stays None
        assert layers_to_run is None

    @pytest.mark.asyncio
    async def test_explicit_layers_always_run(self) -> None:
        """When explicit_layers=True, requested layers should always run
        even if already completed."""
        requested = ["L8_smells", "L9_quality"]
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=list(ALL_STEP_KEYS),
            ),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, preloaded = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=requested,
                explicit_layers=True,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
            )

        assert layers_to_run == requested

    @pytest.mark.asyncio
    async def test_content_hash_skipped_layers_removed(self) -> None:
        """Layers in skipped_layers should be removed from the run list."""
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=list(ALL_STEP_KEYS),
            ),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, preloaded = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers={"L4_architecture", "L7_ddd"},
                pipeline_steps=PIPELINE_STEPS,
            )

        assert layers_to_run is not None
        assert "L4_architecture" not in layers_to_run
        assert "L7_ddd" not in layers_to_run
        # Other layers should still be present
        assert "L1_structure" in layers_to_run
        assert "L8_smells" in layers_to_run

    @pytest.mark.asyncio
    async def test_retry_resumes_from_completed_layers(self) -> None:
        """Regression for the 6h-timeout incident (2026-04-29): when Temporal
        retries the activity (attempt > 1) on a still-active workflow, the
        resume path MUST skip layers that already wrote LayerMetadata to
        Neo4j. Without ``is_retry=True`` the attempt-2 invocation re-runs
        L0–L10 from scratch and, for projects whose pipeline takes longer
        than ``start_to_close_timeout``, that means the activity loops
        indefinitely without ever progressing past the layer where
        attempt-1 timed out."""
        completed = ["L0_stack", "L0_filesystem", "L1_structure", "L2_dependencies", "L3_metrics"]
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=completed,
            ),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, _ = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
                is_retry=True,
            )

        assert layers_to_run is not None
        # The five completed layers are NOT in the run list…
        for done in completed:
            assert done not in layers_to_run, f"{done} should be skipped on retry"
        # …and every other pipeline step IS still queued.
        for step_key in ALL_STEP_KEYS:
            if step_key not in completed:
                assert step_key in layers_to_run, f"{step_key} must run on retry"

    @pytest.mark.asyncio
    async def test_first_attempt_with_completed_layers_still_full_rerun(self) -> None:
        """The is_retry=False path preserves the original "full re-analysis"
        semantics — a user-triggered call with ``layers=None`` rebuilds the
        whole pipeline even when LayerMetadata from a prior run is present.
        This is what makes "rebuild everything from scratch" still work."""
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=list(ALL_STEP_KEYS),
            ),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, _ = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
                is_retry=False,
            )

        assert layers_to_run == ALL_STEP_KEYS

    @pytest.mark.asyncio
    async def test_retry_with_no_persisted_layers_runs_all(self) -> None:
        """First-attempt timeout that wrote nothing: retry must still run
        the full pipeline (otherwise we'd skip everything and produce an
        empty graph)."""
        with (
            patch(
                "analysis_worker.core.get_completed_layers",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, _ = await _resolve_layers_to_run(
                project_id="test-project",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
                is_retry=True,
            )

        # No completed_layers → resume falls through to "run all".
        assert layers_to_run is None


class TestPurgeOrphansBestEffort:
    """``_purge_orphans_best_effort`` is the wrapper that runs on every
    analysis — both full and incremental — to enforce the graph invariant."""

    @pytest.mark.asyncio
    async def test_records_stats_on_success(self) -> None:
        """A successful purge attaches its counters to ``acc.metadata['purge']``."""
        from analysis_worker.activities.purge_orphans import PurgeOrphansActivityStats
        from analysis_worker.core import (
            _AnalysisAccumulator,
            _purge_orphans_best_effort,
        )

        fake_stats = PurgeOrphansActivityStats(
            files_deleted=2, modules_deleted=1, classes_deleted=3,
            functions_deleted=0, smells_deleted=4, packages_deleted=1,
            arch_groups_deleted=0, vectors_deleted=6,
            deleted_fqns=["a", "b"],
        )

        acc = _AnalysisAccumulator()
        with patch(
            "analysis_worker.activities.purge_orphans.purge_orphaned_file_nodes",
            new_callable=AsyncMock,
            return_value=fake_stats,
        ):
            await _purge_orphans_best_effort("p", "/tmp/proj", acc)

        assert "purge" in acc.metadata
        assert acc.metadata["purge"]["files_deleted"] == 2
        assert acc.metadata["purge"]["smells_deleted"] == 4
        assert acc.metadata["purge"]["total"] == 11
        assert acc.errors == []

    @pytest.mark.asyncio
    async def test_swallows_exceptions(self) -> None:
        """A purge failure logs an error into ``acc`` but never raises."""
        from analysis_worker.core import (
            _AnalysisAccumulator,
            _purge_orphans_best_effort,
        )

        acc = _AnalysisAccumulator()
        with patch(
            "analysis_worker.activities.purge_orphans.purge_orphaned_file_nodes",
            new_callable=AsyncMock,
            side_effect=RuntimeError("graph down"),
        ):
            # Must NOT raise
            await _purge_orphans_best_effort("p", "/tmp/proj", acc)

        assert "purge" not in acc.metadata
        assert any("purge_orphans" in e for e in acc.errors)

    @pytest.mark.asyncio
    async def test_per_layer_plugin_metadata_does_not_leak_into_result(self) -> None:
        """Regression: per-layer plugin metadata (e.g. L1's file_fqns map for
        thousands of files) must NOT be propagated into the activity result.

        Inflating the activity result with that data exceeds Temporal's 2 MiB
        hard payload cap on large projects (real incident: big-crm,
        ~6k files, result ballooned to 2.5 MiB and the workflow failed with
        "Activity task failed" right after the pipeline stored everything to
        Neo4j/Qdrant).

        The metadata is needed *between plugins inside the runner*, not by the
        orchestrator workflow — it must stay local to the activity.
        """
        from ai_council_plugins.context import AnalysisResult, Language
        from analysis_worker.core import (
            _AnalysisAccumulator,
            _store_completed_layer,
        )
        from analysis_worker.storage import StorageStats

        # Simulate a large L1 result: 5000 file → fqn entries (the real shape
        # plugins put in metadata).
        huge_metadata = {
            "file_fqns": {
                f"/projects/foo/path/to/file_{i}.py": f"proj::pkg.mod_{i}"
                for i in range(5000)
            },
            "module_fqns": {f"mod_{i}": f"proj::pkg.mod_{i}" for i in range(5000)},
        }
        big_result = AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            nodes=[],
            edges=[],
            metadata=huge_metadata,
        )

        acc = _AnalysisAccumulator()
        with patch(
            "analysis_worker.core.store_layer_results",
            new_callable=AsyncMock,
            return_value=StorageStats(nodes_stored=0, edges_stored=0, vectors_stored=0),
        ), patch(
            "analysis_worker.core.activity.heartbeat",
            new=MagicMock(),
        ):
            await _store_completed_layer(
                project_id="p",
                layer_key="L1_structure",
                result=big_result,
                acc=acc,
                affected_scope=None,
                content_hashes={},
            )

        # The layer is recorded as completed, but its plugin metadata stays out.
        assert "L1_structure" in acc.layers_completed
        assert "L1_structure" not in acc.metadata, (
            "Per-layer plugin metadata leaked into the activity result — "
            "this will inflate the Temporal payload past 2 MiB on large projects"
        )

    @pytest.mark.asyncio
    async def test_run_full_analysis_invokes_purge_first(self) -> None:
        """``run_full_analysis`` must call the purge helper even when
        ``changed_files`` is None (i.e. full re-analysis). This guards the
        "always purge on every run" requirement. ``run_full_analysis`` is now a
        thin wrapper over ``core.run_layered_analysis``, so the engine internals
        are patched on ``analysis_worker.core``."""
        from analysis_worker import core
        from analysis_worker.activities import full_analysis as fa

        order: list[str] = []

        async def _fake_purge(pid: str, root: str, acc: object) -> None:
            order.append("purge")

        async def _fake_static(*args: object, **kwargs: object) -> None:
            order.append("static")

        with (
            patch.object(
                core, "_purge_orphans_best_effort",
                new=AsyncMock(side_effect=_fake_purge),
            ),
            patch.object(
                core, "_run_static_layers",
                new=AsyncMock(side_effect=_fake_static),
            ),
            patch.object(
                core, "fetch_smell_exclusions", new=AsyncMock(return_value=()),
            ),
            # ``activity.heartbeat`` requires a real Temporal activity
            # context; patch it to a no-op for unit testing.
            patch(
                "analysis_worker.core.activity.heartbeat",
                new=MagicMock(),
            ),
        ):
            # ``@activity.defn`` tags the coroutine but doesn't wrap it,
            # so it can be awaited directly without a Temporal worker.
            await fa.run_full_analysis(LayeredAnalysisInput(
                project_path="/tmp/proj",
                project_id="p",
                languages=["python"],
                layers=None,
                job_id=None,
                changed_files=None,
            ))

        assert order == ["purge", "static"], (
            f"Expected purge before static, got {order}"
        )

    @pytest.mark.asyncio
    async def test_smell_exclusions_reach_the_static_layers(self) -> None:
        """The project's excluded paths must arrive where findings are emitted.

        They are read per run (not threaded through the workflow), so this is
        the seam that decides whether a freshly-saved exclusion takes effect on
        the very next analysis.
        """
        from analysis_worker import core
        from analysis_worker.activities import full_analysis as fa

        static = AsyncMock()

        with (
            patch.object(core, "_purge_orphans_best_effort", new=AsyncMock()),
            patch.object(core, "_run_static_layers", new=static),
            patch.object(
                core, "fetch_smell_exclusions",
                new=AsyncMock(return_value=("tests/reference", "vendor")),
            ),
            patch("analysis_worker.core.activity.heartbeat", new=MagicMock()),
        ):
            await fa.run_full_analysis(LayeredAnalysisInput(
                project_path="/tmp/proj", project_id="p", languages=["python"],
            ))

        assert static.await_args is not None
        assert static.await_args.kwargs["smell_exclusions"] == (
            "tests/reference", "vendor",
        )
