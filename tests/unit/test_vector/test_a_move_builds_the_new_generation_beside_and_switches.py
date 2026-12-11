"""A collection moves to another model by building its new generation beside the serving one (ADR-199).

The store here is a dictionary standing in for Qdrant, with the cursor semantics the real scroll
has (an opaque "next offset", empty when exhausted) and the payload-only reads the move uses. The
embedder stamps each vector with the width of the model that produced it, so a test can tell which
model built which point without running one. What a dictionary cannot show — that the real scroll
and retrieve behave this way — is `tests/integration/test_a_move_between_models_qdrant.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE, EmbeddingModel
from ai_council_shared.embedding_text import embedding_text_hash_for
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from vector_service.generation_move import COPY_PAGE, GenerationMover
from vector_service.generations import Generations, generation_name

E5_PHYSICAL = generation_name(KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)


@dataclass
class _Qdrant:
    """Collections of ``{id: (vector, payload)}`` and the pointer documents, with real cursor shape."""

    collections: dict[str, dict[str, tuple[list[float], dict[str, Any]]]] = field(default_factory=dict)
    pointers: dict[str, dict[str, Any]] = field(default_factory=dict)
    pointer_writes: int = 0
    upserted_ids: list[str] = field(default_factory=list)
    fail_scrolls: set[int] = field(default_factory=set)
    scrolls: int = 0

    # GenerationStore
    async def read_generations(self) -> dict[str, dict[str, Any]]:
        return {c: dict(p) for c, p in self.pointers.items()}

    async def write_generation(self, payload: dict[str, Any]) -> None:
        self.pointer_writes += 1
        self.pointers[payload["collection"]] = payload

    async def collection_exists(self, name: str) -> bool:
        return name in self.collections

    # MoveStore
    async def ensure_collection(
        self, collection_name: str, *, vector_size: int | None = None, model_name: str = "",
    ) -> None:
        self.collections.setdefault(collection_name, {})

    async def scroll_payloads(
        self, collection_name: str, *, limit: int, offset: str = "",
    ) -> tuple[list[tuple[str, dict[str, Any]]], str]:
        self.scrolls += 1
        if self.scrolls in self.fail_scrolls:
            raise ConnectionError("qdrant went away for a moment")
        ids = sorted(self.collections.get(collection_name, {}))
        start = int(offset) if offset else 0
        page = ids[start:start + limit]
        nxt = start + limit
        rows = [(i, dict(self.collections[collection_name][i][1])) for i in page]
        return rows, (str(nxt) if nxt < len(ids) else "")

    async def payloads(self, collection_name: str, point_ids: list[str]) -> dict[str, dict[str, Any]]:
        held = self.collections.get(collection_name, {})
        return {i: dict(held[i][1]) for i in point_ids if i in held}

    async def upsert(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        ids: list[str] | None = None,
    ) -> int:
        assert ids is not None
        target = self.collections.setdefault(collection_name, {})
        for point_id, vector, payload in zip(ids, vectors, payloads, strict=True):
            target[point_id] = (vector, dict(payload))
            self.upserted_ids.append(point_id)
        return len(ids)

    async def delete_points(self, collection_name: str, point_ids: list[str]) -> int:
        held = self.collections.get(collection_name, {})
        return sum(1 for i in point_ids if held.pop(i, None) is not None)


@dataclass
class _Embedder:
    """Vectors that say which model made them: ``[model.dim]``."""

    during: Callable[[], None] | None = None
    calls: list[tuple[int, str]] = field(default_factory=list)

    async def embed_documents_async(
        self, texts: list[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        assert model is not None
        self.calls.append((len(texts), model.name))
        if self.during is not None:
            hook, self.during = self.during, None
            hook()
        return [[float(model.dim)] for _ in texts]


async def _no_sleep(_seconds: float) -> None:
    return None


def _serving_bge(points: int, *, text: Callable[[int], str] = lambda i: f"text {i}") -> _Qdrant:
    store = _Qdrant()
    store.collections[KNOWLEDGE_COLLECTION] = {
        f"p{i:05d}": ([float(BGE_SMALL_EN.dim)], {"text": text(i), "fqn": f"f{i}", "content_hash": "h"})
        for i in range(points)
    }
    store.pointers[KNOWLEDGE_COLLECTION] = {
        "collection": KNOWLEDGE_COLLECTION, "physical": KNOWLEDGE_COLLECTION, "model": BGE_SMALL_EN.name,
    }
    return store


@pytest.fixture
def registry_names_e5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move follows
        KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
    )


@pytest.fixture
def registry_names_bge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry before KC-2.26 — knowledge on the default bge-small. Pinned, because since
    KC-2.26 the shipped registry names e5 and these tests are about the registry naming bge."""
    monkeypatch.delitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, raising=False)  # noqa: SLF001


