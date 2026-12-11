"""Every field of a pass's report reaches the journal row, and "not measured" stays so (ADR-167).

``record_branch_sync_run`` copies ``BranchSyncRunReport`` into the state-service message by
hand, field by field. A field added to the report and not to that copy is dropped with no error
anywhere: the workflow measured it, the admin screen shows the column, and every row reads
"not measured". The expectations are derived from the report dataclass, not listed here, so a
fifth counter cannot be forgotten by this file the way it could be forgotten by the copy.

The four ADR-167/168 counters are asked twice: with numbers (including a real 0) they arrive as
themselves; left at their default they arrive ABSENT on the wire — the failed-pass path journals
a report that never ran the steps, and a 0 there would claim it had.
"""
from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from ai_council_proto.ai_council.state.v1 import RecordBranchSyncRunRequest
from orchestrator_service.activities import branch_sync_runs
from orchestrator_service.activities.branch_sync_runs import (
    BranchSyncRunReport,
    record_branch_sync_run,
)

_COUNTERS = (
    "anchors_readmitted", "anchors_undecided", "deletions_deferred", "content_merges_unchecked",
)
#: Carried under a different shape on purpose: ISO strings become wire timestamps.
_CONVERTED = {"started_at", "finished_at"}


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[RecordBranchSyncRunRequest] = []

    async def record_branch_sync_run(self, request: RecordBranchSyncRunRequest) -> object:
        # Through the wire bytes, as state-service would read it.
        self.sent.append(RecordBranchSyncRunRequest().parse(bytes(request)))
        return object()


async def _record(report: BranchSyncRunReport, monkeypatch: pytest.MonkeyPatch) -> Any:
    recorder = _Recorder()

    class _Channel:
        def close(self) -> None: ...

    monkeypatch.setattr(branch_sync_runs, "create_stub", lambda *_a, **_k: (recorder, _Channel()))
    assert await record_branch_sync_run(report) is True
    return recorder.sent[0].run


def _distinct_report() -> BranchSyncRunReport:
    """A report whose every field holds a value no default could produce."""
    values: dict[str, Any] = {}
    for position, f in enumerate(dataclasses.fields(BranchSyncRunReport), start=1):
        if f.name in _CONVERTED:
            values[f.name] = "2026-09-25T09:00:00+00:00"
        elif f.name in {"refused", "errors"}:
            values[f.name] = [f"{f.name}-line"]
        elif f.name in {"project_id", "trigger"}:
            values[f.name] = f"{f.name}-value"
        elif f.name in {"nothing_to_sweep", "converged"}:
            values[f.name] = f.name == "nothing_to_sweep"  # the non-default of each
        else:
            values[f.name] = 100 + position
    return BranchSyncRunReport(**values)


@pytest.mark.asyncio
async def test_every_report_field_reaches_the_row(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _distinct_report()
    run = await _record(report, monkeypatch)

    for f in dataclasses.fields(BranchSyncRunReport):
        if f.name in _CONVERTED:
            assert getattr(run, f.name) is not None, f"{f.name} did not reach the row"
            continue
        sent = getattr(run, f.name)
        if isinstance(sent, list):
            sent = list(sent)
        assert sent == getattr(report, f.name), f"{f.name} did not reach the row as reported"


@pytest.mark.asyncio
async def test_a_measured_zero_arrives_as_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    run = await _record(
        BranchSyncRunReport(
            project_id="p", anchors_readmitted=0, anchors_undecided=0, deletions_deferred=0,
            content_merges_unchecked=0,
        ),
        monkeypatch,
    )
    for name in _COUNTERS:
        assert getattr(run, name) == 0, f"{name}: a measured 0 was lost"


@pytest.mark.asyncio
async def test_an_unmeasured_counter_arrives_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    run = await _record(BranchSyncRunReport(project_id="p", errors=["pass died"]), monkeypatch)
    for name in _COUNTERS:
        assert getattr(run, name) is None, f"{name}: 'not measured' was written as a number"


@pytest.mark.asyncio
async def test_a_report_without_times_still_lands(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_ts`` answers ``None`` for an empty moment, and the message refuses ``None``: passed
    straight through, the row failed validation and the pass vanished from the journal with a
    warning. The fields are left unset instead."""
    run = await _record(BranchSyncRunReport(project_id="p", started_at=""), monkeypatch)
    assert run.project_id == "p"
