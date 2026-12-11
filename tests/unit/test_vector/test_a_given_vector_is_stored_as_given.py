"""A point that arrives with its vector is stored with that vector, or refused by name (2026-10-28).

The exact copy of a project for a benchmark (owner decision 2026-10-28) has to carry every point's
vector as it is: an analysis point's text names the project it belongs to, so embedding the copy's
text again would give the copy different vectors, and a search on the copy would not answer as the
original does. `VectorPoint.embedding` was on the wire and the server ignored it.

A vector is a point in ONE model's space. The server takes it only when the request names that
model (`UpsertRequest.embedding_model`, read off `BulkFetchVectorsResponse.model`) and it is the
model of the generation serving the collection — and never while a move builds a generation of
another model (ADR-199), which could not take it. Every other case is a refusal that names itself,
and nothing is written.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import (
    BulkFetchVectorsRequest,
    Embedding,
    UpsertRequest,
    VectorPoint,
)
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from grpclib.const import Status
from vector_service.generations import Generations, generation_name
from vector_service.servicer import VectorServiceImpl

pytestmark = pytest.mark.asyncio


@dataclass
class _Store:
    pointers: dict[str, dict[str, Any]] = field(default_factory=dict)
    existing: set[str] = field(default_factory=set)

    async def read_generations(self) -> dict[str, dict[str, Any]]:
        return {collection: dict(payload) for collection, payload in self.pointers.items()}

    async def write_generation(self, payload: dict[str, Any]) -> None:
        self.pointers[payload["collection"]] = payload

    async def collection_exists(self, name: str) -> bool:
        return name in self.existing


E5_PHYSICAL = generation_name(KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)


async def _served_by_e5(monkeypatch: pytest.MonkeyPatch, *, registry: object = MULTILINGUAL_E5_LARGE) -> Generations:
    """Knowledge served by an e5 generation. With the registry naming another model, the load begins
    a move — the state in which a given vector has nowhere honest to go."""
    monkeypatch.setitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, registry)  # noqa: SLF001
    generations = Generations(_Store(
        pointers={KNOWLEDGE_COLLECTION: {
            "collection": KNOWLEDGE_COLLECTION, "physical": E5_PHYSICAL, "model": MULTILINGUAL_E5_LARGE.name,
        }},
        existing={E5_PHYSICAL},
    ))
    await generations.load([KNOWLEDGE_COLLECTION])
    return generations


def _servicer(generations: Generations) -> tuple[VectorServiceImpl, Any, Any]:
    repo = AsyncMock()
    repo.bulk_fetch_vectors = AsyncMock(return_value=[{"id": "p1", "fqn": "a", "text": "t", "vector": [0.5] * 3}])
    embedder = MagicMock()
    embedder.embed_documents_async = AsyncMock(return_value=[[0.1] * MULTILINGUAL_E5_LARGE.dim])
    return VectorServiceImpl(repo, embedder, generations), repo, embedder


def _point(pid: str, values: list[float] | None) -> VectorPoint:
    point = VectorPoint(id=pid, fqn=Fqn(value=f"proj::knowledge/note/{pid}"), text="t", metadata={"project_id": "proj"})
    if values is not None:
        point.embedding = Embedding(values=values)
    return point


def _width(model: object = MULTILINGUAL_E5_LARGE) -> list[float]:
    return [0.25] * model.dim  # type: ignore[attr-defined]


async def test_a_vector_of_the_serving_model_is_stored_without_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    servicer, repo, embedder = _servicer(await _served_by_e5(monkeypatch))
    given = [_width(), [0.75] * MULTILINGUAL_E5_LARGE.dim]

    await servicer.upsert(UpsertRequest(
        collection_name=KNOWLEDGE_COLLECTION,
        points=[_point("p1", given[0]), _point("p2", given[1])],
        embedding_model=MULTILINGUAL_E5_LARGE.name,
    ))

    embedder.embed_documents_async.assert_not_awaited()
    kwargs = repo.upsert.await_args.kwargs
    assert kwargs["collection_name"] == E5_PHYSICAL
    assert [[round(v, 6) for v in vec] for vec in kwargs["vectors"]] == given
    assert kwargs["ids"] == ["p1", "p2"]


async def test_a_point_without_a_vector_is_still_embedded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control: the ordinary writers send no vector and keep the path they had."""
    servicer, repo, embedder = _servicer(await _served_by_e5(monkeypatch))
    await servicer.upsert(UpsertRequest(collection_name=KNOWLEDGE_COLLECTION, points=[_point("p1", None)]))
    embedder.embed_documents_async.assert_awaited_once()
    repo.upsert.assert_awaited_once()


