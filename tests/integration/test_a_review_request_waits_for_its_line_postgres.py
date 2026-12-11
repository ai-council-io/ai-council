"""A person's review request against a real PostgreSQL, on the schema migration 072 builds (ADR-184).

A press of Review that cannot start a run yet — the line is not analysed — is a request the MR
sweep serves after the page is gone. The tables here are built by ALEMBIC, not by
``Base.metadata``, so a model that drifted from its migration fails here rather than on the stand.
What only a database can say:

* one line has one OPEN request: a second press refreshes it instead of adding a row, and a
  press after it closed opens a new one;
* an attempt keeps it open and counts — once per key, so a settle retried after a lost
  acknowledgement is not a second ask; a closing carries its reason and the run it started;
* the sweep's listing is oldest first, bounded, and says how many are open in all;
* the line's read answers the open request, else the last closed within a day, else nothing;
* deleting the project takes its requests with it.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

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


def _reset_public_schema(url: str) -> None:
    async def run() -> None:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DROP SCHEMA public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
        finally:
            await engine.dispose()

    asyncio.run(run())


async def _scenario(url: str) -> dict[str, Any]:  # noqa: PLR0915 — one story, told in order
    engine = create_async_engine(url, echo=False)
    try:
        repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
        owner = await repo.create_user(
            email=f"owner-{uuid.uuid4()}@test.local", name="Owner",
            password_hash="x", role="admin",
        )
        project = await repo.create_project(
            owner_id=owner.id, name="reviewed", languages=[],
            repos=[
                {"provider": "github", "canonical_url": "https://forge.test/o/api",
                 "provider_repo_id": "o/api", "name": "api"},
                {"provider": "github", "canonical_url": "https://forge.test/o/web",
                 "provider_repo_id": "o/web", "name": "web"},
            ],
        )
        ids = {r.name: r.id for r in project.repositories}
        api, web = ids["api"], ids["web"]
        out: dict[str, Any] = {}

        first = await repo.record_review_request(
            project_id=project.id, repo_id=api, branch="pull/7", requested_by=owner.id,
            last_answer="LINE_UNKNOWN", last_reason="Council has not read merge request !7 yet",
        )
        again = await repo.record_review_request(
            project_id=project.id, repo_id=api, branch="pull/7", requested_by=owner.id,
            last_answer="LINE_NOT_ANALYSED", last_reason="its analysis has been ordered",
        )
        out["one_open_row"] = first.id == again.id
        out["refreshed"] = (again.last_answer, again.last_reason, again.closed_at)
        out["requested_at_moved"] = again.requested_at >= first.requested_at

        other = await repo.record_review_request(
            project_id=project.id, repo_id=web, branch="feat/x", requested_by=owner.id,
            last_answer="LINE_UNKNOWN", last_reason="no such branch yet",
        )
        listing = await repo.list_open_review_requests(project_id="", limit=10)
        out["open"] = [(r.repo_id, r.branch) for r in listing.requests]
        out["open_total"] = listing.open_total
        bounded = await repo.list_open_review_requests(project_id="", limit=1)
        out["bounded"] = ([(r.repo_id, r.branch) for r in bounded.requests], bounded.open_total)
        mine = await repo.list_open_review_requests(project_id=str(uuid.uuid4()), limit=10)
        out["another_project"] = (list(mine.requests), mine.open_total)

        attempt = await repo.settle_review_request(
            project_id=project.id, repo_id=api, branch="pull/7", close_as=None,
            last_answer="LINE_NOT_ANALYSED", last_reason="still waiting for the pass",
        )
        out["attempt"] = (
            attempt.settled, attempt.request.attempts if attempt.request else None,
            attempt.request.closed_at if attempt.request else "?",
            attempt.request.last_tried_at is not None if attempt.request else None,
        )
        # The sweep's settle is retried by Temporal: one retried after its acknowledgement was
        # lost carries the same key and must not count the ask twice; the next tick's ask does.
        keyed = 1_790_000_000
        counted = []
        for tried_at in (keyed, keyed, keyed + 300):
            settled = await repo.settle_review_request(
                project_id=project.id, repo_id=api, branch="pull/7", close_as=None,
                last_answer="LINE_NOT_ANALYSED", last_reason="the sweep asked",
                tried_at=tried_at,
            )
            counted.append(settled.request.attempts if settled.request else None)
        out["keyed_attempts"] = counted
        done = await repo.settle_review_request(
            project_id=project.id, repo_id=api, branch="pull/7", close_as="dispatched",
            run_id="run-1",
        )
        out["dispatched"] = (
            done.settled, done.request.closed_because if done.request else None,
            done.request.run_id if done.request else None,
            done.request.closed_at is not None if done.request else None,
        )
        nothing = await repo.settle_review_request(
            project_id=project.id, repo_id=api, branch="pull/7", close_as="refused",
            last_reason="whatever",
        )
        out["nothing_open"] = (nothing.settled, nothing.request)

        seen = await repo.get_review_request(project_id=project.id, repo_id=api, branch="pull/7")
        out["closed_within_a_day"] = (seen.closed_because, seen.run_id) if seen else None

        reopened = await repo.record_review_request(
            project_id=project.id, repo_id=api, branch="pull/7", requested_by=owner.id,
            last_answer="LINE_UNKNOWN", last_reason="asked again",
        )
        out["new_row_after_closing"] = reopened.id not in (first.id,)
        seen = await repo.get_review_request(project_id=project.id, repo_id=api, branch="pull/7")
        out["open_wins"] = (seen.id == reopened.id, seen.closed_at) if seen else None

        await repo.settle_review_request(
            project_id=project.id, repo_id=web, branch="feat/x", close_as="expired",
            last_reason="the line never appeared",
        )
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE review_request SET closed_at = :at WHERE id = :id"),
                {"at": datetime.now(UTC) - timedelta(days=2), "id": other.id},
            )
        out["old_closed_is_gone"] = await repo.get_review_request(
            project_id=project.id, repo_id=web, branch="feat/x",
        )

        await repo.delete_project(project.id)
        async with engine.begin() as conn:
            left = (await conn.execute(text("SELECT count(*) FROM review_request"))).scalar_one()
        out["after_delete"] = left
        return out
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_one_line_has_one_open_request_and_the_sweep_reads_them_oldest_first(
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
        command.upgrade(cfg, "head")
        out = asyncio.run(_scenario(url))
    finally:
        _reset_public_schema(url)

    assert out["one_open_row"], "a second press on an open line must refresh it, not add a row"
    assert out["refreshed"] == ("LINE_NOT_ANALYSED", "its analysis has been ordered", None)
    assert out["requested_at_moved"]
    api_line, web_line = out["open"]
    assert api_line[1] == "pull/7" and web_line[1] == "feat/x", "oldest first"
    assert out["open_total"] == 2
    assert len(out["bounded"][0]) == 1 and out["bounded"][1] == 2, (
        "a bounded listing must still say how many are open in all"
    )
    assert out["another_project"] == ([], 0)
    assert out["attempt"] == (True, 1, None, True)
    assert out["keyed_attempts"] == [2, 2, 3], (
        "a retried settle with the same key counts the attempt once; the next tick counts again"
    )
    assert out["dispatched"] == (True, "dispatched", "run-1", True)
    assert out["nothing_open"] == (False, None), "a line with no open request settles nothing"
    assert out["closed_within_a_day"] == ("dispatched", "run-1")
    assert out["new_row_after_closing"], "a press after the close is a new request"
    assert out["open_wins"] == (True, None)
    assert out["old_closed_is_gone"] is None, "a request closed two days ago is not shown"
    assert out["after_delete"] == 0, "deleting the project takes its requests"
