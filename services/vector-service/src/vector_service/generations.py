"""Which physical collection serves a logical collection name, which model built it, and the move to
another model in progress (ADR-199).

**What it does not do.** It does not copy a single point: the move itself is
`vector_service.generation_move`, which reads and writes through this module. Nor does it serve
several vector-service replicas coherently — the pointers live in this process's memory, read once at
start and changed only by this process; the product ships one replica. Nor does it delete a retired
generation: the previous one stays on disk as the rollback point until an operator removes it.

## Why the model is the store's and not the code's

The vectors live in Qdrant and the model that built them used to be read from
`embedding_model._MODEL_BY_COLLECTION` in code. Those change separately, and the window between them
embeds a question with one model against vectors of another. A generation pairs a physical collection
with the model that built it, and both are read from the same place — the pointer this service keeps
in its own store — so a request takes the pair once and cannot split it. The code registry keeps one
job: naming the model a collection SHOULD be on, which is what starts a move.

## The three starting states of a pointer

* recorded — the pointer says which physical collection and which model; that is what serves;
* absent, the collection exists — it predates generations, so it was built by
  `embedding_model.LEGACY_MODEL`, whatever the registry names today; recorded as such;
* absent, the collection does not exist — nothing was built yet; it starts on the registered model.

A recorded SERVING model this build does not declare is refused at start, naming the collection and
the model: serving it would embed questions with some other model. A BUILDING model this build does
not declare (a release rolled back in the middle of a move) only drops the move: what serves is fine.

## The move, as the pointer records it

When the serving model is not the registry's, the pointer carries a `building` section: the physical
collection being built beside the serving one, its model, the stage, the page cursor, the counts and
up to `FAILURE_SAMPLES` failures with their reasons. It is written after every page, so a restart
resumes where the last one stopped. A move to a model the collection already carried goes back into
that generation (`previous`), the rollback point. A blocked move is tried again from its verification
on the next start; a move whose target the registry no longer names is dropped.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from ai_council_shared.embedding_model import (
    LEGACY_MODEL,
    EmbeddingModel,
    model_for,
    model_named,
)

logger = logging.getLogger(__name__)

__all__ = [
    "FAILURE_SAMPLES",
    "Failure",
    "Generation",
    "GenerationStore",
    "Generations",
    "Move",
    "Pointer",
    "generation_name",
]

#: How many failures a move keeps with their reasons. The count is exact; the samples say why.
FAILURE_SAMPLES = 20

Stage = Literal["copying", "verifying_old", "verifying_new", "blocked"]


@dataclass(frozen=True)
class Generation:
    """One logical collection, the physical collection serving it, and the model that built it."""

    collection: str
    physical: str
    model: EmbeddingModel


@dataclass(frozen=True)
class Failure:
    """A point a move could not carry, and why — said where a person reads the move."""

    point_id: str
    reason: str


@dataclass(frozen=True)
class Move:
    """A generation being built beside the serving one, and how far it has got.

    Stages: `copying` walks the serving generation page by page; `verifying_old` walks it again and
    copies whatever the new one lacks or holds with another text; `verifying_new` walks the new one and
    removes what the old one no longer holds; `blocked` — points that could not be carried, named in
    `failures`, keep the pointer where it is.
    """

    physical: str
    model: EmbeddingModel
    stage: Stage = "copying"
    cursor: str = ""
    copied: int = 0
    failed: int = 0
    failures: tuple[Failure, ...] = ()
    last_error: str = ""
    started_at: str = ""
    updated_at: str = ""

    def failing(self, more: Iterable[Failure]) -> Move:
        """This move with ``more`` failures counted, the first `FAILURE_SAMPLES` kept by reason."""
        extra = tuple(more)
        return replace(
            self, failed=self.failed + len(extra),
            failures=(self.failures + extra)[:FAILURE_SAMPLES],
        )


@dataclass(frozen=True)
class Pointer:
    """Everything the store says about one logical collection."""

    serving: Generation
    building: Move | None = None
    #: The generation the last switch retired — `(physical, model name)` — the rollback point.
    previous: tuple[str, str] | None = None

    def to_payload(self) -> dict[str, Any]:
        """The document the store keeps for this collection."""
        payload: dict[str, Any] = {
            "collection": self.serving.collection,
            "physical": self.serving.physical,
            "model": self.serving.model.name,
        }
        if self.previous is not None:
            payload["previous"] = {"physical": self.previous[0], "model": self.previous[1]}
        if self.building is not None:
            move = self.building
            payload["building"] = {
                "physical": move.physical, "model": move.model.name, "stage": move.stage,
                "cursor": move.cursor, "copied": move.copied, "failed": move.failed,
                "failures": [{"id": f.point_id, "reason": f.reason} for f in move.failures],
                "last_error": move.last_error,
                "started_at": move.started_at, "updated_at": move.updated_at,
            }
        return payload


class GenerationStore(Protocol):
    """Where the pointers live — `QdrantRepository` in the service, a dict in tests."""

    async def read_generations(self) -> dict[str, dict[str, Any]]: ...

    async def write_generation(self, payload: dict[str, Any], /) -> None: ...

    async def collection_exists(self, name: str, /) -> bool: ...


def generation_name(collection: str, model: EmbeddingModel) -> str:
    """The physical name of ``collection``'s generation built by ``model``: `<name>__<model>`.

    The model's fastembed id with every character Qdrant would not keep in a URL path replaced, so
    `intfloat/multilingual-e5-large` becomes `intfloat-multilingual-e5-large`.
    """
    return f"{collection}__{re.sub(r'[^A-Za-z0-9_.-]+', '-', model.name)}"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _move_from(raw: Any, collection: str) -> Move | None:  # noqa: ANN401 — a stored JSON value
    """The stored move, or ``None`` when there is none or its model is not one this build carries."""
    if not isinstance(raw, dict):
        return None
    model = model_named(str(raw.get("model") or ""))
    if model is None:
        logger.warning(
            "Collection '%s' was moving to %s, a model this build does not carry; the move is "
            "dropped and generation '%s' stays on disk unused.",
            collection, raw.get("model"), raw.get("physical"),
        )
        return None
    stage = str(raw.get("stage") or "copying")
    return Move(
        physical=str(raw.get("physical") or ""),
        model=model,
        stage=stage if stage in ("copying", "verifying_old", "verifying_new", "blocked") else "copying",  # type: ignore[arg-type]
        cursor=str(raw.get("cursor") or ""),
        copied=int(raw.get("copied") or 0),
        failed=int(raw.get("failed") or 0),
        failures=tuple(
            Failure(str(f.get("id") or ""), str(f.get("reason") or ""))
            for f in raw.get("failures") or [] if isinstance(f, dict)
        ),
        last_error=str(raw.get("last_error") or ""),
        started_at=str(raw.get("started_at") or ""),
        updated_at=str(raw.get("updated_at") or ""),
    )


@dataclass
class Generations:
    """The pointer of each logical collection: what serves it, and the move to another model."""

    store: GenerationStore
    _pointers: dict[str, Pointer] = field(default_factory=dict)
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    async def load(self, collections: Iterable[str]) -> None:
        """Read every recorded pointer, record one for each collection that has none, and decide
        each collection's move: begin it, resume it, retry a blocked one, or drop a stale one."""
        recorded = await self.store.read_generations()
        for collection in collections:
            raw = recorded.get(collection)
            if raw is not None:
                pointer = self._parse(collection, raw)
            else:
                exists = await self.store.collection_exists(collection)
                pointer = Pointer(Generation(
                    collection, collection, LEGACY_MODEL if exists else model_for(collection),
                ))
                await self.store.write_generation(pointer.to_payload())
                logger.info(
                    "Recorded generation of '%s': physical '%s', model %s (%s)",
                    collection, pointer.serving.physical, pointer.serving.model.name,
                    "existing collection, built before generations" if exists else "not built yet",
                )
            planned = self._plan(pointer)
            if planned != pointer:
                await self.store.write_generation(planned.to_payload())
            self._pointers[collection] = planned

    def _parse(self, collection: str, raw: dict[str, Any]) -> Pointer:
        physical, model_name = str(raw.get("physical") or ""), str(raw.get("model") or "")
        model = model_named(model_name)
        if model is None:
            raise RuntimeError(
                f"collection '{collection}' is served by generation '{physical}', built by "
                f"{model_name}, and this build of vector-service does not carry that model. "
                "Serving it would embed questions with another model against its vectors. "
                "Next step: deploy a build whose embedding_model declares it, or move the "
                "pointer back to a generation this build can embed for.",
            )
        previous = raw.get("previous")
        return Pointer(
            serving=Generation(collection, physical, model),
            building=_move_from(raw.get("building"), collection),
            previous=(
                (str(previous.get("physical") or ""), str(previous.get("model") or ""))
                if isinstance(previous, dict) else None
            ),
        )

    @staticmethod
    def _plan(pointer: Pointer) -> Pointer:
        """What this start does about the move: the registry's model decides."""
        collection, serving = pointer.serving.collection, pointer.serving
        target = model_for(collection)
        move = pointer.building
        if target == serving.model:
            if move is not None:
                logger.info(
                    "Collection '%s' was moving to %s and the registry names %s again; the move is "
                    "dropped, generation '%s' stays on disk unused.",
                    collection, move.model.name, target.name, move.physical,
                )
            return replace(pointer, building=None)
        if move is not None and move.model == target:
            if move.stage == "blocked":
                logger.info(
                    "Collection '%s': the move to %s was blocked by %d point(s); verifying again.",
                    collection, target.name, move.failed,
                )
                return replace(pointer, building=replace(
                    move, stage="verifying_old", cursor="", failed=0, failures=(), updated_at=_now(),
                ))
            return pointer
        physical = (
            pointer.previous[0]
            if pointer.previous is not None and pointer.previous[1] == target.name
            else generation_name(collection, target)
        )
        logger.warning(
            "Collection '%s' is served by %s and the registry names %s: building generation '%s' "
            "beside it (ADR-199); the serving generation answers until the switch.",
            collection, serving.model.name, target.name, physical,
        )
        return replace(pointer, building=Move(physical, target, started_at=_now(), updated_at=_now()))

    def pointer(self, collection: str) -> Pointer:
        """Everything known about ``collection``; a name nothing loaded is served as itself."""
        pointer = self._pointers.get(collection)
        if pointer is not None:
            return pointer
        return Pointer(Generation(collection, collection, model_for(collection)))

    def serving(self, collection: str) -> Generation:
        """The generation answering for ``collection``."""
        return self.pointer(collection).serving

    def building(self, collection: str) -> Generation | None:
        """The generation being built for ``collection``, as a write target, or ``None``."""
        move = self.pointer(collection).building
        return None if move is None else Generation(collection, move.physical, move.model)

    def hashes_view(self, collection: str) -> Generation:
        """The generation whose stored fingerprints a WRITER compares against: the one built by the
        model the writer hashes with — the registry's. During a move that is the one being built;
        reading the serving one would make every point look stale to every writer at once."""
        building = self.building(collection)
        if building is not None and building.model == model_for(collection):
            return building
        return self.serving(collection)

    def moving(self) -> list[str]:
        """The collections with a move to carry on."""
        return [c for c, p in self._pointers.items() if p.building is not None]

    def all(self) -> list[Pointer]:
        """Every loaded pointer, for the operator's view."""
        return list(self._pointers.values())

    def lock(self, collection: str) -> asyncio.Lock:
        """The one lock under which ``collection``'s two generations are written together: a dual
        write, a move's page and the switch never interleave."""
        return self._locks.setdefault(collection, asyncio.Lock())

    async def record(self, collection: str, move: Move) -> None:
        """Persist ``move`` as the collection's progress, then hold it in memory."""
        pointer = replace(self.pointer(collection), building=replace(move, updated_at=_now()))
        await self.store.write_generation(pointer.to_payload())
        self._pointers[collection] = pointer

    async def switch(self, collection: str) -> Generation:
        """Serve the built generation: one write of the pointer, then one assignment in memory. The
        retired generation is remembered as `previous` — the rollback point. Call under `lock`."""
        pointer = self.pointer(collection)
        move = pointer.building
        if move is None:
            raise RuntimeError(f"collection '{collection}' has no generation being built to switch to")
        serving = Generation(collection, move.physical, move.model)
        switched = Pointer(
            serving=serving, building=None,
            previous=(pointer.serving.physical, pointer.serving.model.name),
        )
        await self.store.write_generation(switched.to_payload())
        self._pointers[collection] = switched
        logger.info(
            "Collection '%s' switched to generation '%s' (%s); '%s' (%s) stays as the rollback point.",
            collection, serving.physical, serving.model.name,
            pointer.serving.physical, pointer.serving.model.name,
        )
        return serving

    def models(self) -> tuple[EmbeddingModel, ...]:
        """Every model a serving or building generation needs — the models this process must load."""
        needed: dict[str, EmbeddingModel] = {}
        for pointer in self._pointers.values():
            needed.setdefault(pointer.serving.model.name, pointer.serving.model)
            if pointer.building is not None:
                needed.setdefault(pointer.building.model.name, pointer.building.model)
        return tuple(needed.values())
