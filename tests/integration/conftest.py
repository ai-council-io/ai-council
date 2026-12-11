"""Integration test fixtures using testcontainers.

Every server here runs the image the product ships, read from its compose file by
``shipped_image`` — never a tag written into a fixture (ADR-122).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Generator
from typing import Any

import pytest
import pytest_asyncio

from tests.integration.shipped_images import shipped_image

#: What SQLAlchemy's pool logs when it could not close a connection, and then carries on.
_POOL_CLOSE_FAILURE = "Exception closing connection"


@pytest.fixture(autouse=True)
def _pooled_connections_close_where_they_were_opened(
    caplog: pytest.LogCaptureFixture,
) -> Generator[None, None, None]:
    """Fail a test whose teardown could not close a pooled database connection.

    **What it does not catch.** A close failure logged under another logger or another message —
    it reads SQLAlchemy's pool, where the one measured class lands; a connection never closed at
    all, which logs nothing; and the Neo4j driver's version of the same mistake, which RAISES in
    teardown and so already shows as an error (`knowledge/note/97b4506c…`).

    The class it exists for: a SYNC fixture disposing an async engine through a private event
    loop while the ASYNC test opened the connections in pytest-asyncio's own loop. Every close then
    fails "attached to a different loop"; the pool logs that at ERROR and moves on, and a green
    test shows nothing. Measured 2026-09-22: 40 such failures under 42 green tests in three files,
    and a fourth file where they sat beside unrelated red assertions. The Neo4j half of the class
    had been written down since 2026-08-01, and a note did not stop it recurring on Postgres.

    Autouse, so it is set up before every fixture the test asks for and torn down after them —
    its teardown reads what theirs logged.
    """
    yield
    failures = [
        record.getMessage()
        for record in caplog.get_records("teardown")
        if record.levelno >= logging.ERROR
        and record.name.startswith("sqlalchemy.pool")
        and _POOL_CLOSE_FAILURE in record.getMessage()
    ]
    if failures:
        pytest.fail(
            f"{len(failures)} pooled connection(s) could not be closed in teardown — typically a "
            "sync fixture disposing an async engine through its own event loop while the test "
            "opened the connections in pytest-asyncio's loop. Make the fixture async "
            "(@pytest_asyncio.fixture) and `await engine.dispose()`; run a sync helper that "
            "calls asyncio.run (alembic) through asyncio.to_thread. First: " + failures[0],
        )


@pytest.fixture(scope="session")
def redis_container() -> Generator[Any, None, None]:
    """Start a Redis testcontainer for integration tests.

    Requires: testcontainers
    """
    pytest.importorskip("testcontainers")
    from testcontainers.community.redis import RedisContainer

    with RedisContainer(shipped_image("redis")) as container:
        yield container


@pytest_asyncio.fixture
async def redis_client(redis_container: Any) -> AsyncGenerator[Any, None]:
    """Per-test Redis client wired to the session container.

    Each test gets a fresh keyspace via FLUSHDB before yielding.
    """
    import redis.asyncio as redis

    host = redis_container.get_container_host_ip()
    port = redis_container.get_exposed_port(6379)
    client = redis.from_url(f"redis://{host}:{port}/0", decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture
async def configured_token_store(redis_client: Any) -> AsyncGenerator[Any, None]:
    """Bind the api-gateway token_store module to the per-test Redis client.

    The module keeps Redis state and registered Lua scripts in module-level
    globals; tests must reset them after use so subsequent tests do not see
    stale references to a closed pool.
    """
    from api_gateway import token_store

    original_pool = token_store._pool
    original_rotate = token_store._lua_rotate
    original_revoke = token_store._lua_revoke_family

    token_store._pool = redis_client
    token_store._lua_rotate = redis_client.register_script(token_store.LUA_ROTATE)
    token_store._lua_revoke_family = redis_client.register_script(
        token_store.LUA_REVOKE_FAMILY
    )
    try:
        yield token_store
    finally:
        token_store._pool = original_pool
        token_store._lua_rotate = original_rotate
        token_store._lua_revoke_family = original_revoke


@pytest.fixture(scope="session")
def neo4j_container() -> Generator[Any, None, None]:
    """Start a Neo4j testcontainer for integration tests.

    Requires: testcontainers[neo4j]
    """
    pytest.importorskip("testcontainers")
    from testcontainers.community.neo4j import Neo4jContainer

    with Neo4jContainer(shipped_image("neo4j")).with_env(
        "NEO4J_AUTH", "neo4j/password"
    ) as neo4j:
        asyncio.run(_bootstrap_graph_schema(neo4j.get_connection_url()))
        yield neo4j


async def _bootstrap_graph_schema(uri: str) -> None:
    """Give the container the schema graph-service gives production on start.

    The indexes decide the PLAN, and a test that measures time or reads a plan measures the
    schema it ran on. A query that pins an index (``USING TEXT INDEX``, ADR-137 and ADR-169)
    still answers on a database without it — ``dbms.cypher.hints_error`` is false, so the hint
    becomes a notification and the query runs unindexed (measured 2026-09-26) — which is exactly
    why no functional test notices a missing index and a volume test must not run without it.
    Test files used to create the indexes they happened to know about; this runs the production
    bootstrap itself (`Neo4jRepository._ensure_indexes`), once, and waits until every index is
    ONLINE. The tests' own ``DETACH DELETE`` clears data and leaves the schema.

    Driver opened and closed inside this one ``asyncio.run``: a driver closed from another
    event loop poisons the next test's connections (``knowledge/note/97b4506c…``).
    """
    from unittest.mock import patch

    from graph_service.repository import Neo4jRepository
    from neo4j import AsyncGraphDatabase

    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    try:
        with patch("graph_service.repository.settings") as mock_settings:
            mock_settings.neo4j_database = "neo4j"
            await Neo4jRepository(driver=driver)._ensure_indexes()  # noqa: SLF001 - the bootstrap is the subject
        async with driver.session(database="neo4j") as session:
            await session.run("CALL db.awaitIndexes(300)")
    finally:
        await driver.close()


@pytest.fixture(scope="session")
def qdrant_container() -> Generator[Any, None, None]:
    """Start a Qdrant testcontainer for integration tests.

    Requires: testcontainers
    """
    pytest.importorskip("testcontainers")
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    container = (
        DockerContainer(shipped_image("qdrant/qdrant"))
        .with_exposed_ports(6333, 6334)
        .waiting_for(LogMessageWaitStrategy("Actix runtime found"))
    )
    with container as qdrant:
        yield qdrant


@pytest.fixture(scope="session")
def postgres_container() -> Generator[Any, None, None]:
    """Start a PostgreSQL testcontainer for integration tests.

    Requires: testcontainers[postgres]
    """
    pytest.importorskip("testcontainers")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(shipped_image("postgres")) as pg:
        yield pg
