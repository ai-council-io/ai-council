"""A logical collection is served by one generation, and the generation names its model (ADR-199).

The model a collection is embedded with used to be read from `embedding_model._MODEL_BY_COLLECTION`
in code, while the vectors live in Qdrant — two things that change separately. A pointer in the
store now says which physical collection serves a logical name and which model built it; the code
registry says which model the collection SHOULD be on. These tests hold the pointer's three
starting states and the one refusal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import (
    BGE_SMALL_EN,
    LEGACY_MODEL,
    MULTILINGUAL_E5_LARGE,
    model_named,
)
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION
from vector_service.generations import Generations, generation_name


@dataclass
class _Store:
    """The pointer store, counting what it was asked to write."""

    pointers: dict[str, dict[str, Any]] = field(default_factory=dict)
    existing: set[str] = field(default_factory=set)
    written: list[dict[str, Any]] = field(default_factory=list)

    async def read_generations(self) -> dict[str, dict[str, Any]]:
        return {collection: dict(payload) for collection, payload in self.pointers.items()}

    async def write_generation(self, payload: dict[str, Any]) -> None:
        self.written.append(payload)
        self.pointers[payload["collection"]] = payload

    async def collection_exists(self, name: str) -> bool:
        return name in self.existing


def _pointer(collection: str, physical: str, model: str) -> dict[str, Any]:
    return {"collection": collection, "physical": physical, "model": model}


@pytest.fixture
def knowledge_registered_on_e5(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry names e5 for knowledge — so a pointer to an e5 generation needs no move."""
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
        KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_e5")
async def test_a_recorded_pointer_is_what_serves() -> None:
    physical = generation_name(KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)
    store = _Store(pointers={
        KNOWLEDGE_COLLECTION: _pointer(KNOWLEDGE_COLLECTION, physical, MULTILINGUAL_E5_LARGE.name),
    })

    generations = Generations(store)
    await generations.load([KNOWLEDGE_COLLECTION])

    served = generations.serving(KNOWLEDGE_COLLECTION)
    assert (served.physical, served.model) == (physical, MULTILINGUAL_E5_LARGE)
    assert store.written == [], "a recorded pointer is read, not rewritten"


@pytest.mark.asyncio
async def test_a_collection_that_predates_generations_is_recorded_as_the_legacy_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The case the code registry would get wrong: the registry already names the candidate, the
    store still holds the collection the shipped model built. Reading the registry here would embed
    questions with e5 against bge vectors."""
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
        KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
    )
    store = _Store(existing={KNOWLEDGE_COLLECTION})

    generations = Generations(store)
    await generations.load([KNOWLEDGE_COLLECTION])

    served = generations.serving(KNOWLEDGE_COLLECTION)
    assert (served.physical, served.model) == (KNOWLEDGE_COLLECTION, LEGACY_MODEL)
    assert store.written[0] == _pointer(KNOWLEDGE_COLLECTION, KNOWLEDGE_COLLECTION, LEGACY_MODEL.name), (
        "the fact is recorded, so the next start reads it rather than infers it"
    )
    assert store.written[-1]["building"]["model"] == MULTILINGUAL_E5_LARGE.name, (
        "and since the registry names another model, a move to it begins (stage 2)"
    )


@pytest.mark.asyncio
async def test_a_collection_that_does_not_exist_yet_starts_on_the_registered_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
        KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
    )
    store = _Store()

    generations = Generations(store)
    await generations.load([KNOWLEDGE_COLLECTION, CODE_ELEMENTS])

    assert generations.serving(KNOWLEDGE_COLLECTION).model == MULTILINGUAL_E5_LARGE
    assert generations.serving(CODE_ELEMENTS).model == BGE_SMALL_EN
    assert {g["collection"] for g in store.written} == {KNOWLEDGE_COLLECTION, CODE_ELEMENTS}
    assert all("building" not in g for g in store.written), "each starts on its registered model"


@pytest.mark.asyncio
async def test_a_generation_built_by_a_model_this_build_does_not_carry_is_refused_at_start() -> None:
    """Serving it would embed questions with some other model, silently. A start that refuses names
    the collection and the model, which is what an operator rolling back too far needs to read."""
    store = _Store(pointers={
        KNOWLEDGE_COLLECTION: _pointer(KNOWLEDGE_COLLECTION, "architecture_insights__x", "vendor/unknown-model"),
    })

    with pytest.raises(RuntimeError, match="vendor/unknown-model") as raised:
        await Generations(store).load([KNOWLEDGE_COLLECTION])
    assert KNOWLEDGE_COLLECTION in str(raised.value)


def test_a_name_nothing_loaded_is_served_as_itself_on_its_registered_model() -> None:
    """Collections outside the searchable set (an ad-hoc probe, a test) keep today's behaviour."""
    served = Generations(_Store()).serving("__probe__")
    assert (served.physical, served.model) == ("__probe__", embedding_model.model_for("__probe__"))


def test_every_declared_model_is_found_by_its_name() -> None:
    assert model_named(MULTILINGUAL_E5_LARGE.name) == MULTILINGUAL_E5_LARGE
    assert model_named(BGE_SMALL_EN.name) == BGE_SMALL_EN
    assert model_named("vendor/unknown-model") is None


def test_a_generation_name_carries_its_model_and_is_a_legal_collection_name() -> None:
    name = generation_name(KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)
    assert name.startswith(KNOWLEDGE_COLLECTION + "__")
    assert "multilingual-e5-large" in name
    assert "/" not in name, "Qdrant puts the name into a URL path"


# --- the servicer reads one generation per request --------------------------------------------------
#
# Each RPC takes the pair (physical collection, model) once and uses both: the question is embedded
# by the model that built the vectors it is compared against, and the answer names that model.


