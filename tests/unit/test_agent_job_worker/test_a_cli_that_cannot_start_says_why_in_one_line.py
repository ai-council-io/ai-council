"""A CLI the runner cannot start says why in one line — a traceback is for the cause nobody named.

2026-10-23 08:51:05, the host worker's log: a knowledge-review correction spawned ``claude`` in the
checkout of a run whose workflow had already removed it, and the runner logged the whole
``FileNotFoundError`` traceback — Python's frames down to ``_execute_child`` — for a cause one line
names exactly. The causes of a failed spawn this runner can tell apart are three: the working
directory is gone, the binary is not there, the binary will not execute. Each is a fact with an
owner (the run that removed the directory, the operator's install) and gets its sentence. An
``OSError`` none of them explains keeps the traceback: that is the case it is for.
"""

from __future__ import annotations

import errno
import logging
import stat
from pathlib import Path

import pytest
from agent_job_worker import agent_runner


async def _spawn(cli: str, cwd: str) -> agent_runner.AgentOutcome:
    return await agent_runner._spawn_agent(  # noqa: SLF001 — the spawn is the subject
        claude_binary=cli, model="m", cwd=cwd, prompt="p", timeout_seconds=5, label="short: 1 task",
    )


def _tracebacks(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.exc_info]


@pytest.fixture
def cli(tmp_path: Path) -> Path:
    path = tmp_path / "claude"
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.asyncio
async def test_a_working_directory_that_is_gone_is_named_without_a_traceback(
    cli: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    gone = tmp_path / "review-checkouts" / "removed-by-its-run"
    caplog.set_level(logging.DEBUG, logger="agent_job_worker")

    outcome = await _spawn(str(cli), str(gone))

    assert not outcome.ok
    assert str(gone) in outcome.error and "does not exist" in outcome.error, outcome.error
    assert not _tracebacks(caplog), _tracebacks(caplog)
    assert any(str(gone) in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.asyncio
async def test_a_binary_that_is_not_there_is_named_without_a_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    missing = tmp_path / "bin" / "claude"
    caplog.set_level(logging.DEBUG, logger="agent_job_worker")

    outcome = await _spawn(str(missing), str(tmp_path))

    assert not outcome.ok
    assert str(missing) in outcome.error and "not found" in outcome.error, outcome.error
    assert not _tracebacks(caplog), _tracebacks(caplog)


@pytest.mark.asyncio
async def test_a_binary_that_will_not_execute_is_named_without_a_traceback(
    cli: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    cli.chmod(stat.S_IRUSR)
    caplog.set_level(logging.DEBUG, logger="agent_job_worker")

    outcome = await _spawn(str(cli), str(tmp_path))

    assert not outcome.ok
    assert str(cli) in outcome.error and "cannot be executed" in outcome.error, outcome.error
    assert not _tracebacks(caplog), _tracebacks(caplog)


@pytest.mark.asyncio
async def test_a_failure_no_known_cause_explains_keeps_its_traceback(
    cli: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: the sentence is for causes the runner can name; the rest keep what a reader
    needs to find theirs."""
    async def _too_big(*_argv: object, **_kwargs: object) -> object:
        raise OSError(errno.E2BIG, "Argument list too long")

    monkeypatch.setattr(agent_runner.asyncio, "create_subprocess_exec", _too_big)
    caplog.set_level(logging.DEBUG, logger="agent_job_worker")

    outcome = await _spawn(str(cli), str(tmp_path))

    assert not outcome.ok
    assert "Argument list too long" in outcome.error
    assert _tracebacks(caplog), "an unexplained spawn failure lost its traceback"
