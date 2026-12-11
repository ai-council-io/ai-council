"""vector-service's search by a point id answers the point's neighbours WITHOUT the point, and answers
a point that is not there with nothing — against a real Qdrant, through the real servicer.

Why this is pinned: the knowledge-review sweep's pair step (KC-2.20) was written believing the
opposite — that an indexed entry comes back as its own neighbour at cosine 1.0 — and read "the point
is not in the answer" as "the entry has no vector yet". Its unit fake answered that way, so every
test was green; on the stand every new entry was reported unindexed and no pair was ever raised
(2026-10-07, the live smoke leg 16zg: ``pairs … unindexed=6``). Whether a point exists is asked
with `BulkFetchVectors`, which returns exactly the points that are there — pinned here too, since
the sweep's fake of it stands on this file.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.vector.v1 import BulkFetchVectorsRequest, SearchRequest
from qdrant_client import AsyncQdrantClient
from vector_service.repository import QdrantRepository
from vector_service.servicer import VectorServiceImpl

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-01")]

COLLECTION = "pair_neighbours_probe"
PID = "44444444-4444-4444-4444-444444444444"


def _id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{PID}::knowledge/note/{name}"))


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def servicer(
    qdrant_container: DockerContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[VectorServiceImpl, None, None]:
    host, port = qdrant_container.get_container_host_ip(), qdrant_container.get_exposed_port(6333)
    repo = QdrantRepository(client=AsyncQdrantClient(url=f"http://{host}:{port}", timeout=30))
    vectors = {"a": [1.0, 0.0, 0.0, 0.0], "b": [0.95, 0.31, 0.0, 0.0], "far": [0.0, 0.0, 1.0, 0.0]}
    event_loop.run_until_complete(repo.ensure_collection(COLLECTION, vector_size=4))
    event_loop.run_until_complete(repo.upsert(
        COLLECTION, list(vectors.values()),
        [{"fqn": f"{PID}::knowledge/note/{name}", "project_id": PID} for name in vectors],
        ids=[_id(name) for name in vectors],
    ))
    yield VectorServiceImpl(repo, MagicMock())
    with contextlib.suppress(Exception):
        event_loop.run_until_complete(repo.delete_collection(COLLECTION))
    event_loop.run_until_complete(repo.close())


def _names(fqns: list[str]) -> list[str]:
    return [fqn.rsplit("/", 1)[-1] for fqn in fqns]


def test_a_point_s_neighbours_do_not_include_the_point(
    servicer: VectorServiceImpl, event_loop: asyncio.AbstractEventLoop,
) -> None:
    answer = event_loop.run_until_complete(servicer.search(SearchRequest(
        collection_name=COLLECTION, point_id=_id("a"), limit=10, filter={"project_id": PID},
    )))

    names = _names([r.fqn.value for r in answer.results])
    assert "a" not in names, names
    assert names[0] == "b", "control: the nearest other point is answered first"


def test_a_point_that_is_not_there_is_answered_with_nothing(
    servicer: VectorServiceImpl, event_loop: asyncio.AbstractEventLoop,
) -> None:
    answer = event_loop.run_until_complete(servicer.search(SearchRequest(
        collection_name=COLLECTION, point_id=_id("never-written"), limit=10, filter={"project_id": PID},
    )))

    assert list(answer.results) == []


def test_a_bulk_fetch_names_exactly_the_points_that_are_there(
    servicer: VectorServiceImpl, event_loop: asyncio.AbstractEventLoop,
) -> None:
    answer = event_loop.run_until_complete(servicer.bulk_fetch_vectors(BulkFetchVectorsRequest(
        collection_name=COLLECTION, point_ids=[_id("a"), _id("never-written"), _id("far")],
    )))

    assert sorted(v.id for v in answer.vectors) == sorted([_id("a"), _id("far")])