async def _refused(servicer: VectorServiceImpl, request: UpsertRequest) -> tuple[Status, str]:
    """The refusal's status and the sentence it says."""
    with pytest.raises(grpclib.GRPCError) as caught:
        await servicer.upsert(request)
    return caught.value.status, str(caught.value.message)


async def test_a_vector_of_another_model_is_refused_and_names_both(monkeypatch: pytest.MonkeyPatch) -> None:
    servicer, repo, _ = _servicer(await _served_by_e5(monkeypatch))
    status, said = await _refused(servicer, UpsertRequest(
        collection_name=KNOWLEDGE_COLLECTION, points=[_point("p1", _width())], embedding_model=BGE_SMALL_EN.name,
    ))
    assert status == Status.FAILED_PRECONDITION
    assert BGE_SMALL_EN.name in said and MULTILINGUAL_E5_LARGE.name in said
    repo.upsert.assert_not_awaited()


async def test_a_vector_with_no_model_named_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A vector whose model nobody named cannot be judged: two models may share a width."""
    servicer, repo, _ = _servicer(await _served_by_e5(monkeypatch))
    status, said = await _refused(servicer, UpsertRequest(
        collection_name=KNOWLEDGE_COLLECTION, points=[_point("p1", _width())]))
    assert status == Status.INVALID_ARGUMENT
    assert "embedding_model" in said
    repo.upsert.assert_not_awaited()


async def test_a_vector_of_the_wrong_width_is_refused_by_point(monkeypatch: pytest.MonkeyPatch) -> None:
    servicer, repo, _ = _servicer(await _served_by_e5(monkeypatch))
    status, said = await _refused(servicer, UpsertRequest(
        collection_name=KNOWLEDGE_COLLECTION,
        points=[_point("p1", _width()), _point("p2", [0.1] * 384)],
        embedding_model=MULTILINGUAL_E5_LARGE.name,
    ))
    assert status == Status.INVALID_ARGUMENT
    assert "p2" in said and "384" in said and str(MULTILINGUAL_E5_LARGE.dim) in said
    repo.upsert.assert_not_awaited()


async def test_a_request_mixing_given_and_missing_vectors_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    servicer, repo, embedder = _servicer(await _served_by_e5(monkeypatch))
    status, said = await _refused(servicer, UpsertRequest(
        collection_name=KNOWLEDGE_COLLECTION,
        points=[_point("p1", _width()), _point("p2", None)],
        embedding_model=MULTILINGUAL_E5_LARGE.name,
    ))
    assert status == Status.INVALID_ARGUMENT
    repo.upsert.assert_not_awaited()
    embedder.embed_documents_async.assert_not_awaited()


async def test_a_given_vector_is_refused_while_a_move_builds_another_models_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generations = await _served_by_e5(monkeypatch, registry=BGE_SMALL_EN)
    assert generations.building(KNOWLEDGE_COLLECTION) is not None, "the registry naming bge must begin a move"
    servicer, repo, _ = _servicer(generations)

    status, said = await _refused(servicer, UpsertRequest(
        collection_name=KNOWLEDGE_COLLECTION, points=[_point("p1", _width())],
        embedding_model=MULTILINGUAL_E5_LARGE.name,
    ))

    assert status == Status.FAILED_PRECONDITION
    assert "moving" in said and BGE_SMALL_EN.name in said
    repo.upsert.assert_not_awaited()


async def test_a_fetch_names_the_model_its_vectors_are_in(monkeypatch: pytest.MonkeyPatch) -> None:
    servicer, _, _ = _servicer(await _served_by_e5(monkeypatch))
    fetched = await servicer.bulk_fetch_vectors(
        BulkFetchVectorsRequest(collection_name=KNOWLEDGE_COLLECTION, point_ids=["p1"]))
    assert fetched.model == MULTILINGUAL_E5_LARGE.name
