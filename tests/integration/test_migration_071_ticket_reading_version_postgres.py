"""Migration 071 on a real PostgreSQL: the schema ALEMBIC builds, not the one the models declare.

ADR-173. The other ticket-record tests build their tables from ``Base.metadata``, so a model
that drifted from its migration would pass there and fail on the stand. Pinned here:

* a record written before 071 reads back as version 0 — each provider's first reading, which is
  what wrote it — and so lands in the re-read slice of a reading above it;
* a binding polled before 071 has no reading yet, so its re-read count is unknown (unset), not 0;
* the index that serves the slice exists;
* the downgrade takes both columns and the index away.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectRequest,
    ListProjectTicketSourcesRequest,
    ListTicketRecordsRequest,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "services" / "state-service" / "src" / "state_service" / "migrations"
)


def _url(container: PostgresContainer) -> str:
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
        f"/{container.dbname}"
    )


def _run(url: str, body: Any) -> Any:  # noqa: ANN401 — whatever the scenario returns
    # A fresh engine per asyncio.run: alembic runs its own loop in between, and an asyncpg
    # connection must never outlive the loop that opened it.
    async def run() -> Any:  # noqa: ANN401
        engine = create_async_engine(url, echo=False)
        try:
            return await body(engine)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _reset_public_schema(url: str) -> None:
    async def body(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    _run(url, body)


async def _columns(engine: Any) -> set[tuple[str, str]]:  # noqa: ANN401
    async with engine.connect() as conn:
        rows = await conn.execute(text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE column_name = 'reading_version'",
        ))
        return {(table, column) for table, column in rows}


async def _indexes(engine: Any) -> set[str]:  # noqa: ANN401
    async with engine.connect() as conn:
        return set((await conn.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'ticket_record'",
        ))).scalars())


def test_071_reads_old_records_as_the_first_reading_and_undoes_itself(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    _reset_public_schema(url)
    try:
        # The user and the project are made by today's code on today's schema, which is then
        # taken back to 070: made at 070 through the models, they would carry every column a
        # later migration adds.
        command.upgrade(cfg, "head")

        async def people(engine: Any) -> dict[str, str]:  # noqa: ANN401
            repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
            owner: Any = await repo.create_user(
                email=f"o-{uuid.uuid4()}@test.local", name="O", password_hash="x", role="admin",
            )
            project = await StateServiceImpl(repo).create_project(
                CreateProjectRequest(name="keycloak", owner_id=owner.id),
            )
            return {"owner": owner.id, "project": project.project.id}

        made = _run(url, people)
        command.downgrade(cfg, "070")

        async def before(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            source = str(uuid.uuid4())
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO project_ticket_source "
                        "(id, project_id, provider, base_url, project_identifier, owner_id, "
                        " last_poll_status) "
                        "VALUES (:id, :project, 'github', 'https://api.github.com', "
                        " 'keycloak/keycloak', :owner, 'OK')",
                    ),
                    {"id": source, "project": made["project"], "owner": made["owner"]},
                )
                await conn.execute(
                    text(
                        "INSERT INTO ticket_record (source_id, external_id, distill_status) "
                        "VALUES (:s, '52553', 'distilled'), (:s, '52868', 'pending')",
                    ),
                    {"s": source},
                )
            return {"project": made["project"], "source": source,
                    "columns": await _columns(engine)}

        seeded = _run(url, before)
        assert seeded["columns"] == set(), "070 has no reading_version — the control"

        command.upgrade(cfg, "head")

        async def after(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            servicer = StateServiceImpl(
                StateRepository(async_sessionmaker(engine, expire_on_commit=False)),
            )
            records = await servicer.list_ticket_records(
                ListTicketRecordsRequest(source_id=seeded["source"], read_before_version=1),
            )
            listed = await servicer.list_project_ticket_sources(
                ListProjectTicketSourcesRequest(project_id=seeded["project"]),
            )
            return {
                "reread": sorted((r.external_id, r.reading_version) for r in records.records),
                "binding": listed.sources[0],
                "columns": await _columns(engine),
                "indexes": await _indexes(engine),
            }

        got = _run(url, after)
        assert got["reread"] == [("52553", 0), ("52868", 0)]
        assert got["binding"].records_total == 2
        assert got["binding"].records_to_reread is None  # no poll has named its reading
        assert got["columns"] == {
            ("ticket_record", "reading_version"), ("project_ticket_source", "reading_version"),
        }
        assert "ix_ticket_record_source_reading_updated" in got["indexes"]

        command.downgrade(cfg, "070")

        async def downgraded(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            return {"columns": await _columns(engine), "indexes": await _indexes(engine)}

        back = _run(url, downgraded)
        assert back["columns"] == set()
        assert "ix_ticket_record_source_reading_updated" not in back["indexes"]
    finally:
        _reset_public_schema(url)
