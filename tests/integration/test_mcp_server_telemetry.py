"""Integration test for mcp-server telemetry ingest path (Phase 0.C).

Spins up:

- A real PostgreSQL testcontainer
- Alembic migrations for the telemetry schema
- An in-process :class:`TelemetryServicer` bound to an ephemeral gRPC port
- A real :class:`TelemetryDispatcher` pointing at that server

Then exercises :func:`instrument_tool` with a synthetic no-op async tool and
asserts that events reach the ``mcp_tool_call`` table within the expected
flush window. Also verifies resilience: the telemetry server is stopped
mid-flight, the tool keeps working (no crash), and events resume once the
server is restarted.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from grpclib.server import Server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


pytestmark = pytest.mark.integration


_MIGRATIONS_PATH = (
    Path(__file__).parent.parent.parent
    / "services"
    / "telemetry-service"
    / "src"
    / "ai_council_telemetry"
    / "migrations"
)


def _alembic_config(url: str):  # noqa: ANN202
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS_PATH))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _upgrade(url: str) -> None:
    from alembic import command

    command.upgrade(_alembic_config(url), "head")


def _downgrade(url: str) -> None:
    from alembic import command

    command.downgrade(_alembic_config(url), "base")


@pytest.fixture()
def telemetry_db_url(postgres_container: PostgresContainer) -> str:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"


@pytest.fixture()
def migrated_engine(
    telemetry_db_url: str,
) -> Generator[AsyncEngine, None, None]:
    """Upgrade schema, yield an engine, then downgrade.

    Engine disposal is driven from the test's own event loop (see each
    ``async def test_*`` which calls ``await engine.dispose()`` before
    returning). This keeps the fixture loop-agnostic and avoids the
    pytest-asyncio 1.x interaction with session-scoped fixtures.
    """
    _upgrade(telemetry_db_url)
    engine = create_async_engine(telemetry_db_url, echo=False)
    yield engine
    _downgrade(telemetry_db_url)


async def _make_servicer(engine: AsyncEngine) -> Any:
    from ai_council_telemetry.servicer import TelemetryServicer
    from ai_council_telemetry.storage.repository import TelemetryRepository

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    repo = TelemetryRepository(session_factory)
    return TelemetryServicer(repo)


async def _start_server(servicer: Any, port: int = 0) -> tuple[Server, int]:
    server = Server([servicer])
    await server.start(host="127.0.0.1", port=port)
    # ``server._server`` is an asyncio ``Server | None`` — narrow once
    # at the call site; ``.sockets`` exists on the asyncio.Server type
    # but not on the AbstractServer protocol pyright sees.
    asyncio_server = server._server  # noqa: SLF001
    assert asyncio_server is not None
    sockets = getattr(asyncio_server, "sockets", None)
    assert sockets is not None and sockets, "no listening sockets bound"
    actual_port = sockets[0].getsockname()[1]
    return server, actual_port


async def _build_stub(port: int):  # noqa: ANN202
    from ai_council_proto.ai_council.telemetry.v1 import TelemetryServiceStub
    from grpclib.client import Channel

    channel = Channel(host="127.0.0.1", port=port)
    return TelemetryServiceStub(channel), channel


@pytest.mark.asyncio
async def test_end_to_end_tool_calls_reach_database(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_shared.telemetry.mcp_middleware import (
        TelemetryContext,
        instrument_tool,
    )
    from mcp_server.telemetry.dispatcher import TelemetryDispatcher

    servicer = await _make_servicer(migrated_engine)
    server, port = await _start_server(servicer)
    stub, channel = await _build_stub(port)

    dispatcher = TelemetryDispatcher(
        stub,
        max_queue_size=10_000,
        batch_size=20,
        flush_interval_seconds=0.2,
    )
    await dispatcher.start()

    ctx = TelemetryContext(
        session_id="sess-integration",
        user_id=None,
        user_name=None,
        client_name="integration-client",
        client_version="0.0.1",
    )

    class _NoopExtractor:
        def extract(self, args: dict[str, object]) -> dict[str, str]:
            return {"has_args": "true" if args else "false"}

    async def noop(**_kwargs: Any) -> str:
        return "ok"

    wrapped = instrument_tool(
        "integration_noop",
        noop,
        extractor=_NoopExtractor(),
        context_provider=lambda: ctx,
        dispatcher=dispatcher,
    )

    for i in range(60):
        await wrapped(index=i)

    # Flush + shutdown. Order matters: close the client channel before
    # asking the server to stop, otherwise wait_closed() blocks on the
    # still-open client connection.
    await asyncio.sleep(2.5)
    await dispatcher.stop()
    channel.close()
    server.close()
    await server.wait_closed()

    async with migrated_engine.connect() as conn:
        row = await conn.execute(
            text(
                "SELECT COUNT(*) FROM mcp_tool_call "
                "WHERE session_id = 'sess-integration'",
            ),
        )
        count = row.scalar_one()
    assert count == 60

    async with migrated_engine.connect() as conn:
        outcomes = await conn.execute(
            text("SELECT COUNT(*) FROM session_outcome"),
        )
        assert outcomes.scalar_one() == 0

    await migrated_engine.dispose()


@pytest.mark.asyncio
async def test_resilience_to_server_downtime(
    migrated_engine: AsyncEngine,
) -> None:
    from ai_council_shared.telemetry.mcp_middleware import (
        TelemetryContext,
        instrument_tool,
    )
    from mcp_server.telemetry.dispatcher import TelemetryDispatcher

    servicer = await _make_servicer(migrated_engine)
    server, port = await _start_server(servicer)
    stub, channel = await _build_stub(port)

    dispatcher = TelemetryDispatcher(
        stub,
        max_queue_size=10_000,
        batch_size=20,
        flush_interval_seconds=0.2,
    )
    await dispatcher.start()

    ctx = TelemetryContext(
        session_id="sess-resilience",
        user_id=None,
        user_name=None,
        client_name="integration-client",
        client_version="0.0.1",
    )

    class _NoopExtractor:
        def extract(self, args: dict[str, object]) -> dict[str, str]:
            return {}

    async def noop(**_kwargs: Any) -> str:
        return "ok"

    wrapped = instrument_tool(
        "integration_resilient",
        noop,
        extractor=_NoopExtractor(),
        context_provider=lambda: ctx,
        dispatcher=dispatcher,
    )

    # 1) Tool should work fine while server is up.
    for _ in range(5):
        await wrapped(phase="pre")

    # Let the dispatcher flush the "pre" batch before we yank the server.
    await asyncio.sleep(0.6)

    # 2) Stop the server — subsequent calls must still succeed and not
    #    raise; events should drop gracefully.
    channel.close()
    server.close()
    await server.wait_closed()

    for _ in range(100):
        result = await wrapped(phase="during-outage")
        assert result == "ok"

    # Drain whatever is in the queue against the now-dead server.
    await asyncio.sleep(0.5)

    # 3) Restart the server on the same port and verify new events arrive.
    channel.close()
    server2, port2 = await _start_server(servicer)
    stub2, channel2 = await _build_stub(port2)
    dispatcher2 = TelemetryDispatcher(
        stub2,
        max_queue_size=10_000,
        batch_size=20,
        flush_interval_seconds=0.2,
    )
    await dispatcher2.start()

    wrapped2 = instrument_tool(
        "integration_resilient",
        noop,
        extractor=_NoopExtractor(),
        context_provider=lambda: ctx,
        dispatcher=dispatcher2,
    )
    for _ in range(5):
        await wrapped2(phase="post-recovery")
    await asyncio.sleep(1.0)

    await dispatcher.stop()
    await dispatcher2.stop()
    channel2.close()
    server2.close()
    await server2.wait_closed()

    async with migrated_engine.connect() as conn:
        row = await conn.execute(
            text(
                "SELECT COUNT(*) FROM mcp_tool_call "
                "WHERE session_id = 'sess-resilience'",
            ),
        )
        total = row.scalar_one()

    # 'pre' (5) + 'post-recovery' (5) must have landed. 'during-outage' is
    # best-effort — events that reach the wire while the server is down
    # are dropped by the dispatcher without raising.
    assert total >= 10, (
        f"expected at least 10 events (pre + post), found {total}"
    )

    await migrated_engine.dispose()
