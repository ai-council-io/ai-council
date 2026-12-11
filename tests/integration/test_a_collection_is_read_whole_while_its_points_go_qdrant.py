"""On a real Qdrant: a collection is read whole, page by page, while points of it are deleted (ADR-191).

The vector index reconcile deletes the points it has judged gone in the middle of its scroll — a
recheck batch fills, is confirmed and deleted, and the scroll goes on from its cursor. Whether that
can skip a point is a property of Qdrant's cursor, not of the activity: the cursor is the id the next
page starts at, so a delete BEHIND it must not move it, and one AHEAD of it (a writer pruning
concurrently) only removes that point from what is still to come. A double cannot answer that, so
the real vector-service servicer pages a real collection here, through the same codec the reconcile
decodes with.

Planted: 2 500 points with ids in a known order, every fifth without an FQN. While paging, every
seventh point of each page just read is deleted, as the reconcile would, and after the first page
twenty points not yet read are deleted, as a concurrent writer would. The claim: every point that
was never deleted is seen exactly once, no page exceeds its size, and the cursor ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.vector.v1 import ScrollPointsRequest, ScrollPointsResponse
from ai_council_shared.vector_scroll import decode_point_rows
from qdrant_client import AsyncQdrantClient
from vector_service.repository import QdrantRepository
from vector_service.servicer import VectorServiceImpl

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer

pytestmark = pytest.mark.integration

COLLECTION = "reconcile_scroll_probe"
POINTS = 2_500
PAGE = 300
PID = "33333333-3333-3333-3333-333333333333"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(qdrant_container: DockerContainer,
         event_loop: asyncio.AbstractEventLoop) -> Generator[QdrantRepository, None, None]:
    host, port = qdrant_container.get_container_host_ip(), qdrant_container.get_exposed_port(6333)
    repository = QdrantRepository(client=AsyncQdrantClient(url=f"http://{host}:{port}", timeout=30))
    yield repository
    with contextlib.suppress(Exception):
        event_loop.run_until_complete(repository.delete_collection(COLLECTION))
    event_loop.run_until_complete(repository.close())


def _id(i: int) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"reconcile-scroll/{i}"))


async def _plant(repo: QdrantRepository) -> None:
    await repo.ensure_collection(COLLECTION, vector_size=4)
    payloads = [
        {"fqn": "" if i % 5 == 0 else f"{PID}::python_function/m{i}.f", "project_id": PID,
         "label": "Function"}
        for i in range(POINTS)
    ]
    await repo.upsert(COLLECTION, [[0.1, 0.2, 0.3, 0.4]] * POINTS, payloads,
                      ids=[_id(i) for i in range(POINTS)])


async def _read_whole(repo: QdrantRepository) -> tuple[list[str], set[str], int]:
    servicer = VectorServiceImpl(repo, MagicMock())
    seen: list[str] = []
    deleted: set[str] = set()
    largest_page = 0
    offset = ""
    ahead_deleted = False
    while True:
        response = await servicer.scroll_points(ScrollPointsRequest(
            collection_name=COLLECTION, page_size=PAGE, page_offset=offset,
        ))
        page = decode_point_rows(ScrollPointsResponse().parse(bytes(response)).rows)
        largest_page = max(largest_page, len(page))
        seen.extend(point.id for point in page)
        behind = [point.id for index, point in enumerate(page) if index % 7 == 0]
        await repo.delete_points(COLLECTION, behind)
        deleted.update(behind)
        if not ahead_deleted:
            # A concurrent writer removes points the scroll has not reached yet.
            unread = sorted({_id(i) for i in range(POINTS)} - set(seen))[:20]
            await repo.delete_points(COLLECTION, unread)
            deleted.update(unread)
            ahead_deleted = True
        if not response.next_page_offset:
            return seen, deleted, largest_page
        offset = response.next_page_offset


def test_every_point_never_deleted_is_seen_once(
    repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    event_loop.run_until_complete(_plant(repo))

    seen, deleted, largest_page = event_loop.run_until_complete(_read_whole(repo))

    every = {_id(i) for i in range(POINTS)}
    assert len(seen) == len(set(seen)), "a point was read twice"
    assert every - deleted <= set(seen), (
        f"{len(every - deleted - set(seen))} points that were never deleted were skipped by the scroll"
    )
    assert largest_page <= PAGE
    assert len(seen) < POINTS, "the control: points deleted ahead of the cursor are not read"
