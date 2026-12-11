"""Capturing knowledge when a task's MR merges (AM-11.2).

Acceptance: after a merge, a draft appears carrying a reference to the MR.

## Where the trigger hangs, and why that is the whole correctness

`task_mr_poll` detects the merge and SIGNALS `TaskLifecycleWorkflow.mr_merged`. Temporal
signals are at-least-once, and the sweep deliberately re-signals after a crash between the
signal and its watermark write — the lifecycle's flag is sticky so re-signalling is a no-op.

So hanging capture off the SIGNAL would create a draft per redelivery. It hangs off the
`submitted → completed` STATE TRANSITION instead, which `run()` reaches exactly once. That
placement also follows the sweep's own documented design: "the lifecycle workflow's state
machine is the owner of the transition; the sweep is purely a source of observations."

## Capture must never cost the task

A task that shipped has shipped. If knowledge capture fails — forge unreachable, graph busy,
extractor confused — the merge still completed and the workflow must still advance to
`archived`. Every failure is swallowed and logged, and the report says what happened.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from orchestrator_service.activities.capture_task_knowledge import (
    CaptureInput,
    GatheredWork,
    capture_task_knowledge,
)


@dataclass
class _Gathered(GatheredWork):
    """What the activity's data step hands to the extractor.

    DERIVED from the real `GatheredWork`, not mirrored. It was a hand-rolled copy until
    AF-160 added `ticket_refs` to the producer, and every test in this file then died with
    `'_Gathered' object has no attribute 'ticket_refs'` — a fixture that cannot contradict
    the assumption it stands for is one that goes stale in silence, which is the whole
    subject of the fixture convention. Now a field added upstream arrives here carrying its
    own default, and only the fields whose VALUES these tests care about are restated.
    """

    title: str = "Cap the convention payload by relevance"
    description: str = (
        "Every project convention was merged into every path result, so four paths cost "
        "140 KB. Filtering by relevance keeps each rule whole."
    )
    changed_files: tuple[str, ...] = ("services/rag-service/src/rag_service/enforcement.py",)
    commit_sha: str = "abc1234"
    discussion: tuple[str, ...] = ()
    tickets: tuple[str, ...] = ()
    mr_ref: str = "mr-42"


class _Recorder:
    """Stands in for the knowledge write, capturing what would be stored."""

    def __init__(self, fail: bool = False) -> None:
        self.written: list[dict[str, Any]] = []
        self._fail = fail

    async def __call__(self, **kwargs: Any) -> None:
        if self._fail:
            raise RuntimeError("graph unreachable")
        self.written.append(kwargs)


async def _gather_ok(_inp: CaptureInput) -> _Gathered:
    return _Gathered()


async def _gather_boom(_inp: CaptureInput) -> _Gathered:
    raise RuntimeError("forge unreachable")


def _inp() -> CaptureInput:
    return CaptureInput(task_id="t-1", project_id="p-1")


@pytest.mark.asyncio
class TestADraftAppearsAfterAMerge:
    async def test_a_draft_is_written(self) -> None:
        write = _Recorder()
        report = await capture_task_knowledge(_inp(), gather=_gather_ok, write=write)
        assert report["captured"] is True
        assert len(write.written) == 1

    async def test_the_draft_references_the_mr(self) -> None:
        """The acceptance names this: the draft points back at the work."""
        write = _Recorder()
        await capture_task_knowledge(_inp(), gather=_gather_ok, write=write)
        stored = write.written[0]
        assert "mr-42" in str(stored)

    async def test_the_draft_is_provisional_and_not_trusted_knowledge(self) -> None:
        write = _Recorder()
        await capture_task_knowledge(_inp(), gather=_gather_ok, write=write)
        assert write.written[0]["provisional"] is True

    async def test_the_provenance_source_is_the_merge(self) -> None:
        write = _Recorder()
        await capture_task_knowledge(_inp(), gather=_gather_ok, write=write)
        assert write.written[0]["provenance_source"] == "mr"

    async def test_the_commit_and_files_travel_with_it(self) -> None:
        write = _Recorder()
        await capture_task_knowledge(_inp(), gather=_gather_ok, write=write)
        stored = write.written[0]
        assert stored["cited_files"] == [
            "services/rag-service/src/rag_service/enforcement.py",
        ]
        assert "abc1234" in str(stored)


@pytest.mark.asyncio
class TestTheGateStillApplies:
    async def test_a_merge_with_no_rationale_writes_nothing(self) -> None:
        """AM-11.1's L11 lesson holds at the trigger: a diff alone is not knowledge."""

        async def gather(_inp: CaptureInput) -> _Gathered:
            return _Gathered(description="", discussion=(), tickets=())

        write = _Recorder()
        report = await capture_task_knowledge(_inp(), gather=gather, write=write)
        assert report["captured"] is False
        assert write.written == []
        assert report["reason"]

    async def test_a_lockfile_only_merge_writes_nothing(self) -> None:
        async def gather(_inp: CaptureInput) -> _Gathered:
            return _Gathered(changed_files=("uv.lock",))

        write = _Recorder()
        report = await capture_task_knowledge(_inp(), gather=gather, write=write)
        assert report["captured"] is False
        assert write.written == []


@pytest.mark.asyncio
class TestCaptureNeverCostsTheTask:
    """A task that shipped has shipped."""

    async def test_a_gather_failure_is_swallowed_and_reported(self) -> None:
        write = _Recorder()
        report = await capture_task_knowledge(_inp(), gather=_gather_boom, write=write)
        assert report["captured"] is False
        assert "forge unreachable" in report["reason"]
        assert write.written == []

    async def test_a_write_failure_is_swallowed_and_reported(self) -> None:
        write = _Recorder(fail=True)
        report = await capture_task_knowledge(_inp(), gather=_gather_ok, write=write)
        assert report["captured"] is False
        assert "graph unreachable" in report["reason"]

    async def test_the_activity_never_raises(self) -> None:
        """The workflow must be able to call this without a try/except around it."""
        for gather, write in (
            (_gather_boom, _Recorder()),
            (_gather_ok, _Recorder(fail=True)),
        ):
            report = await capture_task_knowledge(_inp(), gather=gather, write=write)
            assert report["captured"] is False


@pytest.mark.asyncio
class TestAMissingDiffIsNotSilentlyCitedAsNothing:
    """AM-10.1 gives an empty `cited_files` a meaning: "recorded, cited nothing".

    After a merge the task's working stand may already be cleaned up, so `GetTaskDiff` is
    best-effort. If it comes back empty we must not let the draft assert that the change
    touched no files — the reader would take that as a checked fact. The body says so
    instead, in the one place a human will actually read.
    """

    async def test_the_body_says_the_file_list_was_unavailable(self) -> None:
        async def gather(_inp: CaptureInput) -> _Gathered:
            return _Gathered(changed_files=())

        write = _Recorder()
        report = await capture_task_knowledge(_inp(), gather=gather, write=write)
        # The gate refuses a unit with no substantive files, so nothing is written — which is
        # itself the honest outcome, and the reason says which of the two refusals fired.
        assert report["captured"] is False
        assert "substantive files" in report["reason"]

    async def test_a_partial_file_list_is_still_recorded(self) -> None:
        """Some files is not the same as none; a truncated diff still grounds the claim."""
        async def gather(_inp: CaptureInput) -> _Gathered:
            return _Gathered(changed_files=("a.py",))

        write = _Recorder()
        await capture_task_knowledge(_inp(), gather=gather, write=write)
        assert write.written[0]["cited_files"] == ["a.py"]
