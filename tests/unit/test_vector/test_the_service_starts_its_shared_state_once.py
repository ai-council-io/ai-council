"""vector-service builds its store client, generations and embedder ONCE per process.

The HTTP lifespan and the gRPC start used to build their own concurrently under `asyncio.gather`;
each found nothing built yet, so every start loaded the embedding model twice (two "Loading embedding
model" lines in every start log, measured 2026-10-08). On multilingual-e5-large (ADR-199 stage 3)
that is ~2.2 GB of memory for nothing, and two readings of the generation pointers could disagree.
This drives the real `main()` with the store, the model and both listeners stood in for.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from vector_service import main as service_main


@pytest.mark.asyncio
async def test_both_servers_share_one_start() -> None:
    embedders: list[Any] = []
    generations: list[Any] = []

    def make_embedder() -> Any:  # noqa: ANN401
        embedder = MagicMock()
        embedders.append(embedder)
        return embedder

    def make_generations(_repository: Any) -> Any:  # noqa: ANN401
        loaded = MagicMock()
        loaded.load = AsyncMock()
        loaded.models.return_value = ()
        generations.append(loaded)
        return loaded

    served: list[Any] = []

    async def serve_grpc(servicers: list[Any], **_kw: Any) -> None:
        served.append(servicers[0])

    with (
        patch.object(service_main, "QdrantRepository", return_value=MagicMock(connect=AsyncMock(), close=AsyncMock())),
        patch.object(service_main, "Embedder", side_effect=make_embedder),
        patch.object(service_main, "Generations", side_effect=make_generations),
        patch.object(service_main, "serve_grpc", side_effect=serve_grpc),
        patch.object(service_main, "setup_tracing"),
        patch.object(service_main.uvicorn.Server, "serve", AsyncMock()),
    ):
        await service_main.main()

    assert len(embedders) == 1, f"{len(embedders)} embedders built — the model loads once per build"
    embedders[0].warmup.assert_called_once()
    assert len(generations) == 1, "the generation pointers are read once, so both servers see one answer"
    [servicer] = served
    assert servicer._embedder is embedders[0]  # noqa: SLF001 — the shared one, not a second
