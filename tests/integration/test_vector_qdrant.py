"""Integration tests for vector-service with real Qdrant."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Generator
from typing import TYPE_CHECKING

import pytest
from qdrant_client import AsyncQdrantClient
from vector_service.repository import QdrantRepository

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer

VECTOR_DIM = 4  # small dimension for tests
COLLECTION = "test_collection"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def vector_repo(
    qdrant_container: DockerContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[QdrantRepository, None, None]:
    """Create QdrantRepository backed by a real Qdrant container."""
    host = qdrant_container.get_container_host_ip()
    port = qdrant_container.get_exposed_port(6333)
    url = f"http://{host}:{port}"

    client = AsyncQdrantClient(url=url, timeout=30)
    repo = QdrantRepository(client=client)
    yield repo

    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_qdrant(
    vector_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    """Clean up the test collection after each test."""
    yield
    with contextlib.suppress(Exception):
        event_loop.run_until_complete(vector_repo.delete_collection(COLLECTION))


@pytest.mark.integration
class TestVectorServiceQdrant:
    def test_ensure_collection(
        self, vector_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(
            vector_repo.ensure_collection(COLLECTION, vector_size=VECTOR_DIM),
        )
        # Calling again should be idempotent
        event_loop.run_until_complete(
            vector_repo.ensure_collection(COLLECTION, vector_size=VECTOR_DIM),
        )
        ok = event_loop.run_until_complete(vector_repo.check_connectivity())
        assert ok is True

    def test_upsert_and_search(
        self, vector_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(
            vector_repo.ensure_collection(COLLECTION, vector_size=VECTOR_DIM),
        )

        vectors = [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.9, 0.1, 0.0, 0.0],
        ]
        payloads = [
            {"name": "a", "project_id": "p1"},
            {"name": "b", "project_id": "p1"},
            {"name": "c", "project_id": "p1"},
        ]
        ids = [
            "00000000-0000-0000-0000-000000000001",
            "00000000-0000-0000-0000-000000000002",
            "00000000-0000-0000-0000-000000000003",
        ]

        count = event_loop.run_until_complete(
            vector_repo.upsert(COLLECTION, vectors, payloads, ids=ids),
        )
        assert count == 3

        # Search for vector closest to [1, 0, 0, 0]
        results = event_loop.run_until_complete(
            vector_repo.search(COLLECTION, query_vector=[1.0, 0.0, 0.0, 0.0], limit=2),
        )
        assert len(results) == 2
        # First result should be "a" (exact match)
        assert results[0]["name"] == "a"
        assert results[0]["score"] > 0.9

    def test_search_with_filter(
        self, vector_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(
            vector_repo.ensure_collection(COLLECTION, vector_size=VECTOR_DIM),
        )

        vectors = [
            [1.0, 0.0, 0.0, 0.0],
            [0.9, 0.1, 0.0, 0.0],
        ]
        payloads = [
            {"name": "a", "project_id": "p1"},
            {"name": "b", "project_id": "p2"},
        ]

        event_loop.run_until_complete(
            vector_repo.upsert(COLLECTION, vectors, payloads, ids=[
                "00000000-0000-0000-0000-000000000011",
                "00000000-0000-0000-0000-000000000012",
            ]),
        )

        # Filter to project_id=p2 only
        results = event_loop.run_until_complete(
            vector_repo.search(
                COLLECTION,
                query_vector=[1.0, 0.0, 0.0, 0.0],
                filter_conditions={"project_id": "p2"},
            ),
        )
        assert len(results) == 1
        assert results[0]["name"] == "b"

    def test_delete_collection(
        self, vector_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(
            vector_repo.ensure_collection(COLLECTION, vector_size=VECTOR_DIM),
        )
        result = event_loop.run_until_complete(
            vector_repo.delete_collection(COLLECTION),
        )
        assert result is True

    def test_check_connectivity(
        self, vector_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        ok = event_loop.run_until_complete(vector_repo.check_connectivity())
        assert ok is True
