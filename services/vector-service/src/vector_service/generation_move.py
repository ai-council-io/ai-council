"""Build a collection's generation for another model beside the serving one, then switch (ADR-199).

**What it does not do.** It does not decide that a collection moves: `Generations.load` does, from
the registry. It does not delete the retired generation — that stays on disk as the rollback point.
It does not protect against a dual write that failed on the new generation's side after the
verification passed: such a writer got an error and its retry rewrites both. And it costs what it
costs: every text of the collection is embedded once more by the new model, and a point whose stored
fingerprint is not the hash of its own text (knowledge entries: theirs is taken from title, type and
the entry's body hash) is re-embedded once again by its writer, who finds it stale under the new model.

## The order of work, and why each step is where it is

1. **copying** — the serving generation page by page. Texts are embedded OUTSIDE the lock (that is the
   slow part); under the lock the page is read again and only points whose text did not change are
   written. A point changed or deleted meanwhile was already written to both generations by the
   service's dual write, so skipping it loses nothing and writing it would bring back the old text.
2. **verifying_old** — the serving generation again: whatever the new one lacks, or holds with another
   text (a dual write that failed, a copy that raced), is carried now.
3. **verifying_new** — the new generation: whatever the old one no longer holds is removed (a copy
   could bring back a point deleted between its read and its write).
4. **switch** — one write of the pointer under the lock. With failures counted the move is `blocked`
   instead, its reasons in the pointer, and the next start verifies again.

Every step reads one page and records the cursor after it, so nothing holds the collection in memory
and a restart resumes on the page it stopped at. A step that raises is recorded in `last_error` and
retried with a growing pause; it never skips a page.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Any, Protocol

from ai_council_shared.embedding_model import EmbeddingModel
from ai_council_shared.embedding_text import embedding_text_hash_for

from vector_service.generations import Failure, Generation, Generations, Move

logger = logging.getLogger(__name__)

__all__ = ["COPY_PAGE", "RETRY_DELAYS_S", "VERIFY_PAGE", "GenerationMover"]

#: Points embedded per copy step. Embedding dominates a step; this bounds how long one step holds
#: the work it would redo after a restart, and how many texts sit in memory at once.
COPY_PAGE = 256
#: Points compared per verification step — payloads only, no embedding unless something differs.
VERIFY_PAGE = 1_000
#: Pauses after consecutive failed steps; the last repeats. A failing step is retried, never skipped.
RETRY_DELAYS_S = (5.0, 30.0, 120.0, 300.0)


class MoveStore(Protocol):
    """The part of `QdrantRepository` a move needs."""

    async def scroll_payloads(
        self, collection_name: str, *, limit: int, offset: str = "",
    ) -> tuple[list[tuple[str, dict[str, Any]]], str]: ...

    async def payloads(self, collection_name: str, point_ids: list[str]) -> dict[str, dict[str, Any]]: ...

    async def upsert(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        ids: list[str] | None = None,
    ) -> int: ...

    async def delete_points(self, collection_name: str, point_ids: list[str]) -> int: ...

    async def ensure_collection(
        self, collection_name: str, *, vector_size: int | None = None, model_name: str = "",
    ) -> None: ...


class MoveEmbedder(Protocol):
    async def embed_documents_async(
        self, texts: list[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]: ...


def carried_payload(payload: dict[str, Any], old: EmbeddingModel, new: EmbeddingModel) -> dict[str, Any]:
    """``payload`` as the new generation stores it.

    The fingerprint moves with the model when it can be recomputed: when the stored one is the hash
    of the point's own text under the old model — what the analysis and the hook write — the copy
    stamps the hash of the same text under the new one, which is what a writer hashing with the new
    model computes. Otherwise (a knowledge entry hashes its title, type and body hash, not its text)
    the old fingerprint is kept: its writer will find it stale and write it once more.
    """
    text = str(payload.get("text") or "")
    stored = str(payload.get("content_hash") or "")
    if stored and stored == embedding_text_hash_for(text, old):
        return {**payload, "content_hash": embedding_text_hash_for(text, new)}
    return dict(payload)


class GenerationMover:
    """Carries every collection with a move in its pointer, one step at a time."""

    def __init__(
        self,
        generations: Generations,
        store: MoveStore,
        embedder: MoveEmbedder,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._generations = generations
        self._store = store
        self._embedder = embedder
        self._sleep = sleep

    async def run(self) -> None:
        """Carry each moving collection until it switches or blocks."""
        for collection in self._generations.moving():
            await self.carry(collection)

    async def carry(self, collection: str) -> None:
        """Steps until the collection switches, blocks, or has nothing to move."""
        failures_in_a_row = 0
        prepared = False
        while True:
            pointer = self._generations.pointer(collection)
            move = pointer.building
            if move is None or move.stage == "blocked":
                return
            try:
                if not prepared:
                    await self._store.ensure_collection(
                        move.physical, vector_size=move.model.dim, model_name=move.model.name,
                    )
                    prepared = True
                if await self._step(collection, pointer.serving, move):
                    return
                failures_in_a_row = 0
            except Exception as exc:  # noqa: BLE001 — recorded where a person reads it, then retried
                delay = RETRY_DELAYS_S[min(failures_in_a_row, len(RETRY_DELAYS_S) - 1)]
                failures_in_a_row += 1
                logger.warning(
                    "Move of '%s' to %s failed at stage %s (cursor %r); retrying in %.0f s",
                    collection, move.model.name, move.stage, move.cursor, delay, exc_info=True,
                )
                reason = f"{type(exc).__name__}: {exc}"[:500]
                try:
                    await self._generations.record(collection, replace(move, last_error=reason))
                except Exception:  # noqa: BLE001 — the store itself is down; the log has the cause
                    logger.warning("Could not record the failed step of '%s'", collection, exc_info=True)
                await self._sleep(delay)

    async def _step(self, collection: str, old: Generation, move: Move) -> bool:
        """One page of the current stage; ``True`` when the move is over (switched or blocked)."""
        new = Generation(collection, move.physical, move.model)
        if move.stage == "copying":
            page, cursor = await self._store.scroll_payloads(old.physical, limit=COPY_PAGE, offset=move.cursor)
            carried, failed = await self._carry_points(collection, old, new, page)
            moved = replace(move, cursor=cursor, copied=move.copied + carried, last_error="").failing(failed)
            if not cursor:
                # Verification re-finds every point the new generation lacks, these included: counting
                # them from zero there makes `failed` the number of points, not of attempts.
                moved = replace(moved, stage="verifying_old", failed=0, failures=())
            await self._generations.record(collection, moved)
            return False
        if move.stage == "verifying_old":
            page, cursor = await self._store.scroll_payloads(old.physical, limit=VERIFY_PAGE, offset=move.cursor)
            held = await self._store.payloads(new.physical, [point_id for point_id, _ in page])
            differing = [
                (point_id, payload) for point_id, payload in page
                if point_id not in held or held[point_id].get("text") != payload.get("text")
            ]
            carried, failed = await self._carry_points(collection, old, new, differing)
            moved = replace(move, cursor=cursor, copied=move.copied + carried, last_error="").failing(failed)
            if not cursor:
                moved = replace(moved, stage="verifying_new")
            await self._generations.record(collection, moved)
            return False
        page, cursor = await self._store.scroll_payloads(new.physical, limit=VERIFY_PAGE, offset=move.cursor)
        async with self._generations.lock(collection):
            ids = [point_id for point_id, _ in page]
            still_old = await self._store.payloads(old.physical, ids)
            departed = [point_id for point_id in ids if point_id not in still_old]
            if departed:
                await self._store.delete_points(new.physical, departed)
            if cursor:
                await self._generations.record(collection, replace(move, cursor=cursor, last_error=""))
                return False
            if move.failed:
                await self._generations.record(collection, replace(move, stage="blocked", cursor="", last_error=""))
                logger.warning(
                    "Move of '%s' to %s is blocked: %d point(s) could not be carried (first: %s)",
                    collection, move.model.name, move.failed,
                    "; ".join(f"{f.point_id}: {f.reason}" for f in move.failures[:3]),
                )
                return True
            await self._generations.switch(collection)
            return True

    async def _carry_points(
        self,
        collection: str,
        old: Generation,
        new: Generation,
        points: Sequence[tuple[str, dict[str, Any]]],
    ) -> tuple[int, list[Failure]]:
        """Write ``points`` into the new generation; how many were written, and the ones that cannot be."""
        failed = [
            Failure(point_id, "the point carries no text to embed (payload `text` is empty)")
            for point_id, payload in points if not str(payload.get("text") or "")
        ]
        embeddable = [(point_id, payload) for point_id, payload in points if str(payload.get("text") or "")]
        if not embeddable:
            return 0, failed
        # The slow part, outside the lock: the dual write and the other steps go on meanwhile.
        vectors = await self._embedder.embed_documents_async(
            [str(payload["text"]) for _, payload in embeddable], collection, new.model,
        )
        async with self._generations.lock(collection):
            # Read again under the lock: a point changed or deleted since the page was read was
            # written to both generations by the dual write, and writing the old text now would undo it.
            current = await self._store.payloads(old.physical, [point_id for point_id, _ in embeddable])
            kept = [
                (point_id, carried_payload(payload, old.model, new.model), vector)
                for (point_id, payload), vector in zip(embeddable, vectors, strict=True)
                if point_id in current and current[point_id].get("text") == payload.get("text")
            ]
            if kept:
                await self._store.upsert(
                    new.physical,
                    vectors=[vector for _, _, vector in kept],
                    payloads=[payload for _, payload, _ in kept],
                    ids=[point_id for point_id, _, _ in kept],
                )
        return len(kept), failed
