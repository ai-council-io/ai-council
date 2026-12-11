"""A move between models against a real Qdrant (ADR-199, stage 2).

The unit tests drive the mover against a dictionary with the cursor shape the real scroll has. What
only Qdrant can show: that its scroll cursor (the next point id) resumes where the last page ended
and ends empty, that `retrieve` answers exactly the ids held, that the pointer document round-trips
with its `building` section, and that the new generation is created at the new model's width. The
embedder is a stand-in that stamps each vector with its model's width — the model itself is not the
subject here.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE, EmbeddingModel
from ai_council_shared.embedding_text import embedding_text_hash_for
from qdrant_client import AsyncQdrantClient
from vector_service.generation_move import COPY_PAGE, VERIFY_PAGE, GenerationMover
from vector_service.generations import Generations, generation_name
from vector_service.repository import GENERATIONS_COLLECTION, QdrantRepository

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer

pytestmark = [pytest.mark.integration]

COLLECTION = "move_probe"
NEW = generation_name(COLLECTION, MULTILINGUAL_E5_LARGE)
POINTS = VERIFY_PAGE + COPY_PAGE + 7  # more than one page of every pass


class _Embedder:
    async def embed_documents_async(
        self, texts: list[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        assert model is not None
        return [[1.0] + [0.0] * (model.dim - 1) for _ in texts]


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    qdrant_container: DockerContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[QdrantRepository, None, None]:
    host, port = qdrant_container.get_container_host_ip(), qdrant_container.get_exposed_port(6333)
    client = AsyncQdrantClient(url=f"http://{host}:{port}", timeout=60)
    repository = QdrantRepository(client=client)
    names = (COLLECTION, NEW, GENERATIONS_COLLECTION)
    for name in names:
        event_loop.run_until_complete(client.delete_collection(name))
    event_loop.run_until_complete(repository.ensure_collection(
        COLLECTION, vector_size=BGE_SMALL_EN.dim, model_name=BGE_SMALL_EN.name,
    ))
    ids = [str(uuid.uuid5(uuid.NAMESPACE_URL, f"move-probe:{i}")) for i in range(POINTS)]
    payloads = [
        {"fqn": f"p::f{i}", "project_id": "p", "text": f"text {i}",
         "content_hash": embedding_text_hash_for(f"text {i}", BGE_SMALL_EN) if i % 2 else "a-knowledge-hash"}
        for i in range(POINTS)
    ]
    event_loop.run_until_complete(repository.upsert(
        COLLECTION, [[1.0] + [0.0] * (BGE_SMALL_EN.dim - 1)] * POINTS, payloads, ids=ids,
    ))
    yield repository
    for name in names:
        event_loop.run_until_complete(client.delete_collection(name))
    event_loop.run_until_complete(client.close())


def test_a_collection_moves_to_another_model_and_the_pointer_switches(
    repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(embedding_model._MODEL_BY_COLLECTION, COLLECTION, MULTILINGUAL_E5_LARGE)  # noqa: SLF001
    client = repo._get_client()  # noqa: SLF001 — reading the store the move wrote

    generations = Generations(repo)
    event_loop.run_until_complete(generations.load([COLLECTION]))
    recorded = event_loop.run_until_complete(repo.read_generations())[COLLECTION]
    assert recorded["building"]["physical"] == NEW, "the move is in the store before a page is copied"

    event_loop.run_until_complete(GenerationMover(generations, repo, _Embedder(), sleep=_no_sleep).run())

    info = event_loop.run_until_complete(client.get_collection(NEW))
    assert info.config.params.vectors.size == MULTILINGUAL_E5_LARGE.dim  # type: ignore[union-attr]
    count = event_loop.run_until_complete(client.count(NEW, exact=True))
    assert count.count == POINTS, f"{count.count} of {POINTS} points reached the new generation"
    old_count = event_loop.run_until_complete(client.count(COLLECTION, exact=True))
    assert old_count.count == POINTS, "the old generation stays whole as the rollback point"

    pointer = event_loop.run_until_complete(repo.read_generations())[COLLECTION]
    assert (pointer["physical"], pointer["model"]) == (NEW, MULTILINGUAL_E5_LARGE.name)
    assert pointer["previous"] == {"physical": COLLECTION, "model": BGE_SMALL_EN.name}
    assert "building" not in pointer

    sample_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "move-probe:1"))
    [moved] = event_loop.run_until_complete(client.retrieve(NEW, ids=[sample_id], with_payload=True))
    assert (moved.payload or {})["content_hash"] == embedding_text_hash_for("text 1", MULTILINGUAL_E5_LARGE)

    restarted = Generations(repo)
    event_loop.run_until_complete(restarted.load([COLLECTION]))
    assert restarted.serving(COLLECTION).physical == NEW, "the next start reads the switched pointer"
    assert restarted.building(COLLECTION) is None
