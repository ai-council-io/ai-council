"""The task-local run persists its graph as the task's overlay (ADR-061 §4).

Until this landed the pipeline ran L1-L10 over the agent's work tree, formalised
a report out of it, and dropped the graph — while `visibility.read_layers`
already resolved a ``working`` layer for a task. A layer nothing ever filled.

The tests below fix the two halves that make the write meaningful: it happens at
all, and it is addressed to the TASK's overlay rather than anywhere else.
"""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.overlays import overlay_project_id, task_overlay_key
from analysis_worker import task_local

PID = "11111111-1111-1111-1111-111111111111"
TASK = "task-7"


class _Spy:
    def __init__(self) -> None:
        self.stored: dict[str, Any] | None = None
        self.calls = 0

    async def store(self, results: Any, **kwargs: Any) -> tuple[int, int]:
        self.calls += 1
        self.stored = {"results": results, **kwargs}
        return (3, 2)


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _Spy:
    s = _Spy()
    monkeypatch.setattr(task_local, "store_task_overlay", s.store)

    async def _analysis(**_kwargs: Any) -> dict[str, Any]:
        return {}

    async def _no_exclusions(_pid: str) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(task_local, "fetch_smell_exclusions", _no_exclusions)
    monkeypatch.setattr(
        "ai_council_plugins.runner.run_analysis_collected", _analysis,
    )
    monkeypatch.setattr(
        task_local, "build_task_report", lambda *_a, **_k: {"ok": True},
    )
    return s


async def _run(**over: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "task_id": TASK,
        "changed_paths": ["api/x.py"],
    }
    kwargs.update(over)
    return await task_local.run_task_local_report("/tmp/scratch", PID, **kwargs)


@pytest.mark.asyncio
class TestTheOverlayIsWritten:
    async def test_the_task_s_graph_is_stored(self, spy: _Spy) -> None:
        await _run()

        assert spy.calls == 1

    async def test_it_goes_to_the_task_s_own_overlay(self, spy: _Spy) -> None:
        """Not the branch's: a task stand holds changes nobody else has seen,
        and publishing them to the branch would show every reader of it work
        that was never committed (ADR-061 §4)."""
        await _run()

        assert spy.stored is not None
        assert spy.stored["overlay_id"] == overlay_project_id(
            PID, task_overlay_key(TASK),
        )

    async def test_only_the_changed_files_are_stored(self, spy: _Spy) -> None:
        """The overlay holds the DIFFERENCE, not the tree — a copy of the whole
        project per stand is not a design anyone can run (§5)."""
        await _run(changed_paths=["api/x.py", "api/y.py"])

        assert spy.stored is not None
        assert spy.stored["changed_paths"] == ["api/x.py", "api/y.py"]

    async def test_the_analysis_stays_under_the_real_project_id(
        self, spy: _Spy,
    ) -> None:
        """Re-addressing happens at the write. The report formalised from the
        same results is diffed against main's smells by base FQN."""
        await _run()

        assert spy.stored is not None
        assert spy.stored["project_id"] == PID

    async def test_the_report_is_still_returned(self, spy: _Spy) -> None:
        """The report is the caller's product; the overlay is a side effect and
        must never replace it."""
        assert await _run() == {"ok": True}


@pytest.mark.asyncio
class TestWhenNothingShouldBeWritten:
    async def test_a_caller_without_a_task_writes_nothing(self, spy: _Spy) -> None:
        """The phase invariant: every existing caller passes neither argument
        and must behave exactly as it did before."""
        await _run(task_id="")

        assert spy.calls == 0

    async def test_no_changed_paths_writes_nothing(self, spy: _Spy) -> None:
        """An empty diff is "nothing differs", not "everything does". Writing
        the whole tree because the diff came back empty is how a guard becomes
        the failure it guards against."""
        await _run(changed_paths=[])

        assert spy.calls == 0

    async def test_the_report_still_comes_back(self, spy: _Spy) -> None:
        assert await _run(task_id="") == {"ok": True}
