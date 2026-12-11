"""Tests for ADR-027 two-speed analysis: hot/batch layer sets (T11.1).

These tests pin the invariants that make the hot/batch split correct and safe:

- The two sets *partition* the full pipeline (every layer in exactly one set).
- The hot set is *dependency-closed* (runs standalone on a fresh project).
- Every batch layer's dependencies are satisfied by hot output + earlier batch
  layers (so a batch run after a hot run is fully resolvable).
- The entry activities delegate to the shared engine with the right layer set.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_plugins.runner import PIPELINE_STEPS
from ai_council_shared.analysis_contract import LayeredAnalysisInput
from analysis_worker.batch import BATCH_LAYERS, run_batch_analysis
from analysis_worker.hot import HOT_LAYERS, run_hot_analysis
from analysis_worker.storage import LAYER_DEPENDENCIES

# All pipeline step keys in execution order.
ALL_STEP_KEYS = [step[0] for step in PIPELINE_STEPS]


class TestLayerSetMembership:
    """Exact membership pins — edits to the sets must be deliberate."""

    def test_hot_layers_exact_membership(self) -> None:
        assert HOT_LAYERS == [
            "L1_structure",
            "L2_dependencies",
            "L3_metrics",
            "L6_conventions",
        ]

    def test_batch_layers_exact_membership(self) -> None:
        assert BATCH_LAYERS == [
            "data_layer",
            "L5_patterns",
            "L4_architecture",
            "L7_ddd",
            "git_coupling",
            "L8_smells",
            "L9_quality",
            "L10_diagrams",
        ]


class TestLayerPartition:
    """Hot ∪ Batch == all pipeline steps, and the two are disjoint."""

    def test_union_covers_all_pipeline_steps(self) -> None:
        assert set(HOT_LAYERS) | set(BATCH_LAYERS) == set(ALL_STEP_KEYS)

    def test_hot_and_batch_are_disjoint(self) -> None:
        assert set(HOT_LAYERS) & set(BATCH_LAYERS) == set()

    def test_every_set_key_is_a_real_pipeline_step(self) -> None:
        for key in (*HOT_LAYERS, *BATCH_LAYERS):
            assert key in ALL_STEP_KEYS, f"{key} is not a known pipeline step"

    def test_hot_follows_pipeline_order(self) -> None:
        hot = set(HOT_LAYERS)
        assert [k for k in ALL_STEP_KEYS if k in hot] == HOT_LAYERS

    def test_batch_follows_pipeline_order(self) -> None:
        batch = set(BATCH_LAYERS)
        assert [k for k in ALL_STEP_KEYS if k in batch] == BATCH_LAYERS


class TestDependencyClosure:
    """The split must respect the authoritative LAYER_DEPENDENCIES graph."""

    def test_hot_is_dependency_closed(self) -> None:
        # Every dependency of a hot layer is itself in the hot set, so the hot
        # pipeline can run on a freshly-created project with no prior batch run.
        hot = set(HOT_LAYERS)
        for layer in HOT_LAYERS:
            for dep in LAYER_DEPENDENCIES.get(layer, []):
                assert dep in hot, (
                    f"hot layer {layer} depends on {dep} which is not in HOT_LAYERS "
                    "— hot pipeline would not be self-contained on a fresh project"
                )

    def test_batch_deps_satisfied_by_hot_plus_batch(self) -> None:
        available = set(HOT_LAYERS) | set(BATCH_LAYERS)
        for layer in BATCH_LAYERS:
            for dep in LAYER_DEPENDENCIES.get(layer, []):
                assert dep in available, (
                    f"batch layer {layer} depends on {dep} which is in neither set"
                )

    def test_batch_internal_ordering_respects_deps(self) -> None:
        # A batch layer that depends on another batch layer must run after it.
        batch_set = set(BATCH_LAYERS)
        seen: set[str] = set()
        for layer in BATCH_LAYERS:
            for dep in LAYER_DEPENDENCIES.get(layer, []):
                if dep in batch_set:
                    assert dep in seen, (
                        f"{layer} depends on batch layer {dep} which runs later"
                    )
            seen.add(layer)


class TestHotDelegation:
    @pytest.mark.asyncio
    async def test_run_hot_analysis_delegates_with_hot_layers(self) -> None:
        with patch(
            "analysis_worker.hot.run_layered_analysis",
            new_callable=AsyncMock,
            return_value={},
        ) as mock_engine:
            await run_hot_analysis(LayeredAnalysisInput(
                project_path="/tmp/proj",
                project_id="pid",
                languages=["python"],
                job_id="job-1",
                changed_files=["a.py"],
            ))

        mock_engine.assert_awaited_once()
        kwargs = mock_engine.call_args.kwargs
        assert kwargs["layers"] == HOT_LAYERS
        assert kwargs["project_id"] == "pid"
        assert kwargs["job_id"] == "job-1"
        assert kwargs["changed_files"] == ["a.py"]


class TestBatchDelegation:
    @pytest.mark.asyncio
    async def test_run_batch_analysis_delegates_with_batch_layers(self) -> None:
        with patch(
            "analysis_worker.batch.run_layered_analysis",
            new_callable=AsyncMock,
            return_value={},
        ) as mock_engine:
            await run_batch_analysis(LayeredAnalysisInput(
                project_path="/tmp/proj",
                project_id="pid",
                languages=["python"],
            ))

        mock_engine.assert_awaited_once()
        kwargs = mock_engine.call_args.kwargs
        assert kwargs["layers"] == BATCH_LAYERS
        assert kwargs["project_id"] == "pid"
