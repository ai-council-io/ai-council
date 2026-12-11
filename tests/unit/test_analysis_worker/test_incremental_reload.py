"""L9 aggregates must see the FULL smell set on incremental, not the L8 delta.

Regression for the Quality → Metrics bug where fitness functions ("No god
classes", "No long methods") reported current=0/pass after an incremental
re-analysis while the graph held the real smells. Root cause: L8 returns only the
affected-entity delta on incremental; L9 counted that delta. Fix: _store_completed_layer
reloads the full persisted set for surgical-delta layers and hands it back so the
runner replaces the in-memory delta for downstream layers.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_plugins.context import (
    AffectedScope,
    AnalysisResult,
    Language,
    NodeData,
)
from analysis_worker.core import _AnalysisAccumulator, _store_completed_layer
from analysis_worker.storage import StorageStats


def _scope() -> AffectedScope:
    """An (empty) incremental scope — its mere presence marks an incremental run."""
    return AffectedScope(
        changed_file_paths=frozenset(),
        changed_module_fqns=frozenset(),
        changed_package_fqns=frozenset(),
        affected_class_fqns=frozenset(),
        affected_function_fqns=frozenset(),
        structural_change=False,
    )


def _smell(smell_type: str) -> NodeData:
    return NodeData(fqn=f"p::{smell_type}", label="ArchSmell",
                    properties={"smell_type": smell_type, "severity": "high"})


def _delta_result() -> AnalysisResult:
    # Incremental L8 in-memory result — only the affected slice (here: empty).
    return AnalysisResult(layer="L8_smells", language=Language.PYTHON, nodes=[], edges=[])


def _full_result() -> AnalysisResult:
    # What the graph holds post-store (full current set).
    return AnalysisResult(
        layer="L8_smells", language=Language.PYTHON,
        nodes=[_smell("god_class"), _smell("long_method")], edges=[],
    )


@pytest.mark.asyncio
async def test_incremental_surgical_layer_returns_full_reload() -> None:
    acc = _AnalysisAccumulator()
    scope = _scope()
    full = _full_result()
    with (
        patch("analysis_worker.core.store_layer_results",
              new=AsyncMock(return_value=StorageStats())),
        patch("analysis_worker.core.load_layer_result",
              new=AsyncMock(return_value=full)) as mock_load,
        patch("analysis_worker.core.activity.heartbeat"),
    ):
        out = await _store_completed_layer(
            "p", "L8_smells", _delta_result(), acc, scope, {},
        )
    # On incremental, the delta is replaced by the full persisted set.
    mock_load.assert_awaited_once_with("p", "L8_smells")
    assert out is full
    assert out is not None
    assert {n.properties["smell_type"] for n in out.nodes} == {"god_class", "long_method"}


@pytest.mark.asyncio
async def test_full_analysis_keeps_in_memory_result() -> None:
    """No affected_scope (full run) → no reload; the in-memory result stands."""
    acc = _AnalysisAccumulator()
    with (
        patch("analysis_worker.core.store_layer_results",
              new=AsyncMock(return_value=StorageStats())),
        patch("analysis_worker.core.load_layer_result",
              new=AsyncMock()) as mock_load,
        patch("analysis_worker.core.activity.heartbeat"),
    ):
        out = await _store_completed_layer(
            "p", "L8_smells", _full_result(), acc, None, {},
        )
    mock_load.assert_not_awaited()
    assert out is None


@pytest.mark.asyncio
async def test_incremental_non_surgical_layer_not_reloaded() -> None:
    """A non-delta layer (e.g. L3) is not reloaded even on incremental."""
    acc = _AnalysisAccumulator()
    result = AnalysisResult(layer="L3_metrics", language=Language.PYTHON, nodes=[], edges=[])
    with (
        patch("analysis_worker.core.store_layer_results",
              new=AsyncMock(return_value=StorageStats())),
        patch("analysis_worker.core.load_layer_result",
              new=AsyncMock()) as mock_load,
        patch("analysis_worker.core.activity.heartbeat"),
    ):
        out = await _store_completed_layer(
            "p", "L3_metrics", result, acc, _scope(), {},
        )
    mock_load.assert_not_awaited()
    assert out is None
