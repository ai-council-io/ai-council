"""A move between models at ten times the largest collection measured (ADR-199, the ×10 convention).

What grows here is the collection: `LARGEST_VECTOR_COLLECTION_POINTS` (`code_elements`, measured on
the stand; the number and its date are in `tests/scale_profile.py`) × `HEADROOM`. A move walks it
three times — copy, verify the old side, verify the new side — and the path holds at that size only
if every read is a page, every embedding call a page, and the pointer is written once per page
rather than per point or never.

The store is lazy: the old generation is arithmetic (point `i` holds text `t{i}`), the new one a bit
per point. Nothing here holds the collection; if the mover did — a set of every id, a page as large as
the collection — the bounds below say so by name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE, EmbeddingModel
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from vector_service.generation_move import GenerationMover
from vector_service.generations import Generations, generation_name

from tests.scale_profile import HEADROOM, LARGEST_VECTOR_COLLECTION_POINTS

POINTS = LARGEST_VECTOR_COLLECTION_POINTS * HEADROOM
NEW = generation_name(KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE)

#: The bounds a page must keep, set HERE rather than read from the module under test — a bound taken
#: from the mover's own constant moves with any mutation of it and holds nothing. A read page is at
#: most what one scroll may ask for anywhere in vector-service (`_SCROLL_PAGE_SIZE_MAX`); one embedding
#: call at most what an ONNX batch of this service is sized for.
_READ_CEILING = 5_000
_EMBED_CEILING = 1_024


def _id(i: int) -> str:
    return str(i)


@dataclass
class _LazyQdrant:
    built: bytearray = field(default_factory=lambda: bytearray(POINTS))
    pointers: dict[str, dict[str, Any]] = field(default_factory=dict)
    pointer_writes: int = 0
    largest_read: int = 0
    largest_write: int = 0

    async def read_generations(self) -> dict[str, dict[str, Any]]:
        return {c: dict(p) for c, p in self.pointers.items()}

    async def write_generation(self, payload: dict[str, Any]) -> None:
        self.pointer_writes += 1
        self.pointers[payload["collection"]] = payload

    async def collection_exists(self, name: str) -> bool:
        return name == KNOWLEDGE_COLLECTION

    async def ensure_collection(
        self, collection_name: str, *, vector_size: int | None = None, model_name: str = "",
    ) -> None:
        return None

    async def scroll_payloads(
        self, collection_name: str, *, limit: int, offset: str = "",
    ) -> tuple[list[tuple[str, dict[str, Any]]], str]:
        self.largest_read = max(self.largest_read, limit)
        start = int(offset) if offset else 0
        stop = min(start + limit, POINTS)
        positions = range(start, stop)
        if collection_name == NEW:
            positions = range(start, stop) if self.built.count(1, start, stop) == stop - start else [
                i for i in positions if self.built[i]
            ]
        page = [(_id(i), {"text": f"t{i}", "content_hash": "h"}) for i in positions]
        return page, (str(stop) if stop < POINTS else "")

    async def payloads(self, collection_name: str, point_ids: list[str]) -> dict[str, dict[str, Any]]:
        self.largest_read = max(self.largest_read, len(point_ids))
        if collection_name == NEW:
            return {p: {"text": f"t{p}"} for p in point_ids if self.built[int(p)]}
        return {p: {"text": f"t{p}"} for p in point_ids}

    async def upsert(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        ids: list[str] | None = None,
    ) -> int:
        assert collection_name == NEW and ids is not None
        self.largest_write = max(self.largest_write, len(ids))
        for point_id in ids:
            self.built[int(point_id)] = 1
        return len(ids)

    async def delete_points(self, collection_name: str, point_ids: list[str]) -> int:
        self.largest_write = max(self.largest_write, len(point_ids))
        return 0


@dataclass
class _Embedder:
    largest_batch: int = 0

    async def embed_documents_async(
        self, texts: list[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        self.largest_batch = max(self.largest_batch, len(texts))
        return [[0.0]] * len(texts)


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.mark.asyncio
async def test_a_move_of_ten_times_the_largest_collection_works_in_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move follows
        KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
    )
    store = _LazyQdrant(pointers={KNOWLEDGE_COLLECTION: {
        "collection": KNOWLEDGE_COLLECTION, "physical": KNOWLEDGE_COLLECTION, "model": BGE_SMALL_EN.name,
    }})
    generations = Generations(store)
    await generations.load([KNOWLEDGE_COLLECTION])
    embedder = _Embedder()

    await GenerationMover(generations, store, embedder, sleep=_no_sleep).run()

    assert store.built.count(1) == POINTS, "every point of the old generation reached the new one"
    assert generations.serving(KNOWLEDGE_COLLECTION).physical == NEW, "and the pointer switched"
    assert embedder.largest_batch <= _EMBED_CEILING, f"one embedding call took {embedder.largest_batch} texts"
    assert store.largest_read <= _READ_CEILING, f"one read asked for {store.largest_read} points"
    assert store.largest_write <= _READ_CEILING, f"one write carried {store.largest_write} points"
    # Once per page: never recorded is a move that restarts from zero; per point is a write storm.
    assert 3 * POINTS // _READ_CEILING <= store.pointer_writes <= 3 * POINTS // 64, (
        f"{store.pointer_writes} pointer writes over three passes of {POINTS} points"
    )

