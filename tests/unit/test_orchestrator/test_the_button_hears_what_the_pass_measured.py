"""The button's answer carries every number the pass measured (ADR-167, ADR-168).

``sync_project_branches`` copies ``BranchSyncResult`` into ``SyncProjectBranchesResponse`` by hand,
field by field — the same shape of hop that has eaten fields in this project before. The fields the
two share are derived from the two classes, not listed here, so the next counter added to both
cannot be forgotten by the copy without this going red. The four ADR-167/168 counters are also asked
with nothing measured: absent on the wire, never a 0 that claims a check ran.
"""
from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.orchestrator.v1 import (
    SyncProjectBranchesRequest,
    SyncProjectBranchesResponse,
)
from orchestrator_service.activities.sync_branches import BranchSyncResult
from orchestrator_service.servicer import OrchestratorServiceImpl

pytestmark = pytest.mark.asyncio

PID = "11111111-1111-1111-1111-111111111111"
_COUNTERS = (
    "anchors_readmitted", "anchors_undecided", "deletions_deferred", "content_merges_unchecked",
)


async def _answer(result: BranchSyncResult) -> SyncProjectBranchesResponse:
    handle = MagicMock()
    handle.result = AsyncMock(return_value=result)
    handle.result_run_id = "run-1"
    client = MagicMock()
    client.start_workflow = AsyncMock(return_value=handle)
    servicer = OrchestratorServiceImpl(temporal_client=client)  # type: ignore[arg-type]
    response = await servicer.sync_project_branches(
        SyncProjectBranchesRequest(project_id=PID, timeout_seconds=5),
    )
    # Through the wire bytes, as the gateway reads it.
    return SyncProjectBranchesResponse().parse(bytes(response))


def _shared() -> list[str]:
    produced = {f.name for f in dataclasses.fields(BranchSyncResult)}
    carried = {f.name for f in dataclasses.fields(SyncProjectBranchesResponse)}
    return sorted(produced & carried)


async def test_every_field_both_sides_name_reaches_the_button() -> None:
    shared = _shared()
    # A floor on the derived population: a broken derivation must not pass by finding nothing.
    assert set(_COUNTERS) <= set(shared)
    values: dict[str, Any] = {}
    for position, name in enumerate(shared, start=1):
        default = getattr(BranchSyncResult(), name)
        if isinstance(default, bool):
            values[name] = not default
        elif isinstance(default, list):
            values[name] = [f"{name}-line"]
        else:  # an int, or an unmeasured None
            values[name] = 100 + position

    answer = await _answer(BranchSyncResult(**values))

    for name in shared:
        got = getattr(answer, name)
        assert (list(got) if isinstance(got, list) else got) == values[name], (
            f"{name} did not reach the button's answer"
        )


async def test_a_counter_nobody_measured_stays_absent() -> None:
    answer = await _answer(BranchSyncResult(repos_synced=1))
    for name in _COUNTERS:
        assert getattr(answer, name) is None, f"{name}: 'not measured' became a number"


async def test_a_measured_zero_stays_zero() -> None:
    answer = await _answer(BranchSyncResult(
        repos_synced=1, anchors_readmitted=0, anchors_undecided=0, deletions_deferred=0,
        content_merges_unchecked=0,
    ))
    for name in _COUNTERS:
        assert getattr(answer, name) == 0, f"{name}: a measured 0 was lost"
