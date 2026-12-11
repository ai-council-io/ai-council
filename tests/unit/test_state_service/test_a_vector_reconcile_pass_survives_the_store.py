"""A vector reconcile pass comes back out of state-service as it went in (ADR-191).

Between the orchestrator's activity and the System Health page, a pass crosses one hop that is not
a proto: its per-collection tally is stored as JSONB and rebuilt on read. A field that hop drops is
a count the page shows as 0 — "nothing removed", "nothing skipped" — which is the one reading a
report of a cleanup must never invent. So the fields are taken from the generated message, every
one set to a value of its own, and the round trip goes through a real JSON encode and decode, as
the column does.

The servicer also refuses a pass without its times: a report whose start is 0 reads as "never ran"
to one reader and as 1970 to another.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetVectorReconcileRequest,
    VectorReconcileCollection,
    VectorReconcilePass,
)
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from state_service.models import VectorReconcile
from state_service.servicer import StateServiceImpl


def _every_field_set() -> VectorReconcileCollection:
    """One collection whose every field holds a value no other field holds."""
    values: dict[str, Any] = {}
    for number, field in enumerate(dataclasses.fields(VectorReconcileCollection), start=1):
        default = getattr(VectorReconcileCollection(), field.name)
        if isinstance(default, str):
            values[field.name] = f"value-{number}"
        elif isinstance(default, list):
            values[field.name] = [f"example-{number}-a", f"example-{number}-b"]
        else:
            values[field.name] = 1_000 + number
    return VectorReconcileCollection(**values)


class _Store:
    """Keeps what the servicer hands it the way the JSONB column would: through JSON."""

    def __init__(self) -> None:
        self.rows: list[VectorReconcile] = []
        self.record_vector_reconcile = AsyncMock(side_effect=self._record)
        self.get_vector_reconcile = AsyncMock(side_effect=self._get)

    async def _record(self, **kwargs: Any) -> None:  # noqa: ANN401
        collections = json.loads(json.dumps(kwargs.pop("collections")))
        self.rows.append(VectorReconcile(collections=collections, **kwargs))

    async def _get(self) -> tuple[VectorReconcile | None, VectorReconcile | None]:
        latest = self.rows[-1] if self.rows else None
        removal = next((row for row in reversed(self.rows) if row.removed), None)
        return latest, removal


def _pass(**overrides: Any) -> VectorReconcilePass:  # noqa: ANN401
    fields = {"started_at": 1_759_200_000, "finished_at": 1_759_200_041, "interval_seconds": 3_600,
              "failure": "architecture: a page could not be read", "collections": [_every_field_set()]}
    return VectorReconcilePass(**{**fields, **overrides})


def _left_at_default(message: Any) -> list[str]:  # noqa: ANN401
    """Fields a fixture leaves at their default — a loss of those would pass unseen."""
    blank = type(message)()
    return [f.name for f in dataclasses.fields(message) if getattr(message, f.name) == getattr(blank, f.name)]


def _over_the_wire(message: VectorReconcilePass) -> VectorReconcilePass:
    return VectorReconcilePass().parse(bytes(message))


@pytest.mark.asyncio
async def test_every_field_of_a_pass_comes_back() -> None:
    store = _Store()
    servicer = StateServiceImpl(store)  # type: ignore[arg-type]
    sent = _pass()
    assert _left_at_default(sent) == [] and _left_at_default(sent.collections[0]) == []

    await servicer.record_vector_reconcile(_over_the_wire(sent))
    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())

    assert report.reconciled
    assert report.latest.to_pydict() == sent.to_pydict()
    assert report.last_removal.to_pydict() == sent.to_pydict(), (
        "the pass removed points (removed_absent and removed_retired are set), so it is also the "
        "latest removal"
    )


@pytest.mark.asyncio
async def test_the_store_is_told_how_many_points_the_pass_removed() -> None:
    store = _Store()
    servicer = StateServiceImpl(store)  # type: ignore[arg-type]
    first = VectorReconcileCollection(name="code_elements", removed_absent=3, removed_retired=0)
    second = VectorReconcileCollection(name="architecture_insights", removed_absent=19,
                                       removed_retired=8)

    await servicer.record_vector_reconcile(_pass(collections=[first, second]))

    [row] = store.rows
    assert row.removed == 30
    assert row.started_at == datetime.fromtimestamp(1_759_200_000, UTC)
    assert row.finished_at == datetime.fromtimestamp(1_759_200_041, UTC)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("started_at", "finished_at"),
    [(0, 1_759_200_041), (1_759_200_041, 1_759_200_000)],
    ids=["no start", "finished before it started"],
)
async def test_a_pass_without_its_times_is_refused(started_at: int, finished_at: int) -> None:
    store = MagicMock()
    store.record_vector_reconcile = AsyncMock()
    servicer = StateServiceImpl(store)

    with pytest.raises(GRPCError) as refused:
        await servicer.record_vector_reconcile(_pass(started_at=started_at, finished_at=finished_at))

    assert refused.value.status == Status.INVALID_ARGUMENT
    assert "started_at" in str(refused.value.message)
    store.record_vector_reconcile.assert_not_called()


@pytest.mark.asyncio
async def test_a_reconcile_that_never_ran_says_so() -> None:
    servicer = StateServiceImpl(_Store())  # type: ignore[arg-type]

    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())

    assert report.reconciled is False


@pytest.mark.asyncio
async def test_a_pass_stored_before_a_field_was_retired_still_reads() -> None:
    """``skipped_active`` (field 7) was retired on 2026-09-30, when points of projects being
    analysed or purged began to be judged like any other; the stand already held two passes that
    carry it. A row keeps whatever it was written with, so a key the message no longer has is
    read past — and every field it does have comes back."""
    store = _Store()
    servicer = StateServiceImpl(store)  # type: ignore[arg-type]
    await servicer.record_vector_reconcile(_pass())
    store.rows[0].collections[0]["skippedActive"] = "96406"

    report = await servicer.get_vector_reconcile(GetVectorReconcileRequest())

    assert report.latest.to_pydict() == _pass().to_pydict()
