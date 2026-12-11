"""Tests for the ``RunPreCommitCheck`` agent handler (T8.2.d.2.d).

Real ``sh -c`` execution in a tmp task dir — exit codes + output capture +
validation. A non-zero exit is a normal result, NOT an outcome error.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import RunPreCommitCheckRequest
from council_agent.handlers.run_precommit_check import run_precommit_check


@pytest.fixture
def task_dir(tmp_path: Path) -> Path:
    """Create ``<work_dir>/task-task-123`` so the handler accepts it."""
    (tmp_path / "task-task-123").mkdir()
    return tmp_path


def _req(**over: object) -> RunPreCommitCheckRequest:
    base: dict[str, object] = {"task_id": "task-123", "command": "true"}
    base.update(over)
    return RunPreCommitCheckRequest(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestRunPreCommitCheck:
    async def test_clean_command_exit_zero(self, task_dir: Path) -> None:
        outcome = await run_precommit_check(
            _req(command="echo all good"), work_dir=task_dir,
        )
        assert outcome.error == ""
        assert outcome.response.exit_code == 0
        assert "all good" in outcome.response.output

    async def test_nonzero_exit_is_normal_result_not_error(self, task_dir: Path) -> None:
        # A failing lint/test run: non-zero exit + output, but NO outcome.error.
        outcome = await run_precommit_check(
            _req(command="echo problem here; exit 3"), work_dir=task_dir,
        )
        assert outcome.error == ""
        assert outcome.response.exit_code == 3
        assert "problem here" in outcome.response.output

    async def test_shell_features_work(self, task_dir: Path) -> None:
        # `&&` / pipes require sh -c, not argv.
        outcome = await run_precommit_check(
            _req(command="echo one && echo two"), work_dir=task_dir,
        )
        assert outcome.response.exit_code == 0
        assert "one" in outcome.response.output
        assert "two" in outcome.response.output

    async def test_runs_in_task_dir(self, task_dir: Path) -> None:
        outcome = await run_precommit_check(
            _req(command="pwd"), work_dir=task_dir,
        )
        assert str((task_dir / "task-task-123").resolve()) in outcome.response.output

    async def test_empty_command_rejected(self, task_dir: Path) -> None:
        outcome = await run_precommit_check(_req(command="  "), work_dir=task_dir)
        assert "command is required" in outcome.error

    async def test_bad_task_id_rejected(self, task_dir: Path) -> None:
        outcome = await run_precommit_check(_req(task_id="../escape"), work_dir=task_dir)
        assert outcome.error != ""

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        outcome = await run_precommit_check(_req(), work_dir=tmp_path)
        assert "does not exist" in outcome.error

    async def test_large_output_does_not_deadlock_and_is_capped(
        self, task_dir: Path,
    ) -> None:
        # Emit ~1 MiB (well past the OS pipe buffer + the 256 KiB cap). The
        # drain-and-discard read must not deadlock on proc.wait(); output is
        # capped + marked truncated.
        cmd = "yes ABCDEFGHIJ | head -c 1000000"
        outcome = await run_precommit_check(_req(command=cmd), work_dir=task_dir)
        assert outcome.error == ""
        assert outcome.response.exit_code == 0
        # Kept ≤ cap (+ the truncation marker), NOT the full 1 MiB.
        assert len(outcome.response.output) <= 256 * 1024 + 64
        assert "[truncated]" in outcome.response.output

    async def test_timeout_kills_and_returns_124(
        self, task_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A command that would hang forever (no output, never exits) must be
        # bounded — shrink the timeout so the test is fast.
        import council_agent.handlers.run_precommit_check as mod

        monkeypatch.setattr(mod, "_DEFAULT_CHECK_TIMEOUT_SECONDS", 0.3)
        outcome = await run_precommit_check(
            _req(command="sleep 30"), work_dir=task_dir,
        )
        assert outcome.error == ""  # timeout is a result, not an outcome error
        assert outcome.response.exit_code == 124  # noqa: PLR2004
        assert "timed out" in outcome.response.output
