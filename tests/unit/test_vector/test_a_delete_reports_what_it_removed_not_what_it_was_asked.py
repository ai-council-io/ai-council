"""`delete_points` returns points actually removed, never ids submitted (AF-320).

## The failure this exists to make impossible

The orphaned-vector sweep resubmits its ENTIRE retired set on every run — that is what makes
it idempotent, and it is deliberate. So a count of submitted ids is a constant. Measured on
the live install 2026-08-24, two consecutive sweeps of the same project:

    run 1   log: "dropped 161 orphaned vector(s)"   collection fell by 43
    run 2   log: "dropped 161 orphaned vector(s)"   collection fell by 65

The true answer is 108 removed by run 1 and **0** by run 2. Both numbers were unreachable:
one because the repository returned `len(point_ids)`, the other because `wait=False` makes
the removal asynchronous, so the collection's own count lags the call that caused it.

The consequence is not a cosmetic log. Convergence is the ONE property a self-healing sweep
exists to demonstrate, an operator reads that line to decide whether the leak is closed, and
the metric was structurally incapable of ever saying "nothing left to do" — it would report
161 every night forever.

## Why the lookup must precede the delete

Asking afterwards is the same defect wearing a fix's clothes: with `wait=False` the points
are still there, and the answer would be the submitted count again by a longer route. The
ordering is therefore pinned as its own test, not left as an implementation detail.

## Why a partial input

On an input where every id exists, the broken version and the fixed one return the same
number. A gate built on that input is green against the defect it was written for — the
shape this project has been bitten by before. Every scenario here is one where the two
implementations MUST disagree, plus one control where they must agree.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from vector_service.repository import QdrantRepository

_SUBMITTED = [f"id-{n}" for n in range(10)]


def _client(*, present: list[str]) -> AsyncMock:
    """A stand whose collection holds exactly `present` of whatever is asked for."""
    client = AsyncMock()
    collections = AsyncMock()
    collections.collections = [type("C", (), {"name": KNOWLEDGE_COLLECTION})()]
    client.get_collections = AsyncMock(return_value=collections)
    client.retrieve = AsyncMock(
        return_value=[type("P", (), {"id": pid})() for pid in present],
    )
    return client


def _repo(client: AsyncMock) -> QdrantRepository:
    repo = QdrantRepository()
    repo._client = client  # type: ignore[assignment]  # noqa: SLF001 — the seam this file drives
    return repo


class TestTheCountIsWhatWasRemoved:
    @pytest.mark.asyncio
    async def test_a_partly_stale_set_reports_only_the_points_that_existed(self) -> None:
        """The live shape: more ids submitted than points held."""
        client = _client(present=_SUBMITTED[:4])
        removed = await _repo(client).delete_points(KNOWLEDGE_COLLECTION, _SUBMITTED)

        assert removed == 4, (
            "the sweep submits its whole retired set every run, so reporting the submitted "
            f"count ({len(_SUBMITTED)}) describes the request rather than its effect; got "
            f"{removed}"
        )

    @pytest.mark.asyncio
    async def test_a_converged_sweep_reports_zero(self) -> None:
        """The case the defect made unreachable, and the only one an operator needs."""
        client = _client(present=[])
        removed = await _repo(client).delete_points(KNOWLEDGE_COLLECTION, _SUBMITTED)

        assert removed == 0, (
            "a second sweep over an already-clean collection removes nothing, and saying so "
            f"is the whole point of the number; got {removed}"
        )

    @pytest.mark.asyncio
    async def test_a_fully_present_set_still_reports_all_of_them(self) -> None:
        """The control. Without it, a version that always returned 0 would pass both above."""
        client = _client(present=list(_SUBMITTED))
        removed = await _repo(client).delete_points(KNOWLEDGE_COLLECTION, _SUBMITTED)

        assert removed == len(_SUBMITTED), (
            f"every submitted id existed, so all of them were removed; got {removed}"
        )

    @pytest.mark.asyncio
    async def test_an_empty_request_touches_nothing(self) -> None:
        client = _client(present=[])
        assert await _repo(client).delete_points(KNOWLEDGE_COLLECTION, []) == 0
        client.retrieve.assert_not_awaited()
        client.delete.assert_not_awaited()


class TestTheLookupHappensFirst:
    @pytest.mark.asyncio
    async def test_the_points_are_counted_before_they_are_removed(self) -> None:
        """Asking after the delete would re-derive the submitted count via `wait=False`."""
        order: list[str] = []
        client = _client(present=_SUBMITTED[:3])
        client.retrieve = AsyncMock(
            side_effect=lambda **_: (
                order.append("retrieve"),
                [type("P", (), {"id": pid})() for pid in _SUBMITTED[:3]],
            )[1],
        )
        client.delete = AsyncMock(side_effect=lambda **_: order.append("delete"))

        await _repo(client).delete_points(KNOWLEDGE_COLLECTION, _SUBMITTED)

        assert order == ["retrieve", "delete"], (
            "the removal is asynchronous (`wait=False`), so a lookup placed after it reads a "
            f"store that still holds the points; order was {order}"
        )

    @pytest.mark.asyncio
    async def test_a_missing_collection_is_not_looked_up_at_all(self) -> None:
        client = _client(present=[])
        client.get_collections.return_value.collections = []

        assert await _repo(client).delete_points("__absent__", _SUBMITTED) == 0
        client.retrieve.assert_not_awaited()
        client.delete.assert_not_awaited()


class TestTheCountDescribesAnAppliedDelete:
    """The lookup is only honest if the delete is confirmed (AF-323).

    Narrowed from AF-320 by a reviewer who checked the structure rather than the comment.
    `len(present)` answers "how many of these ids existed a moment ago" — which, with a
    detached delete, is still a statement about the REQUEST: a removal Qdrant never applied
    would be reported as done, and the line would read exactly the same.

    The gap is smaller than AF-320's (the sweep is idempotent, so a failed removal shows up
    as a non-zero on the next run) but it is the same kind of statement, and it sits in the
    method whose whole purpose is now to report an effect.
    """

    @pytest.mark.asyncio
    async def test_the_delete_is_confirmed_before_the_count_is_returned(self) -> None:
        client = _client(present=_SUBMITTED[:2])
        await _repo(client).delete_points(KNOWLEDGE_COLLECTION, _SUBMITTED)

        assert client.delete.await_args is not None
        assert client.delete.await_args.kwargs.get("wait") is True, (
            "detached, the call returns before anything is applied, so the number describes "
            "what was asked for — the defect this method was just fixed for, one step "
            f"smaller; got wait={client.delete.await_args.kwargs.get('wait')!r}"
        )
