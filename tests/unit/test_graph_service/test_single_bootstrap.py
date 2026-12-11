"""The process connects to Neo4j exactly once, however many servers start at once.

``main()`` starts the HTTP lifespan and the gRPC server with one ``asyncio.gather``. Both
wanted a repository, and the guard was ``if _repository is None: … await connect()`` — a
read and a write separated by an await, which is not a guard at all. Both coroutines saw
``None``, both connected, and both ran ``_ensure_indexes`` CONCURRENTLY.

That is not merely wasteful. ``CREATE INDEX IF NOT EXISTS`` covers "the index is already
there", not "another connection is creating it right now": the loser raises
``EquivalentSchemaRuleAlreadyExists``, and concurrent schema writes can deadlock outright.
On a first boot against an empty database that left the index set half-created — with six
stack traces in the log, on every start, for a race nobody needed to know about.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service import main as main_module


@pytest.fixture(autouse=True)
def _reset_repository_global() -> Any:
    """The bootstrap is a module global; give each test a clean process."""
    main_module._repository = None  # noqa: SLF001 — the state under test
    yield
    main_module._repository = None  # noqa: SLF001


@pytest.mark.asyncio
async def test_concurrent_starts_build_one_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[object] = []
    connects: list[object] = []

    class _SlowRepository:
        def __init__(self) -> None:
            built.append(self)

        async def connect(self) -> None:
            # The await is the whole point: it is where the old guard let the second
            # coroutine through. A repository that connected instantly would pass the
            # broken code too, and the test would prove nothing.
            await asyncio.sleep(0)
            connects.append(self)

    monkeypatch.setattr(main_module, "Neo4jRepository", _SlowRepository)

    first, second = await asyncio.gather(
        main_module._connected_repository(),  # noqa: SLF001 — the unit under test
        main_module._connected_repository(),  # noqa: SLF001
    )

    assert len(built) == 1, built
    assert first is second
    assert len(connects) == 1, connects


@pytest.mark.asyncio
async def test_a_repository_is_published_only_once_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Publishing the global before ``connect()`` returns would move the race one layer
    down: the second caller would take a repository with no driver behind it."""
    seen_mid_connect: list[object] = []

    class _Repository:
        async def connect(self) -> None:
            seen_mid_connect.append(main_module._repository)  # noqa: SLF001
            await asyncio.sleep(0)

    monkeypatch.setattr(main_module, "Neo4jRepository", _Repository)

    await main_module._connected_repository()  # noqa: SLF001 — the unit under test

    assert seen_mid_connect == [None]


@pytest.mark.asyncio
async def test_a_failed_connect_does_not_leave_a_broken_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connect that raises must leave the global empty, so the next caller retries
    rather than inheriting a repository that never connected."""

    class _Failing:
        async def connect(self) -> None:
            raise RuntimeError("neo4j is down")

    monkeypatch.setattr(main_module, "Neo4jRepository", _Failing)

    with pytest.raises(RuntimeError, match="neo4j is down"):
        await main_module._connected_repository()  # noqa: SLF001

    assert main_module._repository is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_the_lifespan_and_grpc_share_the_same_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two repositories would mean two drivers, two connection pools and two index
    bootstraps for one process — the shape that produced the DDL race."""
    connects = 0

    class _Repository:
        async def connect(self) -> None:
            nonlocal connects
            connects += 1

        # The lifespan starts the datastore probe on it (DatastoreUnreachable).
        async def ping(self) -> None: ...

        async def close(self) -> None: ...

    monkeypatch.setattr(main_module, "Neo4jRepository", _Repository)
    monkeypatch.setattr(main_module, "set_repository", lambda _repo: None)

    async with main_module.lifespan(AsyncMock()):
        again = await main_module._connected_repository()  # noqa: SLF001
        assert again is main_module._repository  # noqa: SLF001

    assert connects == 1
