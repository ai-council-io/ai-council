"""A search question never waits behind stored texts being embedded; stored texts go in slices.

Measured 2026-10-08 on the stand host, the knowledge collection's own texts: `multilingual-e5-large`
takes 101 s for a 256-text batch and 1.0 s for 4 texts (8 intra-op threads); a 200-text analysis page
on `bge-small-en-v1.5` holds a thread ~4 s. With every model on one thread a question waited behind
all of it. Slicing alone bounded the wait to one slice, and the live move of the knowledge collection
showed that is not enough: with the container's 4 threads a slice of e5 takes ~2 s, and searches
answered at a median of 567 ms and up to 3.2 s (code search up to 4.4 s) against ~0.15 s before.

So questions have their own thread and do not queue behind documents at all, and documents still go
in slices — so that two writers interleave and one batch never holds the memory of a whole page.

What this does not do: a question still shares the CPU with a slice in flight (its own compute is
5–40 ms), and documents from N writers share one thread among themselves.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import numpy
import pytest
from ai_council_shared.embedding_model import model_for
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from vector_service.embedder import DOCUMENT_SLICE, Embedder

#: Set here rather than read from the module: a bound taken from the code under test moves with any
#: mutation of it. One slice of e5-large on this host is ~1 s at 4 texts and ~2 s at 8.
_SLICE_CEILING = 8


class _GatedModel:
    """Records every call; the first call blocks until the test lets it go."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int]] = []
        #: The number in the first text of every call ("passage: d:103" -> 103), in call order.
        self.firsts: list[int] = []
        self.first_started = threading.Event()
        self.release = threading.Event()

    def embed(self, texts: list[str], batch_size: int = 256, **_: Any) -> list[Any]:  # noqa: ANN401
        # The model's own prefixes sit in front ("passage: d:3"), so the side is found inside.
        side = "query" if texts and "q:" in texts[0] else "documents"
        self.calls.append((side, len(texts), batch_size))
        self.firsts.append(int(float(texts[0].rsplit(":", 1)[-1])) if texts else -1)
        if len(self.calls) == 1:
            self.first_started.set()
            self.release.wait(timeout=10)
        return [numpy.array([float(t.split(":")[-1]), 0.0]) for t in texts]


def _embedder() -> tuple[Embedder, _GatedModel]:
    instance = Embedder()
    model = _GatedModel()
    instance._models[model_for(KNOWLEDGE_COLLECTION).name] = model  # type: ignore[assignment]  # noqa: SLF001
    return instance, model


def test_the_slice_is_small_enough_that_a_question_waits_about_a_second() -> None:
    assert 1 <= DOCUMENT_SLICE <= _SLICE_CEILING


@pytest.mark.asyncio
async def test_a_question_is_answered_while_a_document_slice_is_still_running() -> None:
    embedder, model = _embedder()
    documents = [f"d:{i}" for i in range(DOCUMENT_SLICE * 3)]

    batch = asyncio.create_task(embedder.embed_documents_async(documents, KNOWLEDGE_COLLECTION))
    await asyncio.to_thread(model.first_started.wait, 10)
    try:
        answer = await asyncio.wait_for(embedder.embed_query_async("q:7", KNOWLEDGE_COLLECTION), timeout=5)
    finally:
        model.release.set()
    vectors = await batch

    assert answer == [7.0, 0.0], "the question waited for the slice to be let go"
    assert [v[0] for v in vectors] == [float(i) for i in range(len(documents))], "order kept across slices"


@pytest.mark.asyncio
async def test_documents_from_two_writers_interleave_by_slice() -> None:
    """Slices still matter on the document thread: the second writer's first slice runs before the
    first writer's last, so one large batch does not hold every other write behind it."""
    embedder, model = _embedder()
    model.release.set()
    first = [f"d:{i}" for i in range(DOCUMENT_SLICE * 4)]
    second = [f"d:{100 + i}" for i in range(DOCUMENT_SLICE)]

    await asyncio.gather(
        embedder.embed_documents_async(first, KNOWLEDGE_COLLECTION),
        embedder.embed_documents_async(second, KNOWLEDGE_COLLECTION),
    )

    writers = ["second" if number >= 100 else "first" for number in model.firsts]
    assert writers.count("second") == 1 and writers.count("first") == 4, model.firsts
    assert writers.index("second") < len(writers) - 1, (
        f"the second writer waited for the whole of the first batch: {model.firsts}"
    )


@pytest.mark.asyncio
async def test_no_call_reaches_the_model_with_more_than_one_slice() -> None:
    embedder, model = _embedder()
    model.release.set()

    vectors = await embedder.embed_documents_async([f"d:{i}" for i in range(257)], KNOWLEDGE_COLLECTION)

    assert len(vectors) == 257
    assert max(n for _, n, _ in model.calls) <= DOCUMENT_SLICE
    assert max(b for _, _, b in model.calls) <= DOCUMENT_SLICE, "fastembed's own batch is bounded too"


def test_the_synchronous_path_bounds_the_model_batch_as_well() -> None:
    embedder, model = _embedder()
    model.release.set()

    embedder.embed_documents([f"d:{i}" for i in range(40)], KNOWLEDGE_COLLECTION)

    assert max(b for _, _, b in model.calls) <= DOCUMENT_SLICE
