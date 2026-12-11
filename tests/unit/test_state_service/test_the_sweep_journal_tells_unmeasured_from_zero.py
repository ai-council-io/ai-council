"""The ADR-167/168 sweep counters keep "not measured" apart from "measured zero" through state-service.

A row written before migration 067 — or by a pass that failed before the step ran — never
measured how many anchors it re-admitted or how many deletions it deferred. If that absence
travels as 0, the screen says "checked, nothing to report" about passes nobody checked: the
exact defect the refused_tools journal shipped with and caught on its first live load.

So each hop is asked with both inputs: a value (including a real 0) must arrive as itself, and
an absence must arrive as an absence.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    BranchSyncRun as ProtoBranchSyncRun,
)
from ai_council_proto.ai_council.state.v1 import (
    RecordBranchSyncRunRequest,
)
from state_service.models import BranchSyncRun
from state_service.project_run_rpcs import _branch_sync_run_to_proto
from state_service.servicer import StateServiceImpl

_NOW = datetime(2026, 9, 25, 9, 0, tzinfo=UTC)
_COUNTERS = (
    "anchors_readmitted", "anchors_undecided", "deletions_deferred", "content_merges_unchecked",
)


def _row(**counters: int | None) -> BranchSyncRun:
    return BranchSyncRun(
        id="run-1", project_id="p-1", trigger="sweep", repos_synced=1,
        branches_upserted=0, edges_written=0, marked_deleted=0, overlays_ordered=0,
        overlays_rebuilt=0, overlays_deferred=0, overlays_dormant=0, overlays_inactive=0,
        nothing_to_sweep=False, branches_pending=0, converged=True, refused=[], errors=[],
        started_at=_NOW, finished_at=_NOW, **counters,
    )


def _wire(message: ProtoBranchSyncRun) -> ProtoBranchSyncRun:
    return ProtoBranchSyncRun().parse(bytes(message))


class TestTheRowReachesTheWireAsItIs:
    def test_measured_values_including_zero_arrive_as_themselves(self) -> None:
        run = _wire(_branch_sync_run_to_proto(_row(
            anchors_readmitted=20, anchors_undecided=0, deletions_deferred=138,
            content_merges_unchecked=7,
        )))

        assert (run.anchors_readmitted, run.anchors_undecided, run.deletions_deferred,
                run.content_merges_unchecked) == (20, 0, 138, 7)

    def test_a_row_that_never_measured_them_says_so(self) -> None:
        run = _wire(_branch_sync_run_to_proto(_row()))

        for name in _COUNTERS:
            assert getattr(run, name) is None, f"{name}: unmeasured read back as a number"


@pytest.mark.asyncio
class TestTheRecordReachesTheRepositoryAsItIs:
    async def _record(self, run: ProtoBranchSyncRun) -> dict[str, object]:
        repo = AsyncMock()
        repo.record_branch_sync_run = AsyncMock(return_value=_row())
        await StateServiceImpl(repo).record_branch_sync_run(
            RecordBranchSyncRunRequest().parse(bytes(RecordBranchSyncRunRequest(run=run))),
        )
        return repo.record_branch_sync_run.await_args.kwargs

    async def test_a_pass_that_measured_them_is_written_as_measured(self) -> None:
        kwargs = await self._record(ProtoBranchSyncRun(
            project_id="p-1", trigger="sweep",
            anchors_readmitted=3, anchors_undecided=0, deletions_deferred=5,
            content_merges_unchecked=0,
        ))

        assert (kwargs["anchors_readmitted"], kwargs["anchors_undecided"],
                kwargs["deletions_deferred"], kwargs["content_merges_unchecked"]) == (3, 0, 5, 0)

    async def test_a_pass_that_did_not_is_written_as_unmeasured(self) -> None:
        """A failed pass journals too (``_journal_failed_pass``); it never ran the step."""
        kwargs = await self._record(ProtoBranchSyncRun(project_id="p-1", trigger="sweep"))

        for name in _COUNTERS:
            assert kwargs[name] is None, f"{name}: an absent counter was written as a number"
