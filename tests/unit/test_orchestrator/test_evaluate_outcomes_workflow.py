"""Tests for EvaluateSessionOutcomesWorkflow (phase 0.D).

Uses Temporal's time-skipping test server with mock activities.
Two Workers: one for the orchestrator queue (workflow + activities),
one for the analysis-worker queue (``run_full_analysis``).

Child workflows disabled via ``start_rework_checks=False``.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from ai_council_shared.analysis_contract import LayeredAnalysisInput
from orchestrator_service.workflows.evaluate_outcomes import (
    ANALYSIS_WORKER_QUEUE,
    EvaluateOutcomesInput,
    EvaluateOutcomesOutput,
    EvaluateSessionOutcomesWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

# ---------------------------------------------------------------------------
# Mock activities
# ---------------------------------------------------------------------------

_mock_sessions: list[dict[str, Any]] = []
_mock_smell_delta: dict[str, Any] = {}
_store_calls: list[dict[str, Any]] = []
_analysis_calls: list[list[Any]] = []
_analysis_should_fail: bool = False

ORCH_QUEUE = "test-orch"


@activity.defn(name="find_closed_sessions_without_outcome")
async def mock_find(max_sessions: int = 50) -> list[dict[str, Any]]:
    return _mock_sessions[:max_sessions]


@activity.defn(name="compute_smell_delta")
async def mock_delta(project_id: str, edited_fqns: list[str]) -> dict[str, Any]:
    return _mock_smell_delta


@activity.defn(name="store_session_outcome")
async def mock_store(outcome: dict[str, Any]) -> None:
    _store_calls.append(outcome)


@activity.defn(name="run_full_analysis")
async def mock_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _analysis_calls.append([job.project_path, job.project_id, job.changed_files])
    if _analysis_should_fail:
        raise RuntimeError("analysis failed")
    return {"layers_completed": ["L1"]}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset() -> None:
    global _mock_sessions, _mock_smell_delta, _analysis_should_fail
    _mock_sessions = []
    _mock_smell_delta = {"smells_before": 0, "smells_after": 0,
                         "smells_introduced_fqns": [], "smells_resolved_fqns": []}
    _store_calls.clear()
    _analysis_calls.clear()
    _analysis_should_fail = False


async def _run(
    env: WorkflowEnvironment,
    inp: EvaluateOutcomesInput | None = None,
) -> EvaluateOutcomesOutput:
    """Run workflow with two Workers: orchestrator + analysis queues."""

    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    orch = Worker(
        env.client, task_queue=ORCH_QUEUE,
        workflows=[EvaluateSessionOutcomesWorkflow],
        activities=[mock_find, mock_delta, mock_store],
    )
    analysis = Worker(
        env.client, task_queue=ANALYSIS_WORKER_QUEUE,
        activities=[mock_analysis],
    )

    t1 = asyncio.create_task(_worker_run(orch))
    t2 = asyncio.create_task(_worker_run(analysis))

    try:
        result = await env.client.execute_workflow(
            EvaluateSessionOutcomesWorkflow.run,
            inp or EvaluateOutcomesInput(start_rework_checks=False),
            id="test-eval",
            task_queue=ORCH_QUEUE,
        )
    finally:
        t1.cancel()
        t2.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)

    return result


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestZeroSessions:
    @pytest.mark.asyncio
    async def test_empty(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(env)
        assert r.sessions_found == 0
        assert r.sessions_evaluated == 0
        assert len(_store_calls) == 0


class TestWithSessions:
    @pytest.mark.asyncio
    async def test_one_with_files(self) -> None:
        global _mock_sessions
        _mock_sessions = [{
            "session_id": "s1", "project_id": "p1", "user_id": "u1",
            "edited_files": ["a.py"],
            "last_activity_at": "2026-04-09T10:00:00+00:00",
            "ended_at": "2026-04-09T11:00:00+00:00",
        }]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(env)
        assert r.sessions_evaluated == 1
        assert len(_store_calls) == 1
        assert _store_calls[0]["session_id"] == "s1"

    @pytest.mark.asyncio
    async def test_one_without_files(self) -> None:
        global _mock_sessions
        _mock_sessions = [{
            "session_id": "s2", "project_id": "p1", "user_id": "u1",
            "edited_files": [],
            "last_activity_at": "2026-04-09T10:00:00+00:00",
            "ended_at": "2026-04-09T11:00:00+00:00",
        }]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(env)
        assert r.sessions_skipped == 1
        assert len(_store_calls) == 0

    @pytest.mark.asyncio
    async def test_mixed(self) -> None:
        global _mock_sessions
        _mock_sessions = [
            {"session_id": "with", "project_id": "p1", "user_id": "u1",
             "edited_files": ["a.py"],
             "last_activity_at": "2026-04-09T10:00:00+00:00",
             "ended_at": "2026-04-09T11:00:00+00:00"},
            {"session_id": "without", "project_id": "p1", "user_id": "u2",
             "edited_files": [],
             "last_activity_at": "2026-04-09T12:00:00+00:00",
             "ended_at": "2026-04-09T13:00:00+00:00"},
        ]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(env)
        assert r.sessions_evaluated == 1
        assert r.sessions_skipped == 1


class TestReanalyzeGate:
    @pytest.mark.asyncio
    async def test_default_does_not_reanalyze(self) -> None:
        """By default the workflow must NOT call run_full_analysis: that path
        does a project-wide stale-node cleanup but skips L8 arch-smell
        detection, destructively wiping ArchSmells. It must still evaluate
        and store the outcome from the current graph state.
        """
        global _mock_sessions
        _mock_sessions = [{
            "session_id": "s1", "project_id": "p1", "user_id": "u1",
            "edited_files": ["a.py"],
            "last_activity_at": "2026-04-09T10:00:00+00:00",
            "ended_at": "2026-04-09T11:00:00+00:00",
        }]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(env)  # default input: reanalyze=False
        assert r.sessions_evaluated == 1
        assert len(_store_calls) == 1
        assert len(_analysis_calls) == 0  # non-destructive: no reanalysis


class TestAnalysisFailure:
    @pytest.mark.asyncio
    async def test_non_fatal(self) -> None:
        global _mock_sessions, _analysis_should_fail
        _mock_sessions = [{
            "session_id": "s1", "project_id": "p1", "user_id": "u1",
            "edited_files": ["a.py"],
            "last_activity_at": "2026-04-09T10:00:00+00:00",
            "ended_at": "2026-04-09T11:00:00+00:00",
        }]
        _analysis_should_fail = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(
                env,
                EvaluateOutcomesInput(start_rework_checks=False, reanalyze=True),
            )
        assert r.sessions_evaluated == 1
        assert len(_store_calls) == 1


class TestPerFileAttribution:
    @pytest.mark.asyncio
    async def test_latest_gets_shared(self) -> None:
        global _mock_sessions
        _mock_sessions = [
            {"session_id": "early", "project_id": "p1", "user_id": "u1",
             "edited_files": ["shared.py", "early.py"],
             "last_activity_at": "2026-04-09T10:00:00+00:00",
             "ended_at": "2026-04-09T11:00:00+00:00"},
            {"session_id": "late", "project_id": "p1", "user_id": "u2",
             "edited_files": ["shared.py", "late.py"],
             "last_activity_at": "2026-04-09T12:00:00+00:00",
             "ended_at": "2026-04-09T13:00:00+00:00"},
        ]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(
                env,
                EvaluateOutcomesInput(start_rework_checks=False, reanalyze=True),
            )
        assert r.sessions_evaluated == 2
        assert len(_analysis_calls) == 2
        early_files = next(c[2] for c in _analysis_calls if c[2] == ["early.py"])
        assert early_files == ["early.py"]
        late_files = next(c[2] for c in _analysis_calls if set(c[2]) == {"shared.py", "late.py"})
        assert set(late_files) == {"shared.py", "late.py"}

    @pytest.mark.asyncio
    async def test_all_attributed_away(self) -> None:
        global _mock_sessions
        _mock_sessions = [
            {"session_id": "early", "project_id": "p1", "user_id": "u1",
             "edited_files": ["shared.py"],
             "last_activity_at": "2026-04-09T10:00:00+00:00",
             "ended_at": "2026-04-09T11:00:00+00:00"},
            {"session_id": "late", "project_id": "p1", "user_id": "u2",
             "edited_files": ["shared.py"],
             "last_activity_at": "2026-04-09T12:00:00+00:00",
             "ended_at": "2026-04-09T13:00:00+00:00"},
        ]
        async with await WorkflowEnvironment.start_time_skipping() as env:
            r = await _run(env)
        assert r.sessions_evaluated == 1
        assert r.sessions_skipped == 1
        assert _store_calls[0]["session_id"] == "late"
