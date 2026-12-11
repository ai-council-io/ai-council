"""Migration 076 on a real PostgreSQL: an analysis job keeps the commits it started from (ADR-203).

Pinned here:

* at head ``analysis_jobs.commits`` exists, JSONB and nullable, and the repository writes and reads
  it — a write that carries none leaves what an earlier one wrote (the final COMPLETED update of a
  run carries none);
* the downgrade drops the column and nothing else: ``repo_heads`` beside it stays (the control —
  a migration that dropped the wrong column would pass a test that only looked for the new one).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "services" / "state-service" / "src" / "state_service" / "migrations"
)
COMMITS = {"keycloak": {"sha": "4f0c2a9e" * 5, "subject": "Fix the lookup",
                        "committed_at": "2026-10-11T09:30:00+02:00"}}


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


def _columns(url: str) -> dict[str, tuple[str, str]]:
    async def body(engine: Any) -> dict[str, tuple[str, str]]:  # noqa: ANN401
        async with engine.connect() as conn:
            rows = await conn.execute(text(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'analysis_jobs' AND column_name = ANY(:names)",
            ), {"names": ["commits", "repo_heads"]})
            return {row[0]: (row[1], row[2]) for row in rows}

    return _run(url, body)


def _round_trip(url: str) -> tuple[Any, Any]:
    from state_service.models import AnalysisStatus
    from state_service.repository import StateRepository

    async def body(engine: Any) -> tuple[Any, Any]:  # noqa: ANN401
        repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
        # `projects.owner_id` is NOT NULL (ADR-041): a project has an owner.
        owner = await repo.create_user(
            email="owner-commits@test.local", name="Owner", password_hash="x",
        )
        project = await repo.create_project(
            owner_id=owner.id, name="commits-probe", repository_url="/projects/x",
        )
        job = await repo.create_job(project_id=project.id)
        written = await repo.update_job_status(
            job.id, AnalysisStatus.ANALYZING, current_layer="parsing", commits=COMMITS,
        )
        later = await repo.update_job_status(job.id, AnalysisStatus.COMPLETED, progress_percent=100)
        return written.commits if written else None, later.commits if later else None

    return _run(url, body)


def test_076_keeps_a_job_s_start_commits(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    async def reset(engine: Any) -> None:  # noqa: ANN401
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))

    _run(url, reset)
    try:
        command.upgrade(cfg, "075")
        assert set(_columns(url)) == {"repo_heads"}

        command.upgrade(cfg, "head")
        assert _columns(url) == {"repo_heads": ("jsonb", "YES"), "commits": ("jsonb", "YES")}
        written, after_the_final_update = _round_trip(url)
        assert written == COMMITS
        assert after_the_final_update == COMMITS, "an update carrying no commits must leave them"

        command.downgrade(cfg, "075")
        assert set(_columns(url)) == {"repo_heads"}
    finally:
        _run(url, reset)
