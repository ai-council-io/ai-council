"""state-service asks PostgreSQL whether it answers from the moment it serves /metrics.

The lifespan starts the shared datastore probe (`DatastoreUnreachable`) with `ping_database` —
the transaction `/health/ready` runs — so the probe and readiness answer from ONE engine double
here and cannot disagree. Only the engine is replaced; the lifespan and readiness are the real ones.
"""
from __future__ import annotations

import asyncio
import time

import pytest
from ai_council_shared.datastore_probe import DATASTORE_CHECKED, DATASTORE_UP
from fastapi import FastAPI
from prometheus_client import REGISTRY
from state_service import health
from state_service import main as main_module


class _Engine:
    """An engine whose transactions run `SELECT 1`, or are refused the way asyncpg refuses them."""

    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.statements: list[str] = []
        self.disposed = False

    def begin(self) -> _Engine:
        return self

    async def __aenter__(self) -> _Engine:
        if self.error is not None:
            raise self.error
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def execute(self, statement: object) -> None:
        self.statements.append(str(statement))

    async def dispose(self) -> None:
        self.disposed = True


async def _reading_since(since: float) -> float | None:
    for _ in range(300):
        checked = REGISTRY.get_sample_value(DATASTORE_CHECKED, {"datastore": "postgres"})
        if checked is not None and checked >= since:
            return REGISTRY.get_sample_value(DATASTORE_UP, {"datastore": "postgres"})
        await asyncio.sleep(0.01)
    raise AssertionError("state-service's lifespan never checked PostgreSQL")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "up", "ready"),
    [
        (None, 1.0, "ok"),
        (OSError("Connect call failed ('172.30.1.5', 5432)"), 0.0, "error"),
    ],
    ids=["answers", "refuses"],
)
async def test_the_lifespan_probes_postgres_with_the_readiness_query(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, up: float, ready: str,
) -> None:
    engine = _Engine(error)
    monkeypatch.setattr(main_module, "_create_engine", lambda: engine)
    monkeypatch.setattr(main_module, "_engine", None)
    monkeypatch.setattr(main_module, "_repository", None)
    monkeypatch.setattr(main_module, "_datastore_probe_task", None)
    monkeypatch.setattr(health, "_engine", None)

    since = time.time()
    async with main_module.lifespan(FastAPI()):
        assert await _reading_since(since) == up
        assert (await health.readiness())["status"] == ready
        probe = main_module._datastore_probe_task  # noqa: SLF001 — the task under test

    assert probe is not None
    # Bounded: a probe nobody cancelled loops for ever, and the test must say so, not hang.
    await asyncio.wait({probe}, timeout=5)
    assert probe.cancelled(), "the probe outlived the engine it checks"
    assert engine.disposed
    if error is None:
        assert set(engine.statements) == {"SELECT 1"}, engine.statements
