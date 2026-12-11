"""Tests for KnowledgeLintingWorkflow.

Uses Temporal's time-skipping test server with mock activities.
Verifies the two-step pipeline: find_gaps -> store_report,
including the skip-when-empty and error-handling paths.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from orchestrator_service.activities.knowledge_gaps import _format_gaps_report
from orchestrator_service.workflows.knowledge_linting import (
    KnowledgeLintingInput,
    KnowledgeLintingOutput,
    KnowledgeLintingWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

# ---------------------------------------------------------------------------
# Mock activities
# ---------------------------------------------------------------------------

QUEUE = "test-knowledge-linting"

_find_calls: list[tuple[str, int]] = []
_store_calls: list[tuple[list[dict[str, Any]], str]] = []

_find_result: list[dict[str, Any]] = []
_find_should_fail: bool = False
_store_should_fail: bool = False


@activity.defn(name="find_knowledge_gaps")
async def mock_find(
    project_id: str,
    min_importance: int = 5,
) -> list[dict[str, Any]]:
    _find_calls.append((project_id, min_importance))
    if _find_should_fail:
        raise RuntimeError("graph-service unavailable")
    return _find_result


@activity.defn(name="store_knowledge_gaps_report")
async def mock_store(
    gaps: list[dict[str, Any]],
    project_id: str,
) -> None:
    _store_calls.append((gaps, project_id))
    if _store_should_fail:
        raise RuntimeError("graph-service write failed")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _find_result, _find_should_fail, _store_should_fail
    _find_calls.clear()
    _store_calls.clear()
    _find_result = []
    _find_should_fail = False
    _store_should_fail = False


def _input(
    project_id: str = "proj-1",
    min_importance: int = 5,
) -> KnowledgeLintingInput:
    return KnowledgeLintingInput(
        project_id=project_id,
        min_importance=min_importance,
    )


async def _run(
    env: WorkflowEnvironment,
    inp: KnowledgeLintingInput | None = None,
) -> KnowledgeLintingOutput:
    """Run workflow with a single Worker."""

    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[KnowledgeLintingWorkflow],
        activities=[mock_find, mock_store],
    )
    task = asyncio.create_task(_worker_run(worker))
    try:
        return await env.client.execute_workflow(
            KnowledgeLintingWorkflow.run,
            inp or _input(),
            id="test-knowledge-linting",
            task_queue=QUEUE,
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ---------------------------------------------------------------------------
# Sample data
# ---------------------------------------------------------------------------

SAMPLE_GAPS: list[dict[str, Any]] = [
    {"fqn": "mod.ClassA", "name": "ClassA", "node_type": "Class", "importance": 12},
    {"fqn": "mod.func_b", "name": "func_b", "node_type": "Function", "importance": 8},
    {"fqn": "mod.ClassC", "name": "ClassC", "node_type": "Class", "importance": 5},
]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestKnowledgeLintingFindsGaps:
    """When gaps are found, a report is stored."""

    @pytest.mark.asyncio
    async def test_gaps_found_report_stored(self) -> None:
        global _find_result
        _find_result = SAMPLE_GAPS

        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)

        assert result.gaps_found == 3
        assert result.report_stored is True
        assert result.error == ""

        # Both activities called exactly once
        assert len(_find_calls) == 1
        assert _find_calls[0] == ("proj-1", 5)
        assert len(_store_calls) == 1

        # Store received the correct gaps and project_id
        stored_gaps, stored_project = _store_calls[0]
        assert len(stored_gaps) == 3
        assert stored_project == "proj-1"
        assert stored_gaps[0]["fqn"] == "mod.ClassA"

    @pytest.mark.asyncio
    async def test_custom_min_importance(self) -> None:
        global _find_result
        _find_result = [SAMPLE_GAPS[0]]

        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env, _input(min_importance=10))

        assert result.gaps_found == 1
        assert _find_calls[0] == ("proj-1", 10)


class TestKnowledgeLintingNoGaps:
    """When no gaps are found, no report is stored."""

    @pytest.mark.asyncio
    async def test_no_gaps_no_report(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)

        assert result.gaps_found == 0
        assert result.report_stored is False
        assert result.error == ""

        # find was called, store was not
        assert len(_find_calls) == 1
        assert len(_store_calls) == 0


class TestKnowledgeLintingGraphServiceFailure:
    """Graph-service failures are handled gracefully."""

    @pytest.mark.asyncio
    async def test_find_failure(self) -> None:
        global _find_should_fail
        _find_should_fail = True

        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)

        assert result.gaps_found == 0
        assert result.report_stored is False
        assert "Knowledge linting failed" in result.error

        # Store should NOT have been called
        assert len(_store_calls) == 0

    @pytest.mark.asyncio
    async def test_store_failure(self) -> None:
        global _find_result, _store_should_fail
        _find_result = SAMPLE_GAPS
        _store_should_fail = True

        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run(env)

        assert result.gaps_found == 0
        assert result.report_stored is False
        assert "Knowledge linting failed" in result.error

        # find was called, store was attempted (retried up to 3 times by retry policy)
        assert len(_find_calls) == 1
        assert len(_store_calls) >= 1


class TestGapsReportFormatting:
    """Verify the markdown report format."""

    def test_report_includes_table(self) -> None:
        report = _format_gaps_report(SAMPLE_GAPS, "2026-04-10")

        assert "# Knowledge Gaps Report -- 2026-04-10" in report
        assert "**Entities without documentation:** 3" in report
        assert "| # | Entity | Type | Importance |" in report
        assert "| 1 | `ClassA` | Class | 12 |" in report
        assert "| 2 | `func_b` | Function | 8 |" in report
        assert "| 3 | `ClassC` | Class | 5 |" in report
        assert "KnowledgeLintingWorkflow" in report

    def test_report_empty_name_uses_fqn(self) -> None:
        gaps = [{"fqn": "pkg.mod.Foo", "name": "", "node_type": "Class", "importance": 7}]
        report = _format_gaps_report(gaps, "2026-04-10")

        assert "`pkg.mod.Foo`" in report

    def test_report_single_gap(self) -> None:
        gaps = [{"fqn": "x.Y", "name": "Y", "node_type": "Class", "importance": 10}]
        report = _format_gaps_report(gaps, "2026-04-10")

        assert "**Entities without documentation:** 1" in report
        assert "| 1 | `Y` | Class | 10 |" in report
