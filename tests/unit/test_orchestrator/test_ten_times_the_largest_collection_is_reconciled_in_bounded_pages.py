"""The vector index reconcile at ten times the largest collection measured (ADR-191).

What grows: the points of a collection (`tests/scale_profile.py`, `LARGEST_VECTOR_COLLECTION_POINTS`
— `code_elements` on the local stand, 2026-09-30), linearly. A pass reads every point, so what
the size multiplies is the NUMBER of calls — a scroll page and a source request per page, a
recheck and a delete per batch of candidates — and the time the pass runs. Nothing about one
call may grow with the collection: that is what this pins, at 4 272 930 points.

The doubles hold the bounds the real services hold: vector-service returns at most its page
ceiling (`_SCROLL_PAGE_SIZE_MAX`) whatever is asked, as one document through the shared codec,
and graph-service refuses more than `VECTOR_SOURCES_MAX` FQNs. Pages are generated as they are
asked for — the collection is never in memory at once, as it is not in the activity.

The shape: a collection one per cent of whose points name nothing — scattered, the residue of a
project deleted before its purge took its vectors (ADR-180) — so every recheck batch fills and
the deletes run all through the scroll, where a deletion must not move the cursor.

Seen red: with the page asked for above graph-service's bound (`RECONCILE_PAGE_SIZE = 6_000`)
every page's source request is refused and nothing is judged; with every candidate held for
one recheck (`RECHECK_BATCH = 10**9`) the recheck of 42 729 FQNs is refused and nothing is
removed. What this cannot say is how long a real page takes — that is a property of Qdrant and
Neo4j, measured on the live pass and written beside `VECTOR_RECONCILE_BUDGET_S`.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.graph.v1 import VectorSourcesResponse
from ai_council_proto.ai_council.state.v1 import (
    GetVectorReconcileResponse,
    ListProjectsResponse,
    VectorReconcilePass,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsResponse,
    ScrollPointsResponse,
)
from ai_council_shared.vector_collections import CODE_ELEMENTS
from ai_council_shared.vector_scroll import PointRow, encode_point_rows
from graph_service.domain.vector_sources import VECTOR_SOURCES_MAX
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from orchestrator_service.activities import vector_reconcile
from temporalio.testing import ActivityEnvironment
from vector_service.servicer import _SCROLL_PAGE_SIZE_MAX

from tests.scale_profile import HEADROOM, LARGEST_VECTOR_COLLECTION_POINTS

PID = "44444444-4444-4444-4444-444444444444"
POINTS = LARGEST_VECTOR_COLLECTION_POINTS * HEADROOM
#: One point in a hundred names nothing — see the module docstring for why.
ORPHAN_EVERY = 100


def _fqn(i: int) -> str:
    return f"{PID}::python_function/pkg{i // 1_000}/mod.f{i}"


def _gone(i: int) -> bool:
    return i % ORPHAN_EVERY == 0


class _Collection:
    """`code_elements` at ten times its measured size, served the way vector-service serves it."""

    def __init__(self) -> None:
        self.scrolls = 0
        self.largest_asked = 0
        self.deleted: set[str] = set()
        self.largest_delete = 0

    async def scroll_points(self, request: Any, **_kw: Any) -> ScrollPointsResponse:  # noqa: ANN401
        if request.collection_name != CODE_ELEMENTS:
            return ScrollPointsResponse(rows=encode_point_rows([]))
        self.scrolls += 1
        self.largest_asked = max(self.largest_asked, request.page_size)
        size = min(request.page_size or 1_000, _SCROLL_PAGE_SIZE_MAX)
        start = int(request.page_offset or 0)
        end = min(start + size, POINTS)
        return ScrollPointsResponse(
            rows=encode_point_rows(
                PointRow(id=str(i), fqn=_fqn(i), project_id=PID, label="Function")
                for i in range(start, end) if str(i) not in self.deleted
            ),
            next_page_offset=str(end) if end < POINTS else "",
        )

    async def delete_points(self, request: Any, **_kw: Any) -> DeletePointsResponse:  # noqa: ANN401
        self.largest_delete = max(self.largest_delete, len(request.point_ids))
        self.deleted.update(request.point_ids)
        return DeletePointsResponse(deleted_count=len(request.point_ids))


class _Graph:
    def __init__(self) -> None:
        self.asks = 0
        self.largest_ask = 0

    async def vector_sources(self, request: Any, **_kw: Any) -> VectorSourcesResponse:  # noqa: ANN401
        fqns = list(request.fqns)
        if len(fqns) > VECTOR_SOURCES_MAX:
            raise GRPCError(Status.INVALID_ARGUMENT, f"{len(fqns)} FQNs, at most {VECTOR_SOURCES_MAX}")
        self.asks += 1
        self.largest_ask = max(self.largest_ask, len(fqns))
        return VectorSourcesResponse(
            absent=[fqn for fqn in fqns if _gone(int(fqn.rsplit(".f", 1)[1]))],
        )


class _State:
    def __init__(self) -> None:
        self.recorded: list[VectorReconcilePass] = []

    async def list_projects(self, request: Any, **_kw: Any) -> ListProjectsResponse:  # noqa: ANN401
        """No project to refresh knowledge for: this test is about the points' pages."""
        return ListProjectsResponse(pagination=PaginatedResponse(
            total=0, page=request.pagination.page, page_size=request.pagination.page_size,
        ))

    async def get_vector_reconcile(self, _request: Any, **_kw: Any) -> GetVectorReconcileResponse:  # noqa: ANN401
        return GetVectorReconcileResponse(reconciled=bool(self.recorded))

    async def record_vector_reconcile(self, request: VectorReconcilePass, **_kw: Any) -> None:  # noqa: ANN401
        self.recorded.append(request)


