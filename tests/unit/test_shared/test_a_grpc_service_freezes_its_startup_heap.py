"""Every gRPC service takes the objects of its start out of the garbage collector's walks (ADR-190).

A full collection walks every object the collector tracks, and a service's start leaves ~180 000
of them behind — modules, proto classes, the driver — that live as long as the process. Measured
2026-09-30 in a process serving graph-service's servicer while an analysis wrote: the longest step
of its event loop was ONE full collection, 96–205 ms, during which no caller was served.
`gc.freeze()` after the start moves them to the permanent generation, and a full collection then
walks only what was created since. `serve_grpc` is where every gRPC service of the repository
starts, so it is the one place the freeze has to be for all of them to have it.
"""

from __future__ import annotations

import asyncio
import gc
from collections.abc import Iterator

import pytest
from ai_council_shared.grpc_server import serve_grpc
from grpclib.health.service import Health

from tests.free_port import free_port


@pytest.fixture
def _unfrozen() -> Iterator[None]:
    gc.unfreeze()
    try:
        yield
    finally:
        gc.unfreeze()


async def _started(port: int) -> None:
    for _ in range(200):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.01)
            continue
        writer.close()
        await writer.wait_closed()
        return
    pytest.fail("serve_grpc never accepted a connection")


@pytest.mark.usefixtures("_unfrozen")
async def test_a_started_service_has_frozen_what_its_start_created() -> None:
    assert gc.get_freeze_count() == 0, "the control: nothing is frozen before the service starts"
    port = free_port()
    serving = asyncio.create_task(serve_grpc([Health()], host="127.0.0.1", port=port))
    try:
        await _started(port)
        assert gc.get_freeze_count() > 10_000, (
            "the service started without taking its start out of the collector's walks — every "
            "full collection then walks the whole heap while no caller is served"
        )
    finally:
        serving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await serving
