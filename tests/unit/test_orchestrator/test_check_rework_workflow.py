"""Tests for CheckReworkWorkflow (phase 0.D).

The workflow sleeps 24h (using Temporal time-skipping test server),
then checks if files were touched again and updates rework rate.
"""
from __future__ import annotations

import pytest
from orchestrator_service.workflows.check_rework import (
    CheckReworkInput,
    CheckReworkOutput,
    CheckReworkWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

# ---------------------------------------------------------------------------
# Mock activities
# ---------------------------------------------------------------------------

_files_touched_return: list[str] = []
_rework_update_calls: list[tuple[str, list[str], int]] = []


@activity.defn(name="check_files_touched_again")
async def mock_check_files(
    session_id: str,
    edited_files: list[str],
    after_timestamp: str,
    before_timestamp: str,
) -> list[str]:
    return _files_touched_return


@activity.defn(name="update_rework_rate")
async def mock_update_rework(
    session_id: str,
    files_touched_again: list[str],
    total_files: int,
) -> None:
    _rework_update_calls.append((session_id, files_touched_again, total_files))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_mocks() -> None:
    global _files_touched_return
    _files_touched_return = []
    _rework_update_calls.clear()


async def _run_workflow(
    env: WorkflowEnvironment,
    input: CheckReworkInput,
) -> CheckReworkOutput:
    """Helper to run the workflow with mock activities."""
    async with Worker(
        env.client,
        task_queue="test-queue",
        workflows=[CheckReworkWorkflow],
        activities=[mock_check_files, mock_update_rework],
    ):
        result = await env.client.execute_workflow(
            CheckReworkWorkflow.run,
            input,
            id="test-rework-check",
            task_queue="test-queue",
        )
    return result


class TestCheckReworkNoFilesTouched:
    """When no files are touched again, rework rate should be 0."""

    @pytest.mark.asyncio
    async def test_no_rework(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run_workflow(
                env,
                CheckReworkInput(
                    session_id="sess-1",
                    edited_files=["src/main.py", "src/utils.py"],
                    ended_at="2026-04-09T10:00:00+00:00",
                ),
            )

        assert result.session_id == "sess-1"
        assert result.files_touched_again == []
        assert result.rework_rate == 0.0
        assert len(_rework_update_calls) == 1
        assert _rework_update_calls[0] == ("sess-1", [], 2)


class TestCheckReworkHalfTouched:
    """When half the files are touched again, rework rate is 0.5."""

    @pytest.mark.asyncio
    async def test_half_rework(self) -> None:
        global _files_touched_return
        _files_touched_return = ["src/main.py"]

        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run_workflow(
                env,
                CheckReworkInput(
                    session_id="sess-2",
                    edited_files=["src/main.py", "src/utils.py"],
                    ended_at="2026-04-09T10:00:00+00:00",
                ),
            )

        assert result.session_id == "sess-2"
        assert result.files_touched_again == ["src/main.py"]
        assert result.rework_rate == 0.5
        assert len(_rework_update_calls) == 1
        assert _rework_update_calls[0] == ("sess-2", ["src/main.py"], 2)


class TestCheckReworkAllTouched:
    """When all files are touched again, rework rate is 1.0."""

    @pytest.mark.asyncio
    async def test_full_rework(self) -> None:
        global _files_touched_return
        _files_touched_return = ["src/main.py", "src/utils.py"]

        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run_workflow(
                env,
                CheckReworkInput(
                    session_id="sess-3",
                    edited_files=["src/main.py", "src/utils.py"],
                    ended_at="2026-04-09T10:00:00+00:00",
                ),
            )

        assert result.rework_rate == 1.0


class TestCheckReworkEmptyInput:
    """Edge case: empty edited files or ended_at — and neither is a rate of zero.

    Both of these assertions used to read ``== 0.0``, which encoded the defect as the
    specification (AF-374): a session nothing could be measured about scored the healthiest
    value the metric can take. They return ``None`` now, and for two different reasons that
    are worth keeping apart — an empty denominator, and a workflow that stopped before it
    could divide at all.
    """

    @pytest.mark.asyncio
    async def test_no_edited_files(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run_workflow(
                env,
                CheckReworkInput(
                    session_id="sess-empty",
                    edited_files=[],
                    ended_at="2026-04-09T10:00:00+00:00",
                ),
            )

        # The denominator is empty: the rate was computed over nothing.
        assert result.rework_rate is None, (
            "a session with no edited files was measured over nothing; 0.0 would report "
            "no rework at all for the sessions least is known about"
        )
        assert result.files_touched_again == []
        # No activities should be called for empty input
        assert len(_rework_update_calls) == 0

    @pytest.mark.asyncio
    async def test_no_ended_at(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            result = await _run_workflow(
                env,
                CheckReworkInput(
                    session_id="sess-no-end",
                    edited_files=["src/main.py"],
                    ended_at="",
                ),
            )

        # A different reason from the case above, and the same answer: this session DID
        # edit a file, so its denominator is 1 — but with no end timestamp the 24-hour
        # window cannot be built, so nothing was measured. "Not measured" and "measured,
        # nothing came back" must not both be 0.0.
        assert result.rework_rate is None
        assert len(_rework_update_calls) == 0