@contextmanager
def _peers(monkeypatch: pytest.MonkeyPatch, **by_class: Any) -> Iterator[None]:  # noqa: ANN401
    def fake_create_stub(stub_cls: type, _host: str, **_kwargs: Any) -> tuple[Any, MagicMock]:  # noqa: ANN401
        return by_class[stub_cls.__name__], MagicMock()

    monkeypatch.setattr(vector_reconcile, "create_stub", fake_create_stub)
    monkeypatch.setattr(vector_reconcile, "close_channel_safely", AsyncMock())
    monkeypatch.setattr(vector_reconcile, "RECHECK_AFTER_S", 0.0)
    yield


@pytest.mark.asyncio
async def test_ten_times_the_largest_collection_is_read_in_bounded_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection, graph, state = _Collection(), _Graph(), _State()

    with _peers(monkeypatch, VectorServiceStub=collection, GraphServiceStub=graph,
                StateServiceStub=state, RagServiceStub=AsyncMock()):
        result = await ActivityEnvironment().run(vector_reconcile.reconcile_vector_index)

    [recorded] = state.recorded
    [code] = [c for c in recorded.collections if c.name == CODE_ELEMENTS]
    orphans = math.ceil(POINTS / ORPHAN_EVERY)
    assert recorded.failure == "", recorded.failure
    assert (code.scanned, code.removed_absent, code.kept) == (POINTS, orphans, POINTS - orphans), (
        "every point was looked at once, every orphan removed, every live point kept"
    )
    assert (code.unreadable_pages, code.not_removed) == (0, 0)
    assert result.removed == orphans

    pages = math.ceil(POINTS / vector_reconcile.RECONCILE_PAGE_SIZE)
    rechecks = math.ceil(orphans / vector_reconcile.RECHECK_BATCH)
    assert collection.scrolls == pages, "one scroll per page, and the cursor never skipped or repeated one"
    assert graph.asks == pages + rechecks, "one source request per page, one per recheck batch"
    assert collection.largest_asked <= _SCROLL_PAGE_SIZE_MAX
    assert graph.largest_ask <= VECTOR_SOURCES_MAX
    assert collection.largest_delete <= vector_reconcile.RECHECK_BATCH
    assert len(collection.deleted) == orphans