async def _loaded(store: _Qdrant) -> Generations:
    generations = Generations(store)
    await generations.load([KNOWLEDGE_COLLECTION])
    return generations


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_the_registry_naming_another_model_begins_a_move_and_loads_both_models() -> None:
    store = _serving_bge(3)
    generations = await _loaded(store)

    building = generations.building(KNOWLEDGE_COLLECTION)
    assert building is not None and (building.physical, building.model) == (E5_PHYSICAL, MULTILINGUAL_E5_LARGE)
    assert generations.serving(KNOWLEDGE_COLLECTION).model == BGE_SMALL_EN, (
        "the old generation answers until the switch"
    )
    assert store.pointers[KNOWLEDGE_COLLECTION]["building"]["stage"] == "copying", (
        "the move is in the store, not only in memory"
    )
    assert {m.name for m in generations.models()} == {BGE_SMALL_EN.name, MULTILINGUAL_E5_LARGE.name}


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_bge")
async def test_no_move_when_the_registry_names_the_serving_model() -> None:
    """The control: a collection already on its registered model is left alone."""
    generations = await _loaded(_serving_bge(3))
    assert generations.building(KNOWLEDGE_COLLECTION) is None
    assert generations.moving() == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_move_copies_every_point_with_the_new_models_vectors_then_switches() -> None:
    points = COPY_PAGE * 2 + 17
    store = _serving_bge(points)
    generations = await _loaded(store)

    await GenerationMover(generations, store, _Embedder(), sleep=_no_sleep).run()

    built = store.collections[E5_PHYSICAL]
    assert len(built) == points
    assert {vector[0] for vector, _ in built.values()} == {float(MULTILINGUAL_E5_LARGE.dim)}, (
        "embedded by the new model"
    )
    assert all(built[i][1]["text"] == p["text"] for i, (_, p) in store.collections[KNOWLEDGE_COLLECTION].items())
    served = generations.serving(KNOWLEDGE_COLLECTION)
    assert (served.physical, served.model) == (E5_PHYSICAL, MULTILINGUAL_E5_LARGE)
    pointer = store.pointers[KNOWLEDGE_COLLECTION]
    assert (pointer["physical"], pointer["model"]) == (E5_PHYSICAL, MULTILINGUAL_E5_LARGE.name)
    assert "building" not in pointer
    assert pointer["previous"] == {"physical": KNOWLEDGE_COLLECTION, "model": BGE_SMALL_EN.name}, "the rollback point"
    assert len(store.collections[KNOWLEDGE_COLLECTION]) == points, "the old generation stays whole"


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_the_fingerprint_moves_with_the_model_only_when_it_is_the_hash_of_the_text() -> None:
    store = _serving_bge(2)
    old = store.collections[KNOWLEDGE_COLLECTION]
    old["p00000"][1]["content_hash"] = embedding_text_hash_for("text 0", BGE_SMALL_EN)  # a code point's shape
    old["p00001"][1]["content_hash"] = "knowledge-source-hash"  # a knowledge entry's: not its text's
    generations = await _loaded(store)

    await GenerationMover(generations, store, _Embedder(), sleep=_no_sleep).run()

    built = store.collections[E5_PHYSICAL]
    assert built["p00000"][1]["content_hash"] == embedding_text_hash_for("text 0", MULTILINGUAL_E5_LARGE), (
        "a writer hashing this text with e5 must find it current, or it rewrites the whole collection"
    )
    assert built["p00001"][1]["content_hash"] == "knowledge-source-hash", "nothing to recompute it from"


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_point_without_text_blocks_the_switch_and_is_named() -> None:
    store = _serving_bge(5, text=lambda i: "" if i == 3 else f"text {i}")
    generations = await _loaded(store)

    await GenerationMover(generations, store, _Embedder(), sleep=_no_sleep).run()

    assert generations.serving(KNOWLEDGE_COLLECTION).model == BGE_SMALL_EN, (
        "no switch over a point it cannot carry"
    )
    building = store.pointers[KNOWLEDGE_COLLECTION]["building"]
    assert building["stage"] == "blocked"
    assert building["failed"] >= 1
    assert building["failures"][0]["id"] == "p00003"
    assert "no text" in building["failures"][0]["reason"]

    retried = await _loaded(store)
    assert retried.pointer(KNOWLEDGE_COLLECTION).building is not None
    retried_move = retried.pointer(KNOWLEDGE_COLLECTION).building
    assert retried_move is not None and retried_move.stage == "verifying_old", "the next start verifies again"


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_failing_step_is_recorded_retried_and_never_skips_a_page() -> None:
    points = COPY_PAGE * 3
    store = _serving_bge(points)
    store.fail_scrolls = {2}
    generations = await _loaded(store)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        assert "ConnectionError" in store.pointers[KNOWLEDGE_COLLECTION]["building"]["last_error"]

    await GenerationMover(generations, store, _Embedder(), sleep=sleep).run()

    assert slept == [5.0]
    assert len(store.collections[E5_PHYSICAL]) == points
    assert generations.serving(KNOWLEDGE_COLLECTION).model == MULTILINGUAL_E5_LARGE


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_restart_resumes_on_the_recorded_cursor() -> None:
    points = COPY_PAGE * 4
    store = _serving_bge(points)
    generations = await _loaded(store)
    pages_before_stop = 2

    class _StoppedError(Exception):
        pass

    async def stop(_seconds: float) -> None:
        raise _StoppedError

    store.fail_scrolls = {pages_before_stop + 1}
    with pytest.raises(_StoppedError):
        await GenerationMover(generations, store, _Embedder(), sleep=stop).run()
    copied_before = list(store.upserted_ids)
    assert len(copied_before) == pages_before_stop * COPY_PAGE

    store.fail_scrolls = set()
    restarted = await _loaded(store)  # a new process reads the pointer
    await GenerationMover(restarted, store, _Embedder(), sleep=_no_sleep).run()

    second_run = store.upserted_ids[len(copied_before):]
    assert not set(second_run) & set(copied_before), "a resumed move does not copy the pages it already did"
    assert len(store.collections[E5_PHYSICAL]) == points
    assert restarted.serving(KNOWLEDGE_COLLECTION).model == MULTILINGUAL_E5_LARGE


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_point_rewritten_while_verification_carries_it_keeps_the_new_text() -> None:
    """The service's dual write lands between verification's read and its write. Nothing after
    verification looks at the text again before the switch, so writing the old text here would
    switch to a generation holding it. (During COPYING the same race is healed by verification;
    during verification only the re-read under the lock stops it.)"""
    store = _serving_bge(4)
    store.collections[E5_PHYSICAL] = {
        i: ([float(MULTILINGUAL_E5_LARGE.dim)], dict(payload))
        for i, (_, payload) in store.collections[KNOWLEDGE_COLLECTION].items() if i != "p00001"
    }
    store.pointers[KNOWLEDGE_COLLECTION]["building"] = {
        "physical": E5_PHYSICAL, "model": MULTILINGUAL_E5_LARGE.name, "stage": "verifying_old",
    }
    generations = await _loaded(store)

    def dual_write() -> None:
        for physical, dim in ((KNOWLEDGE_COLLECTION, BGE_SMALL_EN.dim), (E5_PHYSICAL, MULTILINGUAL_E5_LARGE.dim)):
            store.collections[physical]["p00001"] = ([float(dim)], {"text": "rewritten", "fqn": "f1"})

    await GenerationMover(generations, store, _Embedder(during=dual_write), sleep=_no_sleep).run()

    assert generations.serving(KNOWLEDGE_COLLECTION).model == MULTILINGUAL_E5_LARGE
    assert store.collections[E5_PHYSICAL]["p00001"][1]["text"] == "rewritten", (
        "the switched-to generation holds the text the dual write replaced"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_point_the_old_generation_no_longer_holds_is_removed_before_the_switch() -> None:
    store = _serving_bge(3)
    store.collections[E5_PHYSICAL] = {"gone": ([float(MULTILINGUAL_E5_LARGE.dim)], {"text": "deleted since"})}
    generations = await _loaded(store)

    await GenerationMover(generations, store, _Embedder(), sleep=_no_sleep).run()

    assert "gone" not in store.collections[E5_PHYSICAL]
    assert set(store.collections[E5_PHYSICAL]) == set(store.collections[KNOWLEDGE_COLLECTION])


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_bge")
async def test_moving_back_reuses_the_previous_generation_as_the_rollback_point() -> None:
    """Served by e5 after a switch, the registry names bge again: the move goes back into the
    generation bge built, not a third one."""
    store = _serving_bge(2)
    store.collections[E5_PHYSICAL] = dict(store.collections[KNOWLEDGE_COLLECTION])
    store.pointers[KNOWLEDGE_COLLECTION] = {
        "collection": KNOWLEDGE_COLLECTION, "physical": E5_PHYSICAL, "model": MULTILINGUAL_E5_LARGE.name,
        "previous": {"physical": KNOWLEDGE_COLLECTION, "model": BGE_SMALL_EN.name},
    }
    generations = await _loaded(store)

    building = generations.building(KNOWLEDGE_COLLECTION)
    assert building is not None and building.physical == KNOWLEDGE_COLLECTION


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_a_move_to_a_model_this_build_lacks_is_dropped_not_fatal() -> None:
    store = _serving_bge(2)
    store.pointers[KNOWLEDGE_COLLECTION]["building"] = {
        "physical": "x__vendor", "model": "vendor/gone", "stage": "copying",
    }

    generations = await _loaded(store)

    building = generations.building(KNOWLEDGE_COLLECTION)
    assert building is not None and building.model == MULTILINGUAL_E5_LARGE, "replaced by the registry's move"


# --- the service writes both generations while a move is on ------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_during_a_move_a_write_reaches_both_generations_each_by_its_model() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from ai_council_proto.ai_council.common.v1 import Fqn
    from ai_council_proto.ai_council.vector.v1 import (
        DeletePointsRequest,
        ListPointHashesRequest,
        UpsertRequest,
        VectorPoint,
    )
    from vector_service.servicer import VectorServiceImpl

    generations = await _loaded(_serving_bge(1))
    repo = AsyncMock()
    repo.list_point_hashes = AsyncMock(return_value=({}, ""))
    repo.delete_points = AsyncMock(return_value=1)
    embedder = MagicMock()
    embedder.embed_documents_async = AsyncMock(
        side_effect=lambda texts, _c, model: [[float(model.dim)] for _ in texts],
    )
    servicer = VectorServiceImpl(repo, embedder, generations)

    await servicer.upsert(UpsertRequest(  # type: ignore[attr-defined]
        collection_name=KNOWLEDGE_COLLECTION, points=[VectorPoint(id="1", fqn=Fqn(value="a"), text="t")],
    ))
    await servicer.delete_points(DeletePointsRequest(collection_name=KNOWLEDGE_COLLECTION, point_ids=["1"]))  # type: ignore[attr-defined]
    await servicer.list_point_hashes(ListPointHashesRequest(collection_name=KNOWLEDGE_COLLECTION, project_id="p"))  # type: ignore[attr-defined]

    written = {call.kwargs["collection_name"]: call.kwargs["vectors"] for call in repo.upsert.await_args_list}
    assert written == {
        KNOWLEDGE_COLLECTION: [[float(BGE_SMALL_EN.dim)]],
        E5_PHYSICAL: [[float(MULTILINGUAL_E5_LARGE.dim)]],
    }
    assert {call.args[0] for call in repo.delete_points.await_args_list} == {KNOWLEDGE_COLLECTION, E5_PHYSICAL}
    assert repo.list_point_hashes.await_args.kwargs["collection_name"] == E5_PHYSICAL, (
        "a writer hashes with the registry's model; the stored fingerprints it compares are that generation's"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("registry_names_e5")
async def test_the_operators_view_names_the_serving_and_the_registered_model_and_the_move() -> None:
    from unittest.mock import AsyncMock

    from ai_council_proto.ai_council.vector.v1 import ListGenerationsRequest
    from vector_service.servicer import VectorServiceImpl

    store = _serving_bge(5, text=lambda i: "" if i == 3 else f"text {i}")
    generations = await _loaded(store)
    await GenerationMover(generations, store, _Embedder(), sleep=_no_sleep).run()
    repo = AsyncMock()
    repo.count_points = AsyncMock(side_effect=ConnectionError("down"))

    view = await VectorServiceImpl(repo, AsyncMock(), generations).list_generations(ListGenerationsRequest())

    [one] = view.collections
    assert (one.collection, one.model, one.registered_model) == (
        KNOWLEDGE_COLLECTION, BGE_SMALL_EN.name, MULTILINGUAL_E5_LARGE.name,
    )
    assert one.points == -1, "a count that could not be read is not a count of zero"
    assert (one.building.physical, one.building.stage, one.building.failed) == (E5_PHYSICAL, "blocked", 1)
    assert one.building.failures[0].point_id == "p00003" and "no text" in one.building.failures[0].reason