async def _knowledge_on_e5() -> tuple[Generations, str]:
    """Knowledge served by an e5 generation — with the registry naming e5 too (the fixture), so no
    move is in progress and every request reads one generation."""
    physical = generation_name(KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)
    generations = Generations(_Store(pointers={
        KNOWLEDGE_COLLECTION: _pointer(KNOWLEDGE_COLLECTION, physical, MULTILINGUAL_E5_LARGE.name),
    }))
    await generations.load([KNOWLEDGE_COLLECTION])
    return generations, physical


def _servicer(generations: Generations) -> tuple[object, object, object]:
    from unittest.mock import AsyncMock, MagicMock

    from vector_service.servicer import VectorServiceImpl

    repo = AsyncMock()
    repo.search = AsyncMock(return_value=[{"id": "1", "fqn": "a", "text": "t", "score": 0.9}])
    repo.search_by_point_id = AsyncMock(return_value=[])
    repo.text_search = AsyncMock(return_value=[])
    repo.list_point_hashes = AsyncMock(return_value=({}, ""))
    repo.scroll_points = AsyncMock(return_value=([], ""))
    repo.bulk_fetch_vectors = AsyncMock(return_value=[])
    repo.delete_points = AsyncMock(return_value=0)
    embedder = MagicMock()
    embedder.embed_query_async = AsyncMock(return_value=[0.1])
    embedder.embed_documents_async = AsyncMock(return_value=[[0.1]])
    return VectorServiceImpl(repo, embedder, generations), repo, embedder


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_e5")
async def test_a_search_embeds_with_the_generations_model_and_names_it() -> None:
    from ai_council_proto.ai_council.vector.v1 import SearchRequest

    generations, physical = await _knowledge_on_e5()
    servicer, repo, embedder = _servicer(generations)

    response = await servicer.search(SearchRequest(collection_name=KNOWLEDGE_COLLECTION, query_text="q", limit=5))  # type: ignore[attr-defined]

    assert response.model == MULTILINGUAL_E5_LARGE.name
    embedder.embed_query_async.assert_awaited_once_with("q", KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)  # type: ignore[attr-defined]
    assert repo.search.await_args.kwargs["collection_name"] == physical  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_e5")
async def test_a_point_search_and_a_text_search_read_the_serving_collection_and_name_its_model() -> None:
    from ai_council_proto.ai_council.vector.v1 import SearchRequest, TextSearchRequest

    generations, physical = await _knowledge_on_e5()
    servicer, repo, _embedder = _servicer(generations)

    by_point = await servicer.search(SearchRequest(collection_name=KNOWLEDGE_COLLECTION, point_id="p", limit=3))  # type: ignore[attr-defined]
    by_text = await servicer.text_search(TextSearchRequest(collection_name=KNOWLEDGE_COLLECTION, query="x"))  # type: ignore[attr-defined]

    assert repo.search_by_point_id.await_args.kwargs["collection_name"] == physical  # type: ignore[attr-defined]
    assert repo.text_search.await_args.kwargs["collection_name"] == physical  # type: ignore[attr-defined]
    assert by_point.model == by_text.model == MULTILINGUAL_E5_LARGE.name


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_e5")
async def test_an_upsert_lands_in_the_serving_generation_at_its_models_width() -> None:
    from ai_council_proto.ai_council.common.v1 import Fqn
    from ai_council_proto.ai_council.vector.v1 import UpsertRequest, VectorPoint

    generations, physical = await _knowledge_on_e5()
    servicer, repo, embedder = _servicer(generations)

    await servicer.upsert(UpsertRequest(  # type: ignore[attr-defined]
        collection_name=KNOWLEDGE_COLLECTION, points=[VectorPoint(id="1", fqn=Fqn(value="a"), text="t")],
    ))

    repo.ensure_collection.assert_awaited_once_with(  # type: ignore[attr-defined]
        physical, vector_size=MULTILINGUAL_E5_LARGE.dim, model_name=MULTILINGUAL_E5_LARGE.name,
    )
    embedder.embed_documents_async.assert_awaited_once_with(["t"], KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)  # type: ignore[attr-defined]
    assert repo.upsert.await_args.kwargs["collection_name"] == physical  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_e5")
async def test_the_bulk_reads_and_deletes_go_to_the_serving_collection() -> None:
    from ai_council_proto.ai_council.vector.v1 import (
        BulkFetchVectorsRequest,
        DeletePointsRequest,
        ListPointHashesRequest,
        ScrollPointsRequest,
    )

    generations, physical = await _knowledge_on_e5()
    servicer, repo, _embedder = _servicer(generations)

    await servicer.list_point_hashes(ListPointHashesRequest(collection_name=KNOWLEDGE_COLLECTION, project_id="p"))  # type: ignore[attr-defined]
    await servicer.scroll_points(ScrollPointsRequest(collection_name=KNOWLEDGE_COLLECTION))  # type: ignore[attr-defined]
    await servicer.bulk_fetch_vectors(BulkFetchVectorsRequest(collection_name=KNOWLEDGE_COLLECTION, point_ids=["1"]))  # type: ignore[attr-defined]
    await servicer.delete_points(DeletePointsRequest(collection_name=KNOWLEDGE_COLLECTION, point_ids=["1"]))  # type: ignore[attr-defined]

    assert repo.list_point_hashes.await_args.kwargs["collection_name"] == physical  # type: ignore[attr-defined]
    assert repo.scroll_points.await_args.args[0] == physical  # type: ignore[attr-defined]
    assert repo.bulk_fetch_vectors.await_args.kwargs["collection_name"] == physical  # type: ignore[attr-defined]
    assert repo.delete_points.await_args.args[0] == physical  # type: ignore[attr-defined]
