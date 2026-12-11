"""The MR sweep's record against a real PostgreSQL, on the schema migration 066 builds (ADR-147).

The unit tests pin what the servicer asks the repository for; only a database shows what it
does with it. The tables here are built by ALEMBIC, not by ``Base.metadata``, so a model that
drifted from its migration fails here rather than on the stand. Pinned:

* a look REPLACES the merge-request rows of a repository it read — one that closed since is
  gone — and KEEPS those of a repository it could not read, with that earlier look's time;
* ``open_merge_requests`` is NULL for a repository that was not read (no count, not zero);
* each merge request comes back beside its watermark: reviewed before, or never;
* a repository removed from the project mid-tick is skipped, not refused;
* the sweep's retry of the same look lands the same state, not a second copy;
* a deleted project records nothing and says so.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.repository import StateRepository
from state_service.review_storage import SweptMergeRequest, SweptRepository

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
    # A fresh engine per asyncio.run: alembic runs its own loop in between, and an asyncpg
    # connection must never outlive the loop that opened it.
    async def run() -> None:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DROP SCHEMA public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
        finally:
            await engine.dispose()

    asyncio.run(run())


def _view(snapshot: Any) -> dict[str, Any]:  # noqa: ANN401 — MrSweepSnapshot | None
    """What a reader of the snapshot would see, as plain values."""
    if snapshot is None:
        return {"swept": False}
    return {
        "swept": True,
        "swept_at": snapshot.sweep.swept_at,
        "interval": snapshot.sweep.interval_seconds,
        "failure": snapshot.sweep.failure,
        "repos": {
            r.repo_id: (r.state, r.cause, r.open_merge_requests, r.capped, r.observed_at)
            for r in snapshot.repositories
        },
        "mrs": {
            (mr.repo_id, mr.provider_mr_id): {
                "outcome": mr.outcome,
                "cause": mr.cause,
                "head": mr.head_sha,
                "number": mr.number,
                "observed_at": mr.observed_at,
                "reviewed": mark.reviewed_head_sha if mark else None,
                "run": mark.review_run_id if mark else None,
            }
            for mr, mark in snapshot.merge_requests
        },
    }


async def _scenario(url: str) -> dict[str, Any]:
    engine = create_async_engine(url, echo=False)
    try:
        repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
        owner = await repo.create_user(
            email=f"owner-{uuid.uuid4()}@test.local", name="Owner",
            password_hash="x", role="admin",
        )
        project = await repo.create_project(
            owner_id=owner.id, name="watched", languages=[],
            repos=[
                {"provider": "gitlab", "canonical_url": "https://forge.test/g/api",
                 "provider_repo_id": "1", "name": "api"},
                {"provider": "gitlab", "canonical_url": "https://forge.test/g/web",
                 "provider_repo_id": "2", "name": "web"},
            ],
        )
        ids = {r.name: r.id for r in project.repositories}
        api, web = ids["api"], ids["web"]
        out: dict[str, Any] = {"api": api, "web": web}

        out["never"] = _view(await repo.get_mr_sweep(project.id))

        # Look 1: both repositories read.
        await repo.record_mr_sweep(
            project_id=project.id, interval_seconds=300, failure="",
            repositories=[
                SweptRepository(repo_id=api, state="read", open_merge_requests=2),
                SweptRepository(repo_id=web, state="read", open_merge_requests=1),
            ],
            merge_requests=[
                SweptMergeRequest(repo_id=api, provider_mr_id="m1", number=11,
                                  outcome="review_dispatched", head_sha="h1"),
                SweptMergeRequest(repo_id=api, provider_mr_id="m2", number=12,
                                  outcome="refused", cause="review is not wired"),
                SweptMergeRequest(repo_id=web, provider_mr_id="m3", number=13,
                                  outcome="awaiting_analysis", cause="ordered"),
            ],
        )
        await repo.stamp_mr_review_dispatched(
            project_id=project.id, repo_id=api, provider_mr_id="m1",
            reviewed_head_sha="h1", review_run_id="run-1",
        )
        out["first"] = _view(await repo.get_mr_sweep(project.id))

        # Look 2: m2 closed; web could not be read; a repository the project no longer
        # holds is in the look (removed mid-tick) and must be skipped, not refused.
        ghost = str(uuid.uuid4())
        second = {
            "project_id": project.id, "interval_seconds": 300, "failure": "",
            "repositories": [
                SweptRepository(repo_id=api, state="read", open_merge_requests=1),
                SweptRepository(repo_id=web, state="unreadable",
                                cause="the forge answered 401", open_merge_requests=7),
                SweptRepository(repo_id=ghost, state="read", open_merge_requests=1),
            ],
            "merge_requests": [
                SweptMergeRequest(repo_id=api, provider_mr_id="m1", number=11,
                                  outcome="already_reviewed", head_sha="h1"),
                SweptMergeRequest(repo_id=ghost, provider_mr_id="m9", number=19,
                                  outcome="review_dispatched", head_sha="h9"),
            ],
        }
        out["recorded"] = await repo.record_mr_sweep(**second)
        out["second"] = _view(await repo.get_mr_sweep(project.id))

        # The sweep's retry after a lost acknowledgement: the same look again.
        await repo.record_mr_sweep(**second)
        out["retried"] = _view(await repo.get_mr_sweep(project.id))

        await repo.delete_project(project.id)
        out["gone_recorded"] = await repo.record_mr_sweep(**second)
        out["gone"] = _view(await repo.get_mr_sweep(project.id))
        return out
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_a_look_replaces_what_it_read_and_keeps_what_it_could_not(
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
        # The schema the migrations build (066 made these tables), at head: today's repository
        # reads every column of `projects`, including those later migrations added.
        command.upgrade(cfg, "head")
        out = asyncio.run(_scenario(url))
    finally:
        _reset_public_schema(url)

    api, web = out["api"], out["web"]

    # Never looked is its own answer, not a zeroed look.
    assert out["never"] == {"swept": False}

    first = out["first"]
    assert (first["interval"], first["failure"]) == (300, "")
    assert first["repos"][api][:3] == ("read", "", 2)
    assert set(first["mrs"]) == {(api, "m1"), (api, "m2"), (web, "m3")}
    # The watermark rides beside the merge request it belongs to, and only that one.
    assert (first["mrs"][(api, "m1")]["reviewed"], first["mrs"][(api, "m1")]["run"]) == ("h1", "run-1")
    assert first["mrs"][(api, "m2")]["reviewed"] is None
    assert first["mrs"][(api, "m2")]["cause"] == "review is not wired"

    second = out["second"]
    assert out["recorded"] is True
    # A READ repository's rows are replaced: m2 closed and is gone.
    assert set(second["mrs"]) == {(api, "m1"), (web, "m3")}
    assert second["mrs"][(api, "m1")]["outcome"] == "already_reviewed"
    # An UNREADABLE repository keeps the rows of the last look that could read it, with
    # that look's time — and has no count of its own.
    state, cause, count, _capped, observed = second["repos"][web]
    assert (state, cause, count) == ("unreadable", "the forge answered 401", None)
    assert second["mrs"][(web, "m3")]["observed_at"] == first["mrs"][(web, "m3")]["observed_at"]
    assert second["mrs"][(web, "m3")]["observed_at"] < observed
    assert second["swept_at"] > first["swept_at"]
    # The repository removed mid-tick left nothing behind and refused nothing.
    assert set(second["repos"]) == {api, web}

    # The retry lands the same rows, not a copy.
    retried = out["retried"]
    assert set(retried["mrs"]) == set(second["mrs"])
    assert set(retried["repos"]) == set(second["repos"])

    # A deleted project takes its record with it, and a late look says it recorded nothing.
    assert out["gone_recorded"] is False
    assert out["gone"] == {"swept": False}
