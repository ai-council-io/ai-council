"""Integration tests for the repositories repository layer (M1.3, ADR-046).

Covers the DB-backed behaviour unit tests cannot: slug derivation + in-project
dedupe, legacy-column mirroring of the first repository, create_project repo
derivation (specs win over legacy fields; neither → 0 repos), watermarks and
FK cascade.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    session_factory = event_loop.run_until_complete(_setup())
    yield StateRepository(session_factory)

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _seed_owner(repo: StateRepository, loop: asyncio.AbstractEventLoop) -> str:
    user = loop.run_until_complete(
        repo.create_user(
            email=f"owner-{uuid4()}@test", name="Owner",
            password_hash="x", role="admin",
        ),
    )
    return user.id


def _make_project(
    repo: StateRepository,
    loop: asyncio.AbstractEventLoop,
    owner_id: str,
    **kwargs: Any,
) -> Any:
    return loop.run_until_complete(
        repo.create_project(name="Proj", owner_id=owner_id, **kwargs),
    )


class TestCreateProjectRepoDerivation:
    def test_legacy_forge_fields_derive_one_repo(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(
            repo, event_loop, owner,
            repository_url="https://gl.example.com/org/airflow.git",
            canonical_url="https://gl.example.com/org/airflow.git",
            provider="gitlab",
            provider_project_id="42",
            default_branch="develop",
        )
        repos = event_loop.run_until_complete(repo.list_repositories(project.id))
        assert len(repos) == 1
        assert repos[0].name == "airflow"
        assert repos[0].provider == "gitlab"
        assert repos[0].provider_repo_id == "42"
        assert repos[0].default_branch == "develop"
        assert repos[0].local_path is None

    def test_legacy_local_path_derives_local_repo(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(
            repo, event_loop, owner, repository_url="/projects/my_app",
        )
        repos = event_loop.run_until_complete(repo.list_repositories(project.id))
        assert len(repos) == 1
        assert repos[0].name == "my_app"
        assert repos[0].provider == "local"
        assert repos[0].local_path == "/projects/my_app"
        assert repos[0].canonical_url.startswith("local://")

    def test_no_fields_creates_zero_repo_project(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(repo, event_loop, owner)
        repos = event_loop.run_until_complete(repo.list_repositories(project.id))
        assert repos == []

    def test_explicit_specs_win_over_legacy_fields(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(
            repo, event_loop, owner,
            repository_url="/projects/ignored",
            repos=[
                {"provider": "gitlab",
                 "canonical_url": "https://gl.example.com/org/api.git"},
                {"provider": "local", "local_path": "/projects/web"},
            ],
        )
        repos = event_loop.run_until_complete(repo.list_repositories(project.id))
        # Compared as a SET, deliberately. What this test is about is that the
        # explicit `repos=[...]` specs are used and `repository_url` is ignored —
        # order is incidental to that, and asserting it made the test a coin
        # flip: measured 8 failures in 12 runs before this change.
        #
        # `list_repositories` orders by `created_at, id`, and both rows are
        # written in ONE transaction (a project is created whole or not at all),
        # so Postgres gives them an identical `now()` and the tiebreak falls to
        # `id` — a random UUID. The query is behaving as documented ("ordered by
        # creation time"); these two genuinely have the same creation time.
        #
        # If a stable, human-meaningful order is ever wanted here, that is a
        # product decision about the UI list, not something to smuggle in via a
        # test assertion.
        assert {r.name for r in repos} == {"api", "web"}


class TestAddRepository:
    def test_slug_dedupe_within_project(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(repo, event_loop, owner)
        first = event_loop.run_until_complete(repo.add_repository(
            project.id, provider="gitlab",
            canonical_url="https://a.example.com/org/repo.git",
        ))
        second = event_loop.run_until_complete(repo.add_repository(
            project.id, provider="gitlab",
            canonical_url="https://b.example.com/other/repo.git",
        ))
        assert first is not None and first.name == "repo"
        assert second is not None and second.name == "repo-2"

    def test_duplicate_canonical_url_across_projects_rejected(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        p1 = _make_project(repo, event_loop, owner)
        p2 = event_loop.run_until_complete(
            repo.create_project(name="Proj2", owner_id=owner),
        )
        url = "https://gl.example.com/org/shared.git"
        event_loop.run_until_complete(
            repo.add_repository(p1.id, provider="gitlab", canonical_url=url),
        )
        with pytest.raises(IntegrityError):
            event_loop.run_until_complete(
                repo.add_repository(p2.id, provider="gitlab", canonical_url=url),
            )

    def test_unknown_project_returns_none(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        result = event_loop.run_until_complete(
            repo.add_repository(str(uuid4()), provider="local", local_path="/p/x"),
        )
        assert result is None


class TestLegacyMirroring:
    def test_first_forge_repo_derives_wire_identity(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """M8.1: column mirroring is gone — the WIRE identity derives from
        the first repository at proto-conversion time instead."""
        from state_service.project_wire import _project_to_proto

        owner = _seed_owner(repo, event_loop)
        project = _make_project(repo, event_loop, owner)
        event_loop.run_until_complete(repo.add_repository(
            project.id, provider="gitlab",
            canonical_url="https://gl.example.com/org/api.git",
            provider_repo_id="7", default_branch="develop",
        ))
        refreshed = event_loop.run_until_complete(repo.get_project(project.id))
        assert refreshed is not None
        proto = _project_to_proto(refreshed)
        assert proto.provider == "gitlab"
        assert proto.canonical_url == "https://gl.example.com/org/api.git"
        assert proto.provider_project_id == "7"
        assert proto.default_branch == "develop"

    def test_removing_last_repo_resets_to_synthetic_local(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(repo, event_loop, owner)
        added = event_loop.run_until_complete(repo.add_repository(
            project.id, provider="gitlab",
            canonical_url="https://gl.example.com/org/api.git",
        ))
        assert added is not None
        removed = event_loop.run_until_complete(
            repo.remove_repository(added.id),
        )
        assert removed is True
        refreshed = event_loop.run_until_complete(repo.get_project(project.id))
        assert refreshed is not None
        from state_service.project_wire import _project_to_proto

        proto = _project_to_proto(refreshed)
        assert proto.provider == "local"
        assert proto.canonical_url == f"local://{project.id}"

    def test_local_first_repo_keeps_project_canonical_url(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(
            repo, event_loop, owner, repository_url="/projects/my_app",
        )
        refreshed = event_loop.run_until_complete(repo.get_project(project.id))
        assert refreshed is not None
        # M8.1.b: derived identity — a local first repo keeps the project's
        # synthetic local:// identity, and path derives from its local_path.
        from state_service.project_wire import _project_to_proto

        proto = _project_to_proto(refreshed)
        assert proto.canonical_url == f"local://{project.id}"
        assert proto.path == "/projects/my_app"


class TestWatermarksAndCascade:
    def test_per_repo_watermarks(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(repo, event_loop, owner)
        added = event_loop.run_until_complete(repo.add_repository(
            project.id, provider="gitlab",
            canonical_url="https://gl.example.com/org/api.git",
        ))
        assert added is not None
        assert event_loop.run_until_complete(
            repo.set_repository_last_polled_sha(added.id, "abc123"),
        ) is True
        assert event_loop.run_until_complete(
            repo.set_repository_last_batch_sha(added.id, "def456"),
        ) is True
        rows = event_loop.run_until_complete(repo.list_repositories(project.id))
        assert rows[0].last_polled_sha == "abc123"
        assert rows[0].last_batch_sha == "def456"
        assert event_loop.run_until_complete(
            repo.set_repository_last_polled_sha(str(uuid4()), "abc"),
        ) is False

    def test_project_delete_cascades(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner = _seed_owner(repo, event_loop)
        project = _make_project(
            repo, event_loop, owner, repository_url="/projects/my_app",
        )
        event_loop.run_until_complete(repo.delete_project(project.id))
        rows = event_loop.run_until_complete(repo.list_repositories(project.id))
        assert rows == []
