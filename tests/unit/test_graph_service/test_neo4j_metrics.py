"""Neo4j query-latency instrumentation (T13.1.b).

Drives the REAL ``Neo4jRepository`` methods (the existing graph-service tests
mock the repo wholesale, bypassing the ``@_timed_query`` decorator) against a
fake driver, and asserts ``neo4j_query_duration_seconds`` is observed with the
right ``operation`` label.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.repository import Neo4jRepository
from prometheus_client import REGISTRY


def _repo(*, single: Any = None, data: list[dict[str, Any]] | None = None) -> Neo4jRepository:
    """Build a repository whose driver yields a fake session.

    ``session.run`` returns a result exposing ``single`` / ``data`` so the
    decorated repo methods complete their full run+consume path.
    """
    result = AsyncMock()
    result.single = AsyncMock(return_value=single)
    result.data = AsyncMock(return_value=data or [])

    session = AsyncMock()
    session.run = AsyncMock(return_value=result)

    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=None)

    driver = MagicMock()
    driver.session = MagicMock(return_value=ctx)
    return Neo4jRepository(driver=driver)


def _count(operation: str) -> float:
    return (
        REGISTRY.get_sample_value(
            "neo4j_query_duration_seconds_count", {"operation": operation},
        )
        or 0.0
    )


@pytest.mark.asyncio
async def test_query_observes_histogram_with_query_label() -> None:
    repo = _repo(data=[{"x": 1}])
    before = _count("query")
    rows = await repo.query("RETURN 1 AS x")
    assert rows == [{"x": 1}]
    assert _count("query") == before + 1.0


@pytest.mark.asyncio
async def test_upsert_node_observes_with_its_own_operation_label() -> None:
    repo = _repo(single={"n": {"fqn": "pkg.A"}})
    before = _count("upsert_node")
    out = await repo.upsert_node("Class", "pkg.A", {"fqn": "pkg.A"})
    assert out == {"fqn": "pkg.A"}
    assert _count("upsert_node") == before + 1.0


@pytest.mark.asyncio
async def test_create_edge_observes_with_create_edge_label() -> None:
    # A WRITE, so the histogram is shown to carry more than the read path. It
    # used to be `traverse`, until that operation was deleted with the broken
    # RPC it served (AF-98) — the label mattered, not which query wore it.
    repo = _repo(single={"r": {"weight": 1}}, data=[])
    before = _count("create_edge")
    await repo.create_edge("pkg.A", "pkg.B", "DEPENDS_ON", {})
    assert _count("create_edge") == before + 1.0


@pytest.mark.asyncio
async def test_each_operation_has_a_distinct_label() -> None:
    # Distinct labels let a load test see WHICH query class dominates.
    repo = _repo(single={"upserted": 2}, data=[])
    b_batch = _count("batch_upsert")
    b_query = _count("query")
    await repo.batch_upsert("Class", [{"fqn": "a", "properties": {}}])
    await repo.query("MATCH (n) RETURN n")
    assert _count("batch_upsert") == b_batch + 1.0
    assert _count("query") == b_query + 1.0
