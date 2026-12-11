"""The generation pointer is a fact in the store, read back by the next start (ADR-199) — real Qdrant.

The unit tests drive `Generations` against a dictionary that answers whatever it was told. What a
dictionary cannot show is that `QdrantRepository` writes a pointer one start can read back on the
next, keyed so a second write REPLACES the first rather than adding a row, and that "the collection
already exists" is asked of the real store — the one fact that decides whether a collection found
without a pointer is recorded as the legacy model's or the registered one's.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import LEGACY_MODEL, MULTILINGUAL_E5_LARGE
from qdrant_client import AsyncQdrantClient
from vector_service.generations import Generation, Generations, Pointer, generation_name
from vector_service.repository import GENERATIONS_COLLECTION, QdrantRepository

if TYPE_CHECKING:
    from testcontainers.core.container import DockerContainer

pytestmark = [pytest.mark.integration]

EXISTING = "generation_probe_existing"
FRESH = "generation_probe_fresh"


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
    client = AsyncQdrantClient(url=f"http://{host}:{port}", timeout=30)
    repository = QdrantRepository(client=client)
    for name in (EXISTING, FRESH, GENERATIONS_COLLECTION):
        event_loop.run_until_complete(client.delete_collection(name))
    event_loop.run_until_complete(repository.ensure_collection(EXISTING, vector_size=LEGACY_MODEL.dim))
    yield repository
    for name in (EXISTING, FRESH, GENERATIONS_COLLECTION):
        event_loop.run_until_complete(client.delete_collection(name))
    event_loop.run_until_complete(client.close())


def test_the_first_start_records_what_it_found_and_the_next_start_reads_it(
    repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The registry already names the candidate for both: the store decides what was built.
    for name in (EXISTING, FRESH):
        monkeypatch.setitem(embedding_model._MODEL_BY_COLLECTION, name, MULTILINGUAL_E5_LARGE)  # noqa: SLF001

    first = Generations(repo)
    event_loop.run_until_complete(first.load([EXISTING, FRESH]))
    assert first.serving(EXISTING).model == LEGACY_MODEL, "an existing collection was built before generations"
    assert first.serving(FRESH).model == MULTILINGUAL_E5_LARGE, "nothing was built, so the registered model starts"

    recorded = event_loop.run_until_complete(repo.read_generations())
    assert {c: (p["physical"], p["model"]) for c, p in recorded.items()} == {
        EXISTING: (EXISTING, LEGACY_MODEL.name),
        FRESH: (FRESH, MULTILINGUAL_E5_LARGE.name),
    }
    assert recorded[EXISTING]["building"]["model"] == MULTILINGUAL_E5_LARGE.name, (
        "the existing one is not on the registry's model, so a move to it is recorded with it"
    )
    assert "building" not in recorded[FRESH]

    # The next start reads, it does not infer: drop the existing collection — inference would now
    # say "not built yet" and pick the registry's model; the pointer still says what built it.
    event_loop.run_until_complete(repo._get_client().delete_collection(EXISTING))  # noqa: SLF001
    second = Generations(repo)
    event_loop.run_until_complete(second.load([EXISTING, FRESH]))
    assert second.serving(EXISTING).model == LEGACY_MODEL


def test_writing_a_pointer_again_replaces_it(
    repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    physical = generation_name(EXISTING, MULTILINGUAL_E5_LARGE)
    event_loop.run_until_complete(repo.write_generation(
        Pointer(Generation(EXISTING, EXISTING, LEGACY_MODEL)).to_payload(),
    ))
    event_loop.run_until_complete(repo.write_generation(
        Pointer(Generation(EXISTING, physical, MULTILINGUAL_E5_LARGE)).to_payload(),
    ))

    recorded = event_loop.run_until_complete(repo.read_generations())
    assert recorded == {EXISTING: {"collection": EXISTING, "physical": physical, "model": MULTILINGUAL_E5_LARGE.name}}
    count = event_loop.run_until_complete(repo._get_client().count(GENERATIONS_COLLECTION))  # noqa: SLF001
    assert count.count == 1, "one point per collection, or the pointer would be two answers"


def test_a_store_with_no_pointers_answers_none_rather_than_failing(
    repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    assert event_loop.run_until_complete(repo.read_generations()) == {}
    assert event_loop.run_until_complete(repo.collection_exists(EXISTING)) is True
    assert event_loop.run_until_complete(repo.collection_exists("generation_probe_absent")) is False
