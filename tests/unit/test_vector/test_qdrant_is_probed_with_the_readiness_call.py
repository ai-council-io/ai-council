"""vector-service asks Qdrant whether it answers from the moment it serves /metrics.

The lifespan starts the shared datastore probe (`DatastoreUnreachable`) with
`QdrantRepository.ping` — the call `/health/ready` makes through `check_connectivity` — so the
probe and readiness answer from ONE client double here and cannot disagree. The real repository
and lifespan are driven; only the Qdrant client under them is replaced.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_shared.datastore_probe import DATASTORE_CHECKED, DATASTORE_UP
from prometheus_client import REGISTRY
from vector_service import health
from vector_service import main as main_module
from vector_service.repository import QdrantRepository


class _Client:
    """A Qdrant client that lists its collections, or refuses the way httpx does."""

    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.calls = 0
        self.closed = False

    async def get_collections(self) -> object:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return SimpleNamespace(collections=[])

    async def close(self) -> None:
        self.closed = True


async def _reading_since(since: float) -> float | None:
    for _ in range(300):
        checked = REGISTRY.get_sample_value(DATASTORE_CHECKED, {"datastore": "qdrant"})
        if checked is not None and checked >= since:
            return REGISTRY.get_sample_value(DATASTORE_UP, {"datastore": "qdrant"})
        await asyncio.sleep(0.01)
    raise AssertionError("vector-service's lifespan never checked Qdrant")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "up", "ready"),
    [
        (None, 1.0, "ok"),
        (ConnectionRefusedError("[Errno 111] Connection refused"), 0.0, "error"),
    ],
    ids=["answers", "refuses"],
)
async def test_the_lifespan_probes_qdrant_with_the_readiness_call(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, up: float, ready: str,
) -> None:
    client = _Client(error)
    repository = QdrantRepository(client=client)  # type: ignore[arg-type] — the double under test
    embedder: Any = SimpleNamespace(is_ready=True)
    started = main_module._Started(repository, generations=None, embedder=embedder)  # type: ignore[arg-type]  # noqa: SLF001
    monkeypatch.setattr(health, "_qdrant_repo", None)
    monkeypatch.setattr(health, "_embedder", None)

    app = main_module.create_app(started)
    since = time.time()
    async with app.router.lifespan_context(app):
        assert await _reading_since(since) == up
        assert (await health.readiness())["status"] == ready

    probes = [t for t in asyncio.all_tasks() if t.get_name() == "datastore-probe:qdrant"]
    # Bounded: a probe nobody cancelled loops for ever, and the test must say so, not hang.
    await asyncio.wait(set(probes), timeout=5)
    assert probes, "the lifespan started no Qdrant probe"
    assert all(t.cancelled() for t in probes), "the probe outlived the client it checks"
    assert client.calls >= 2  # the probe's check and readiness's, through the same client
