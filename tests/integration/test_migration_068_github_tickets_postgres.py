"""Migration 068 on a real PostgreSQL: the schema ALEMBIC builds, not the one the models declare.

ADR-173 / ADR-174. Every other ticket-source test builds its tables from ``Base.metadata``, so a
model that drifted from its migration would pass there and fail on the stand. Pinned here:

* before 068 the database refuses a ``github`` binding (the control: the CHECK is live, so the
  acceptance after the upgrade is the migration's doing);
* a binding made before 068 reads back with NO horizon — the whole history it imported — and
  the servicer counts its records;
* after 068 a GitHub binding with a horizon is stored, and a provider nobody listed still is not;
* the two slice indexes exist;
* the downgrade refuses while a GitHub row exists, and restores the Redmine-only CHECK once none
  does.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AddProjectTicketSourceRequest,
    CreateProjectRequest,
    ListProjectTicketSourcesRequest,
)
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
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
_HORIZON = datetime(2026, 6, 1, tzinfo=UTC)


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


async def _insert_binding(engine: Any, project_id: str, owner_id: str, provider: str) -> str:  # noqa: ANN401
    source_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO project_ticket_source "
                "(id, project_id, provider, base_url, project_identifier, owner_id) "
                "VALUES (:id, :project, :provider, 'https://x.example', :ident, :owner)",
            ),
            {"id": source_id, "project": project_id, "provider": provider,
             "ident": f"{provider}-{source_id[:8]}", "owner": owner_id},
        )
    return source_id


def test_068_admits_github_keeps_old_bindings_whole_and_undoes_itself(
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
        # The user and the projects are made by today's code, on today's schema, and the schema
        # is then taken back to 067: made at 067 through the models, they would carry every
        # column a later migration added (070's purge columns broke this test that way).
        command.upgrade(cfg, "head")

        async def people(engine: Any) -> dict[str, str]:  # noqa: ANN401
            repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
            owner: Any = await repo.create_user(
                email=f"o-{uuid.uuid4()}@test.local", name="O", password_hash="x", role="admin",
            )
            project = await StateServiceImpl(repo).create_project(
                CreateProjectRequest(name="keycloak", owner_id=owner.id),
            )
            # A project reads one tracker (ADR-173): the GitHub binding gets its own.
            github_project = await StateServiceImpl(repo).create_project(
                CreateProjectRequest(name="keycloak-github", owner_id=owner.id),
            )
            return {"owner": owner.id, "project": project.project.id,
                    "github_project": github_project.project.id}

        made = _run(url, people)
        command.downgrade(cfg, "067")

        async def before(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            owner, project, github_project = made["owner"], made["project"], made["github_project"]
            legacy = await _insert_binding(engine, project, owner, "redmine")
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO ticket_record (source_id, external_id) "
                        "VALUES (:s, '1'), (:s, '2')",
                    ),
                    {"s": legacy},
                )
            try:
                await _insert_binding(engine, github_project, owner, "github")
                refused = False
            except IntegrityError:
                refused = True
            return {**made, "legacy": legacy, "github_refused_before": refused}

        seeded = _run(url, before)
        assert seeded["github_refused_before"], "067's CHECK must refuse github — the control"

        command.upgrade(cfg, "head")

        async def after(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            servicer = StateServiceImpl(
                StateRepository(async_sessionmaker(engine, expire_on_commit=False)),
            )
            req = AddProjectTicketSourceRequest(
                project_id=seeded["github_project"], provider="github",
                base_url="https://api.github.com", project_identifier="keycloak/keycloak",
                owner_id=seeded["owner"],
            )
            req.import_since = Timestamp(seconds=int(_HORIZON.timestamp()))
            github = (await servicer.add_project_ticket_source(req)).source
            listed = await servicer.list_project_ticket_sources(
                ListProjectTicketSourcesRequest(project_id=seeded["project"]),
            )
            try:
                await _insert_binding(engine, seeded["project"], seeded["owner"], "youtrack")
                unknown_refused = False
            except IntegrityError:
                unknown_refused = True
            async with engine.connect() as conn:
                indexes = set((await conn.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'ticket_record'",
                ))).scalars())
            return {"github": github, "listed": {s.id: s for s in listed.sources},
                    "unknown_refused": unknown_refused, "indexes": indexes}

        got = _run(url, after)
        legacy = got["listed"][seeded["legacy"]]
        assert legacy.import_since.seconds == 0  # the whole history, as it imported
        assert (legacy.records_total, legacy.records_pending) == (2, 2)
        assert got["github"].import_since.seconds == int(_HORIZON.timestamp())
        assert got["unknown_refused"]
        assert {
            "ix_ticket_record_source_status_updated", "ix_ticket_record_source_distilled_at",
        } <= got["indexes"]

        with pytest.raises(RuntimeError, match="cannot downgrade below 068"):
            command.downgrade(cfg, "067")

        async def drop_github(engine: Any) -> None:  # noqa: ANN401
            async with engine.begin() as conn:
                await conn.execute(text(
                    "DELETE FROM project_ticket_source WHERE provider = 'github'",
                ))

        _run(url, drop_github)
        command.downgrade(cfg, "067")

        async def downgraded(engine: Any) -> dict[str, Any]:  # noqa: ANN401
            try:
                await _insert_binding(engine, seeded["github_project"], seeded["owner"], "github")
                refused = False
            except IntegrityError:
                refused = True
            async with engine.connect() as conn:
                has_column = (await conn.execute(text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = 'project_ticket_source' AND column_name = 'import_since'",
                ))).scalar_one()
            return {"github_refused": refused, "has_column": has_column}

        back = _run(url, downgraded)
        assert back == {"github_refused": True, "has_column": 0}
    finally:
        _reset_public_schema(url)
