"""A transaction Neo4j refuses for want of memory is re-sent smaller.

2026-07-27, project huge-crm (11 724 files). Neo4j answered
``Neo.TransientError.General.MemoryPoolOutOfMemoryError`` — "allocation of an
extra 2.0 MiB would use more than the limit 537.6 MiB". Every writer in this
worker had the same shape: a fixed ``BATCH_SIZE`` loop with, at best, a retry
that replayed the identical batch. The ceiling does not move between attempts,
so identical replays could only fail identically; the external phase burned
both of its attempts and the source failed for good.

The size is now the thing that gives. Note what is NOT retried here: transport
blips belong to ``_with_store_retry`` (fresh channel), and a client fault must
never be re-attempted in ever smaller pieces — that would turn a bug into a
slow bug.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest
from analysis_worker.storage import MIN_BATCH_SIZE, send_in_batches
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


class _Recorder:
    """Records the size of every batch it is handed."""

    def __init__(self, *, fail_above: int | None = None, fail_with: Exception | None = None) -> None:
        self.sizes: list[int] = []
        self.received: list[int] = []
        self._fail_above = fail_above
        self._fail_with = fail_with

    async def __call__(self, chunk: Sequence[int]) -> None:
        if self._fail_with is not None:
            raise self._fail_with
        if self._fail_above is not None and len(chunk) > self._fail_above:
            raise GRPCError(
                GRPCStatus.RESOURCE_EXHAUSTED,
                "Neo.TransientError.General.MemoryPoolOutOfMemoryError: over the limit",
            )
        self.sizes.append(len(chunk))
        self.received.extend(chunk)


def _items(n: int) -> list[int]:
    return list(range(n))


@pytest.mark.asyncio
class TestHappyPath:
    async def test_everything_is_delivered_once(self) -> None:
        send = _Recorder()
        await send_in_batches(_items(2500), send, what="t", size=1000)
        assert send.sizes == [1000, 1000, 500]
        assert send.received == _items(2500)

    async def test_empty_input_sends_nothing(self) -> None:
        send = _Recorder()
        await send_in_batches([], send, what="t")
        assert send.sizes == []

    async def test_concurrency_still_covers_every_item(self) -> None:
        send = _Recorder()
        await send_in_batches(_items(2500), send, what="t", size=500, concurrency=3)
        assert sorted(send.received) == _items(2500)


@pytest.mark.asyncio
class TestMemoryPressure:
    async def test_batch_is_halved_until_it_fits(self) -> None:
        send = _Recorder(fail_above=300)
        await send_in_batches(_items(1200), send, what="t", size=1200)
        assert max(send.sizes) <= 300
        assert send.received == _items(1200)

    async def test_nothing_is_lost_when_the_size_changes_mid_run(self) -> None:
        """The slice that failed is replayed, not skipped — and MERGE makes a
        duplicated row harmless, so re-sending is always the safe direction."""
        send = _Recorder(fail_above=400)
        await send_in_batches(_items(3000), send, what="t", size=1600)
        assert sorted(set(send.received)) == _items(3000)

    async def test_concurrency_drops_to_one(self) -> None:
        """Concurrent transactions draw on the same pool, so sending four
        smaller batches at once would recreate the pressure we just relieved."""
        seen_concurrent: list[int] = []
        in_flight = 0

        async def _send(chunk: Sequence[int]) -> None:
            nonlocal in_flight
            in_flight += 1
            await asyncio.sleep(0)  # let siblings start before we look
            seen_concurrent.append(in_flight)
            in_flight -= 1
            if len(chunk) > 250:
                raise GRPCError(GRPCStatus.RESOURCE_EXHAUSTED, "over the limit")

        await send_in_batches(_items(1000), _send, what="t", size=500, concurrency=4)
        assert max(seen_concurrent) > 1, "the first window should have run concurrently"
        assert seen_concurrent[-1] == 1

    async def test_gives_up_at_the_floor_instead_of_splitting_forever(self) -> None:
        """A store that cannot take ``MIN_BATCH_SIZE`` rows is telling us about
        the deployment. Surface that instead of grinding down to size 1."""
        send = _Recorder(fail_above=1)
        with pytest.raises(GRPCError) as exc:
            await send_in_batches(_items(500), send, what="t", size=MIN_BATCH_SIZE * 2)
        assert exc.value.status is GRPCStatus.RESOURCE_EXHAUSTED


@pytest.mark.asyncio
class TestOtherFailuresPropagate:
    async def test_transport_failure_is_not_shrunk(self) -> None:
        """``_with_store_retry`` replays these on a fresh channel; shrinking
        would hide a dead connection behind a slow one."""
        send = _Recorder(fail_with=GRPCError(GRPCStatus.UNAVAILABLE, "half-open"))
        with pytest.raises(GRPCError) as exc:
            await send_in_batches(_items(10), send, what="t")
        assert exc.value.status is GRPCStatus.UNAVAILABLE

    async def test_client_fault_is_not_shrunk(self) -> None:
        send = _Recorder(fail_with=GRPCError(GRPCStatus.INVALID_ARGUMENT, "bad node"))
        with pytest.raises(GRPCError):
            await send_in_batches(_items(10), send, what="t")

    async def test_plain_exception_propagates(self) -> None:
        send = _Recorder(fail_with=ValueError("bug in node_row"))
        with pytest.raises(ValueError, match="bug in node_row"):
            await send_in_batches(_items(10), send, what="t")
