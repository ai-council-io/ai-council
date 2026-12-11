"""Tests for the background ``vectorize_project`` activity and the ``vectorize``
deferral flag threaded through the analysis-mode wrappers.

Embedding is the slowest analysis stage and only feeds semantic search, so the
orchestrator marks the job ``completed`` after the graph is stored and runs
embedding off the critical path via ``vectorize_project``. The mode wrappers
forward a ``vectorize`` flag (full/batch dispatch ``False`` = deferred, hot keeps
``True`` = inline).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.analysis_contract import LayeredAnalysisInput, VectorizeProjectInput
from analysis_worker.activities.full_analysis import run_full_analysis
from analysis_worker.activities.vectorize import vectorize_project
from analysis_worker.batch import run_batch_analysis
from analysis_worker.hot import run_hot_analysis
from temporalio.testing import ActivityEnvironment


class TestVectorizeActivity:
    @pytest.mark.asyncio
    async def test_runs_and_returns_stats(self) -> None:
        """The activity delegates to ``vectorize_project_from_graph`` and reports
        the embedded count."""
        with patch(
            "analysis_worker.activities.vectorize.vectorize_project_from_graph",
            new_callable=AsyncMock,
            return_value=42,
        ) as mock_vec:
            result = await ActivityEnvironment().run(
                vectorize_project, VectorizeProjectInput(project_id="proj-1"),
            )

        mock_vec.assert_awaited_once_with("proj-1")
        assert result["vectors"] == 42
        assert "duration_seconds" in result


class TestVectorizeFlagThreading:
    @pytest.mark.asyncio
    async def test_full_forwards_deferred_flag(self) -> None:
        with patch(
            "analysis_worker.activities.full_analysis.run_layered_analysis",
            new_callable=AsyncMock,
            return_value={},
        ) as mock_engine:
            await run_full_analysis(LayeredAnalysisInput(
                project_path="/tmp/p",
                project_id="pid",
                languages=["python"],
                vectorize=False,
            ))
        assert mock_engine.call_args.kwargs["vectorize"] is False

    @pytest.mark.asyncio
    async def test_batch_forwards_deferred_flag(self) -> None:
        with patch(
            "analysis_worker.batch.run_layered_analysis",
            new_callable=AsyncMock,
            return_value={},
        ) as mock_engine:
            await run_batch_analysis(LayeredAnalysisInput(
                project_path="/tmp/p", project_id="pid",
                languages=["python"], vectorize=False,
            ))
        assert mock_engine.call_args.kwargs["vectorize"] is False

    @pytest.mark.asyncio
    async def test_hot_defaults_to_inline(self) -> None:
        """Hot runs embed inline — the default must stay ``True``."""
        with patch(
            "analysis_worker.hot.run_layered_analysis",
            new_callable=AsyncMock,
            return_value={},
        ) as mock_engine:
            await run_hot_analysis(LayeredAnalysisInput(
                project_path="/tmp/p", project_id="pid", languages=["python"],
            ))
        assert mock_engine.call_args.kwargs["vectorize"] is True
