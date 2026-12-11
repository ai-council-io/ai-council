"""A cancelled seed activity stops — it does not turn its own cancellation into an answer.

``seed_knowledge_from_history`` waited on git with ``except (TimeoutError, asyncio.CancelledError)``
in two places. ``asyncio.wait_for`` raises ``TimeoutError`` on its own deadline and
``CancelledError`` only when the SURROUNDING task is cancelled — which, inside a Temporal activity,
is Temporal cancelling the activity (its ``start_to_close`` ran out, its heartbeat went quiet, its
workflow was cancelled). Catching it there turned that decision into something else:

* ``_git_show_names`` returned ``None`` — "git had no answer" — and the caller went on to the next
  candidate repository. The cancellation request is consumed by the swallow, so every later
  ``await`` proceeds normally: the activity kept working after Temporal had given up on it.
* ``_git_log_units`` raised ``LocalHistoryUnreadableError``, which nothing in the orchestrator
  catches, so a cancellation left the activity as a FAILURE with the wrong cause.

The child is a real ``sleep`` so the wait is genuinely in progress when the task is cancelled; the
reaping of it is ``reaped``'s job and is asserted here only as the other half of "it stopped".
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from orchestrator_service.activities import seed_knowledge_from_history as mod

from tests.waiting import wait_until

_REAL_SPAWN = asyncio.create_subprocess_exec


class _SlowGit:
    """Stands in for the git binary: whatever was asked, a child that will not finish soon."""

    def __init__(self) -> None:
        self.spawned: list[asyncio.subprocess.Process] = []

    async def __call__(self, *_args: Any, **kwargs: Any) -> asyncio.subprocess.Process:  # noqa: ANN401
        proc = await _REAL_SPAWN("sleep", "30", **kwargs)
        self.spawned.append(proc)
        return proc


@pytest.fixture
def slow_git(monkeypatch: pytest.MonkeyPatch) -> _SlowGit:
    fake = _SlowGit()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return fake


async def _cancel_while_waiting(coro: Any, slow_git: _SlowGit) -> asyncio.Task[Any]:  # noqa: ANN401
    task = asyncio.create_task(coro)
    # The stand-in is a real fork and exec, which a loaded machine slows far more than this loop.
    await wait_until(
        lambda: bool(slow_git.spawned),
        "the git stand-in to be started — without it the wait under test is never reached",
        evidence=lambda: task,
    )
    await asyncio.sleep(0.05)
    task.cancel()
    return task


@pytest.mark.asyncio
class TestACancelledSeedStops:
    async def test_asking_git_for_a_commits_files(self, slow_git: _SlowGit, tmp_path: Path) -> None:
        task = await _cancel_while_waiting(mod._git_show_names(tmp_path, "a" * 40), slow_git)  # noqa: SLF001

        with pytest.raises(asyncio.CancelledError):
            await task

        assert slow_git.spawned[0].returncode is not None, "the child must be reaped, not left running"

    async def test_listing_local_history(self, slow_git: _SlowGit, tmp_path: Path) -> None:
        task = await _cancel_while_waiting(mod._git_log_units(tmp_path, 0, 10), slow_git)  # noqa: SLF001

        with pytest.raises(asyncio.CancelledError):
            await task

        assert slow_git.spawned[0].returncode is not None

    async def test_control_a_timeout_is_still_an_answer(
        self, slow_git: _SlowGit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The other exception the old handler caught keeps its meaning: git that runs out of its
        own time is "no answer" for one commit's files — not a cancellation of the seed."""
        monkeypatch.setattr(mod, "_GIT_SHOW_TIMEOUT_S", 0.2)

        assert await mod._git_show_names(tmp_path, "a" * 40) is None  # noqa: SLF001
