"""graph-service asks Neo4j whether it answers from the moment it serves /metrics (DatastoreUnreachable).

2026-10-06: Neo4j refused every transaction for four and a half hours while graph-service stayed
up, so nothing that watched graph-service noticed. The lifespan now starts the shared datastore
probe with `Neo4jRepository.ping` — the query `/health/ready` runs through `check_connectivity` —
so the probe and readiness answer from ONE session double here and cannot disagree. The real
repository is driven; only the Neo4j session under it is replaced.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from ai_council_shared.datastore_probe import DATASTORE_CHECKED, DATASTORE_UP
from fastapi import FastAPI
from graph_service import health, queries
from graph_service import main as main_module
from graph_service.repository import Neo4jRepository
from neo4j.exceptions import ServiceUnavailable
from prometheus_client import REGISTRY


class _Result:
    async def single(self) -> dict[str, int]:
        return {"ok": 1}


class _Session:
    """A Neo4j session that answers, or refuses the way the driver does."""

    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.queries: list[str] = []

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def run(self, query: str, *_args: Any, **_kwargs: Any) -> _Result:
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return _Result()


async def _reading_since(since: float) -> float | None:
    for _ in range(300):
        checked = REGISTRY.get_sample_value(DATASTORE_CHECKED, {"datastore": "neo4j"})
        if checked is not None and checked >= since:
            return REGISTRY.get_sample_value(DATASTORE_UP, {"datastore": "neo4j"})
        await asyncio.sleep(0.01)
    raise AssertionError("graph-service's lifespan never checked Neo4j")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "up", "ready"),
    [
        (None, 1.0, "ok"),
        (ServiceUnavailable("Couldn't connect to neo4j:7687"), 0.0, "error"),
    ],
    ids=["answers", "refuses"],
)
async def test_the_lifespan_probes_neo4j_with_the_readiness_query(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, up: float, ready: str,
) -> None:
    session = _Session(error)
    repository = Neo4jRepository()
    monkeypatch.setattr(repository, "_get_session", lambda read_only=False: session)

    async def _closed() -> None:
        return None

    async def _connected() -> Neo4jRepository:
        return repository

    monkeypatch.setattr(repository, "close", _closed)
    monkeypatch.setattr(main_module, "_connected_repository", _connected)
    monkeypatch.setattr(main_module, "_datastore_probe_task", None)
    monkeypatch.setattr(health, "_neo4j_repo", None)

    since = time.time()
    async with main_module.lifespan(FastAPI()):
        assert await _reading_since(since) == up
        assert (await health.readiness())["status"] == ready
        probe = main_module._datastore_probe_task  # noqa: SLF001 — the task under test

    assert probe is not None
    # Bounded: a probe nobody cancelled loops for ever, and the test must say so, not hang.
    await asyncio.wait({probe}, timeout=5)
    assert probe.cancelled(), "the probe outlived the repository it checks"
    assert set(session.queries) == {queries.CHECK_CONNECTIVITY}, session.queries
