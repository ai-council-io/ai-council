"""Integration tests for state-service with real PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import AnalysisStatus, Base
from state_service.repository import StateRepository
from state_service.vm_token_storage import VmTokenIssue

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def state_repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    """Create StateRepository backed by a real PostgreSQL container."""
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname

    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    session_factory = event_loop.run_until_complete(_setup())
    repo = StateRepository(session_factory)
    yield repo

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


@pytest.fixture()
def default_owner(
    state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> str:
    """Seed a user to satisfy ``projects.owner_id`` NOT NULL (ADR-041).

    The legacy tests in this module predate mandatory ownership; they all
    create projects through this owner.
    """
    import uuid as _uuid_mod

    user = event_loop.run_until_complete(
        state_repo.create_user(
            email=f"owner-{_uuid_mod.uuid4()}@test.local",
            name="Owner",
            password_hash="x",
            role="admin",
        ),
    )
    return user.id


@pytest.mark.integration
class TestStateServicePostgres:
    def test_create_project(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="test-project", languages=["python"]),
        )
        assert project.id is not None
        assert project.name == "test-project"
        assert project.languages == ["python"]

    def test_get_project(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="fetch-me", languages=["typescript"]),
        )
        fetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert fetched is not None
        assert fetched.name == "fetch-me"
        assert fetched.languages == ["typescript"]

    def test_update_project(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="old-name", languages=["python"]),
        )
        updated = event_loop.run_until_complete(
            state_repo.update_project(created.id, name="new-name"),
        )
        assert updated is not None
        assert updated.name == "new-name"

    def test_list_projects_with_pagination(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        for i in range(5):
            event_loop.run_until_complete(
                state_repo.create_project(owner_id=default_owner, name=f"proj-{i}", languages=["python"]),
            )
        page1 = event_loop.run_until_complete(state_repo.list_projects(limit=3))
        page2 = event_loop.run_until_complete(state_repo.list_projects(offset=3, limit=3))
        assert len(page1) == 3
        assert len(page2) == 2

    def test_list_projects_company_filter(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        """ADR-041 phase 3.3.a: ``company_id`` restricts the result to one tenant;
        ``None`` returns every tenant (platform admin)."""
        co_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        co_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        for i in range(2):
            event_loop.run_until_complete(
                state_repo.create_project(owner_id=default_owner, name=f"a-{i}", company_id=co_a),
            )
        event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="b-0", company_id=co_b),
        )
        only_a = event_loop.run_until_complete(state_repo.list_projects(company_id=co_a))
        only_b = event_loop.run_until_complete(state_repo.list_projects(company_id=co_b))
        every = event_loop.run_until_complete(state_repo.list_projects())
        assert {p.name for p in only_a} == {"a-0", "a-1"}
        assert {p.name for p in only_b} == {"b-0"}
        assert {p.company_id for p in only_a} == {co_a}
        assert len(every) >= 3  # no filter → all tenants visible

    def test_delete_project(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="to-delete", languages=["php"]),
        )
        deleted = event_loop.run_until_complete(state_repo.delete_project(created.id))
        assert deleted is True
        fetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert fetched is None

    def test_delete_project_cascades_analysis_jobs(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        """Regression for the 2026-04-29 admin Danger Zone bug: a project
        with analysis_jobs must be deletable in one ``DELETE FROM projects``.

        The original FK on ``analysis_jobs.project_id`` had no
        ``ON DELETE CASCADE``, so the raw ``delete(Project)`` issued by
        ``state_repo.delete_project`` raised ``ForeignKeyViolationError``
        and the api-gateway surfaced it as HTTP 500. Migration 016 backfills
        the cascade — this test pins it.
        """
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="to-delete-cascade", languages=["python"]),
        )
        # Create two analysis_jobs against the project so the FK actually
        # has rows to cascade through.
        for _ in range(2):
            event_loop.run_until_complete(
                state_repo.create_job(project_id=created.id),
            )

        deleted = event_loop.run_until_complete(
            state_repo.delete_project(created.id),
        )
        assert deleted is True
        assert event_loop.run_until_complete(state_repo.get_project(created.id)) is None
        # No surviving analysis_jobs — cascade cleared them.
        jobs = event_loop.run_until_complete(
            state_repo.list_jobs(project_id=created.id),
        )
        assert jobs == []

    def test_legacy_create_synthesises_local_canonical_url(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        # M8.1.b — the identity columns are gone; a create without any repo
        # spec lands a CODE-LESS project whose derived wire identity is the
        # synthetic local URL.
        from state_service.project_wire import _project_to_proto

        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="legacy-1", languages=["python"]),
        )
        fetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert fetched is not None
        assert fetched.repositories == []
        proto = _project_to_proto(fetched)
        assert proto.canonical_url == f"local://{created.id}"
        assert proto.provider == "local"

    def test_forge_create_persists_forge_fields(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner,
                name="forge-1",
                languages=["typescript"],
                canonical_url="https://gitlab.com/acme/alpha",
                provider="gitlab",
                provider_project_id="42",
                default_branch="develop",
            ),
        )
        fetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert fetched is not None
        # M8.1.b: the forge identity materialises as the first repository.
        assert len(fetched.repositories) == 1
        repo_row = fetched.repositories[0]
        assert repo_row.canonical_url == "https://gitlab.com/acme/alpha"
        assert repo_row.provider == "gitlab"
        assert repo_row.provider_repo_id == "42"
        assert repo_row.default_branch == "develop"

    def test_duplicate_canonical_url_rejected(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        url = "https://github.com/acme/beta"
        event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner,
                name="first",
                languages=[],
                canonical_url=url,
                provider="github",
                provider_project_id="acme/beta",
            ),
        )
        with pytest.raises(Exception) as exc_info:  # noqa: PT011 — driver raises IntegrityError subclass
            event_loop.run_until_complete(
                state_repo.create_project(owner_id=default_owner,
                    name="second",
                    languages=[],
                    canonical_url=url,
                    provider="github",
                    provider_project_id="acme/beta",
                ),
            )
        assert "uq_repositories_canonical_url" in str(
            exc_info.value,
        ) or "unique" in str(exc_info.value).lower()
        # ...and the rejected create leaves NOTHING behind. Project row and
        # repository rows land in ONE transaction, so a duplicate URL rolls
        # the project back too. Before this was atomic the project committed
        # first and a failed create left an orphan with zero repositories —
        # invisible as a failure, but analysable only into an instant
        # "no_repositories" completion.
        survivors = event_loop.run_until_complete(state_repo.list_projects())
        assert [p.name for p in survivors if p.name == "second"] == []

    def test_partial_repo_failure_rolls_back_the_whole_project(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        # Multi-repo create: the SECOND spec collides. All-or-nothing means
        # neither the project nor its first (valid) repository survives.
        taken = "https://gitlab.com/acme/taken"
        event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner,
                name="holder", languages=[],
                canonical_url=taken, provider="gitlab", provider_project_id="1",
            ),
        )
        with pytest.raises(Exception) as exc_info:  # noqa: PT011 — driver raises IntegrityError subclass
            event_loop.run_until_complete(
                state_repo.create_project(owner_id=default_owner,
                    name="multi", languages=[],
                    repos=[
                        {
                            "provider": "gitlab",
                            "canonical_url": "https://gitlab.com/acme/fresh",
                            "provider_repo_id": "2",
                        },
                        {
                            "provider": "gitlab",
                            "canonical_url": taken,
                            "provider_repo_id": "1",
                        },
                    ],
                ),
            )
        assert "uq_repositories_canonical_url" in str(exc_info.value)
        survivors = event_loop.run_until_complete(state_repo.list_projects())
        assert [p.name for p in survivors if p.name == "multi"] == []
        # The first spec's repository must not survive as a stray row either.
        orphan = event_loop.run_until_complete(
            state_repo.get_repository_by_canonical_url(
                "https://gitlab.com/acme/fresh",
            ),
        )
        assert orphan is None

    def test_invalid_provider_rejected_by_check_constraint(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        with pytest.raises(Exception) as exc_info:  # noqa: PT011 — driver raises IntegrityError subclass
            event_loop.run_until_complete(
                state_repo.create_project(owner_id=default_owner,
                    name="bad-provider",
                    languages=[],
                    canonical_url="bogus://nope",
                    provider="no-such-forge",
                ),
            )
        assert "ck_repositories_provider" in str(exc_info.value) or "check" in str(
            exc_info.value,
        ).lower()

    def test_set_last_polled_sha_roundtrip(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        # T1.8.a — fresh rows have NULL watermark; the RPC advances it and
        # subsequent reads see the new value.
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner,
                name="polled-1",
                languages=[],
                canonical_url="https://gitlab.com/acme/polled-1",
                provider="gitlab",
                provider_project_id="101",
            ),
        )
        updated = event_loop.run_until_complete(
            state_repo.set_project_last_polled_sha(created.id, "sha-deadbeef"),
        )
        assert updated is True

        # M8.1.b: the project-scoped RPC advances the FIRST repository's
        # watermark (the project columns are gone).
        refetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert refetched is not None
        assert refetched.repositories[0].last_polled_sha == "sha-deadbeef"

    def test_set_last_polled_sha_missing_project_returns_false(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Benign race with project deletion — repo signals "no row matched"
        # via ``False`` so the caller can no-op instead of crashing on NOT_FOUND.
        ok = event_loop.run_until_complete(
            state_repo.set_project_last_polled_sha(
                "00000000-0000-0000-0000-000000000000", "abc",
            ),
        )
        assert ok is False

    def test_set_last_batch_sha_roundtrip_and_stamps_timestamp(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        # T11.3.b — fresh rows have NULL batch watermark + NULL timestamp; the
        # RPC advances both together (SHA + last_batch_at=now()).
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner,
                name="batch-1",
                languages=[],
                canonical_url="https://gitlab.com/acme/batch-1",
                provider="gitlab",
                provider_project_id="201",
            ),
        )
        assert created.last_batch_sha is None
        assert created.last_batch_at is None

        updated = event_loop.run_until_complete(
            state_repo.set_project_last_batch_sha(created.id, "batch-cafef00d"),
        )
        assert updated is True

        refetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert refetched is not None
        assert refetched.last_batch_sha == "batch-cafef00d"
        # last_batch_at stamped server-side — feeds T11.4 "Metrics as of X".
        assert refetched.last_batch_at is not None

    def test_set_last_batch_sha_missing_project_returns_false(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Benign race with project deletion (best-effort stamp) → False, no raise.
        ok = event_loop.run_until_complete(
            state_repo.set_project_last_batch_sha(
                "00000000-0000-0000-0000-000000000000", "abc",
            ),
        )
        assert ok is False

    def test_forge_create_persists_owner_id(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # First create a user to satisfy the owner_id FK.
        user = event_loop.run_until_complete(
            state_repo.create_user(
                email="owner@example.com",
                name="Owner",
                password_hash="x",
                role="user",
            ),
        )
        created = event_loop.run_until_complete(
            state_repo.create_project(
                name="owned",
                languages=[],
                canonical_url="https://github.com/acme/owned",
                provider="github",
                provider_project_id="acme/owned",
                owner_id=user.id,
            ),
        )
        fetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert fetched is not None
        assert fetched.owner_id == user.id

    def test_update_project_forge_identity_migrates_local_row(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        # T2.4 — ``council-cli import-local-project`` migrates a legacy
        # ``local://`` row onto a forge identity. Exercise the same repo
        # method end-to-end against postgres.
        legacy = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="legacy-to-forge", languages=["python"]),
        )

        # M8.1.b: the migration lands as the project's first repository.
        event_loop.run_until_complete(
            state_repo.upsert_first_repo_forge_identity(
                legacy.id,
                provider="gitlab",
                canonical_url="https://gitlab.com/acme/migrated",
                provider_repo_id="99",
                default_branch="develop",
            ),
        )
        refreshed = event_loop.run_until_complete(state_repo.get_project(legacy.id))
        assert refreshed is not None
        assert len(refreshed.repositories) == 1
        migrated = refreshed.repositories[0]
        assert migrated.provider == "gitlab"
        assert migrated.canonical_url == "https://gitlab.com/acme/migrated"
        assert migrated.provider_repo_id == "99"
        assert migrated.default_branch == "develop"

    def test_update_project_forge_identity_missing_project_returns_none(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # M8.1.b: the only remaining project-level update is the owner
        # transfer — a missing project returns None.
        out = event_loop.run_until_complete(
            state_repo.update_project_forge_identity(
                "00000000-0000-0000-0000-000000000000",
                {"owner_id": "00000000-0000-4000-8000-00000000dead"},
            ),
        )
        assert out is None

    def test_set_local_clone_path_roundtrip(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        # T2.5.a — fresh forge rows have NULL local_clone_path; orchestrator
        # clone activity persists the path post-clone and subsequent reads
        # see the new value.
        created = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner,
                name="clone-1",
                languages=[],
                canonical_url="https://gitlab.com/acme/clone-1",
                provider="gitlab",
                provider_project_id="201",
            ),
        )
        assert created.local_clone_path is None

        updated = event_loop.run_until_complete(
            state_repo.set_project_local_clone_path(
                created.id, f"/clones/{created.id}",
            ),
        )
        assert updated is True

        refetched = event_loop.run_until_complete(state_repo.get_project(created.id))
        assert refetched is not None
        assert refetched.local_clone_path == f"/clones/{created.id}"

    def test_set_local_clone_path_missing_project_returns_false(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Race with project deletion — repo signals "no row matched" via
        # False so the orchestrator activity treats it as benign.
        ok = event_loop.run_until_complete(
            state_repo.set_project_local_clone_path(
                "00000000-0000-0000-0000-000000000000", "/clones/gone",
            ),
        )
        assert ok is False

    def test_create_and_update_job(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="job-project", languages=["python"]),
        )
        job = event_loop.run_until_complete(
            state_repo.create_job(project_id=project.id, commit_sha="abc123"),
        )
        assert job.status == AnalysisStatus.PENDING
        assert job.project_id == project.id

        updated = event_loop.run_until_complete(
            state_repo.update_job_status(
                job.id,
                status=AnalysisStatus.ANALYZING,
                current_layer="L3",
                progress_percent=50,
            ),
        )
        assert updated is not None
        assert updated.status == AnalysisStatus.ANALYZING
        assert updated.current_layer == "L3"
        assert updated.progress_percent == 50

    def test_a_stopped_job_keeps_the_stage_it_stopped_at(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        """A failed or cancelled run keeps the last stage it reported — the only record of WHERE
        it stopped, which the analysis page names. A finished run has no current stage and is
        cleared as before, unless the final update names one (``no_repositories``). Until
        2026-09-30 every terminal status cleared it: all 361 FAILED rows on the local stand read
        '', so the page's "failed at this stage" could never be drawn."""
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="stopped-job-project", languages=["python"]),
        )
        cases = [
            (AnalysisStatus.FAILED, None, "L3"),
            (AnalysisStatus.CANCELLED, None, "L3"),
            (AnalysisStatus.COMPLETED, None, ""),
            (AnalysisStatus.COMPLETED, "no_repositories", "no_repositories"),
        ]
        for status, final_layer, left in cases:
            job = event_loop.run_until_complete(state_repo.create_job(project_id=project.id))
            event_loop.run_until_complete(state_repo.update_job_status(
                job.id, status=AnalysisStatus.ANALYZING, current_layer="L3", progress_percent=40,
            ))
            ended = event_loop.run_until_complete(state_repo.update_job_status(
                job.id, status=status, current_layer=final_layer,
            ))
            assert ended is not None
            assert ended.current_layer == left, (status, final_layer)

    def test_job_notices_are_replaced_when_given_and_kept_when_not(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        """A running update never carries notices, so it must not wipe the ones already there;
        a final update that has none must be able to clear them. Absence and an empty list are
        two requests, and only a real column can show whether the store keeps them apart."""
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="notices-project", languages=["python"]),
        )
        job = event_loop.run_until_complete(state_repo.create_job(project_id=project.id))
        assert job.notices is None, "a job nobody told anything carries no notices"

        said = ["Knowledge bindings refreshed for 3 of 10 entries this run"]
        written = event_loop.run_until_complete(
            state_repo.update_job_status(job.id, status=AnalysisStatus.COMPLETED, notices=said),
        )
        assert written is not None and written.notices == said

        kept = event_loop.run_until_complete(
            state_repo.update_job_status(job.id, status=AnalysisStatus.COMPLETED, progress_percent=100),
        )
        assert kept is not None and kept.notices == said, "an update that says nothing keeps them"

        cleared = event_loop.run_until_complete(
            state_repo.update_job_status(job.id, status=AnalysisStatus.COMPLETED, notices=[]),
        )
        assert cleared is not None and cleared.notices == [], "an empty list clears them"

    def test_list_non_terminal_jobs_is_the_sweep_it_feeds(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        """What the reconciliation sweep sees, against a real database.

        The three exclusions are the ones whose failure is a wrong write, not a
        wrong count: a terminal row would have its recorded outcome overwritten,
        a fresh row would be judged before its workflow exists, and the ordering
        is what keeps a backlog's tail from starving across sweeps.
        """
        project = event_loop.run_until_complete(
            state_repo.create_project(
                owner_id=default_owner, name="reconcile-project", languages=["python"],
            ),
        )

        def _job(status: AnalysisStatus, started: datetime) -> str:
            # ``create_job`` passes kwargs straight to the model, so the row can
            # be aged honestly instead of through a test-only setter.
            created = event_loop.run_until_complete(
                state_repo.create_job(
                    project_id=project.id, status=status, started_at=started,
                ),
            )
            return created.id

        now = datetime.now(UTC)
        old_running = _job(AnalysisStatus.ANALYZING, now - timedelta(hours=3))
        older_running = _job(AnalysisStatus.STORING, now - timedelta(hours=9))
        _fresh_running = _job(AnalysisStatus.ANALYZING, now - timedelta(seconds=5))
        _done = _job(AnalysisStatus.COMPLETED, now - timedelta(hours=5))
        _failed = _job(AnalysisStatus.FAILED, now - timedelta(hours=5))
        _cancelled = _job(AnalysisStatus.CANCELLED, now - timedelta(hours=5))

        found = event_loop.run_until_complete(
            state_repo.list_non_terminal_jobs(
                company_id=None, cutoff=now - timedelta(minutes=15),
            ),
        )
        assert [j.id for j in found] == [older_running, old_running], (
            "only open rows past the cutoff, oldest first"
        )

        capped = event_loop.run_until_complete(
            state_repo.list_non_terminal_jobs(
                company_id=None, cutoff=now - timedelta(minutes=15), limit=1,
            ),
        )
        assert [j.id for j in capped] == [older_running]

        other_tenant = event_loop.run_until_complete(
            state_repo.list_non_terminal_jobs(
                company_id="99999999-9999-9999-9999-999999999999",
                cutoff=now - timedelta(minutes=15),
            ),
        )
        assert other_tenant == [], "a company filter must not see another's jobs"

    def test_list_jobs(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="jobs-project", languages=["python"]),
        )
        for _ in range(3):
            event_loop.run_until_complete(
                state_repo.create_job(project_id=project.id),
            )
        jobs = event_loop.run_until_complete(state_repo.list_jobs(project.id))
        assert len(jobs) == 3

    def test_cancel_job(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="cancel-project", languages=["python"]),
        )
        job = event_loop.run_until_complete(
            state_repo.create_job(project_id=project.id),
        )
        cancelled = event_loop.run_until_complete(state_repo.cancel_job(job.id))
        assert cancelled is not None
        assert cancelled.status == AnalysisStatus.CANCELLED
        assert cancelled.completed_at is not None


@pytest.mark.integration
class TestAuditLogPostgres:
    def test_roundtrip_audit_entry(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        rows = [
            {
                "entity_type": "convention",
                "entity_id": "proj-1::convention/foo",
                "action": "create",
                "actor_id": "user-1",
                "project_id": "proj-1",
                "payload_before": None,
                "payload_after": {"name": "foo", "severity": "must"},
            },
            {
                "entity_type": "knowledge",
                "entity_id": "proj-1::knowledge/note/bar",
                "action": "delete",
                "actor_id": "user-2",
                "project_id": "proj-1",
                "payload_before": {"title": "bar"},
                "payload_after": None,
            },
        ]
        written = event_loop.run_until_complete(state_repo.record_audit_entries(rows))
        assert written == 2

        all_entries = event_loop.run_until_complete(
            state_repo.list_audit_entries(project_id="proj-1"),
        )
        assert len(all_entries) == 2
        kinds = {e.entity_type for e in all_entries}
        assert kinds == {"convention", "knowledge"}

        by_type = event_loop.run_until_complete(
            state_repo.list_audit_entries(entity_type="convention"),
        )
        assert len(by_type) == 1
        assert by_type[0].payload_after == {"name": "foo", "severity": "must"}
        assert by_type[0].payload_before is None

    def test_empty_batch_noop(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        written = event_loop.run_until_complete(state_repo.record_audit_entries([]))
        assert written == 0


@pytest.mark.integration
class TestBatchGetUsersPostgres:
    """An id that is not a UUID names no user: it is dropped like any missing id, never fails the batch.

    Defect f11e9d32: knowledge written by the removed curator carries the author id ``curator``.
    Postgres refuses it as a ``uuid`` parameter, and the refusal used to fail the whole
    ``IN (...)`` — every author of an export then came out with an empty e-mail.
    """

    def test_an_id_that_is_not_a_uuid_leaves_the_others_resolved(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        alice = event_loop.run_until_complete(state_repo.create_user(
            email=f"alice-{uuid.uuid4()}@test.local", name="Alice", password_hash="x", role="user",
        ))
        bob = event_loop.run_until_complete(state_repo.create_user(
            email=f"bob-{uuid.uuid4()}@test.local", name="Bob", password_hash="x", role="user",
        ))

        users = event_loop.run_until_complete(
            state_repo.batch_get_users([alice.id, "curator", bob.id, str(uuid.uuid4())]),
        )

        assert {u.id: u.email for u in users} == {alice.id: alice.email, bob.id: bob.email}

    def test_only_ids_that_are_not_uuids_answer_nothing(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        assert event_loop.run_until_complete(state_repo.batch_get_users(["curator", "u1"])) == []


@pytest.mark.integration
class TestDeveloperVMPostgres:
    """T3.2 — developer_vm + vm_agent_token schema roundtrip."""

    def _insert_user(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        email: str = "vm-owner@example.com",
    ) -> str:
        user = event_loop.run_until_complete(
            state_repo.create_user(
                email=email, name="VM Owner", password_hash="x",
            ),
        )
        return user.id

    def _insert_vm(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        *,
        user_id: str,
        name: str = "laptop",
        enrollment_status: str = "pending",
        metadata: dict | None = None,
    ) -> str:
        """Direct raw-SQL insert — no repository layer yet (ships in T3.3)."""
        import uuid

        from sqlalchemy import text as _t
        vm_id = str(uuid.uuid4())

        async def _go() -> None:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                await session.execute(
                    _t(
                        "INSERT INTO developer_vm "
                        "(id, user_id, name, enrollment_status, metadata) "
                        "VALUES (:id, :user_id, :name, :status, :metadata)",
                    ),
                    {
                        "id": vm_id,
                        "user_id": user_id,
                        "name": name,
                        "status": enrollment_status,
                        "metadata": '{}' if metadata is None
                                    else __import__("json").dumps(metadata),
                    },
                )
                await session.commit()
        event_loop.run_until_complete(_go())
        return vm_id

    def test_vm_roundtrip_default_status_pending(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = self._insert_user(state_repo, event_loop)
        vm_id = self._insert_vm(state_repo, event_loop, user_id=user_id)

        from sqlalchemy import text as _t

        async def _fetch() -> dict:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                row = await session.execute(
                    _t(
                        "SELECT name, enrollment_status, metadata "
                        "FROM developer_vm WHERE id = :id",
                    ),
                    {"id": vm_id},
                )
                mapping = row.mappings().one()
                return dict(mapping)
        result = event_loop.run_until_complete(_fetch())
        assert result["name"] == "laptop"
        assert result["enrollment_status"] == "pending"
        assert result["metadata"] == {}

    def test_invalid_enrollment_status_rejected(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = self._insert_user(
            state_repo, event_loop, email="bad@example.com",
        )
        with pytest.raises(Exception) as exc_info:  # noqa: PT011 — IntegrityError subclass
            self._insert_vm(
                state_repo,
                event_loop,
                user_id=user_id,
                enrollment_status="paused",  # not in CHECK vocabulary
            )
        assert (
            "ck_developer_vm_enrollment_status" in str(exc_info.value)
            or "check" in str(exc_info.value).lower()
        )

    def test_vm_agent_token_fk_cascade(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Deleting a developer_vm cascades to its vm_agent_token rows."""
        from sqlalchemy import text as _t

        user_id = self._insert_user(
            state_repo, event_loop, email="cascade@example.com",
        )
        vm_id = self._insert_vm(state_repo, event_loop, user_id=user_id)

        async def _mint() -> None:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                await session.execute(
                    _t(
                        "INSERT INTO vm_agent_token "
                        "(token_jti, vm_id, user_id, scopes, expires_at) "
                        "VALUES (:jti, :vm_id, :user_id, ARRAY['exec'], "
                        "         NOW() + INTERVAL '1 day')",
                    ),
                    {"jti": "tok-1", "vm_id": vm_id, "user_id": user_id},
                )
                await session.commit()
        event_loop.run_until_complete(_mint())

        async def _delete_vm_and_count() -> int:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                await session.execute(
                    _t("DELETE FROM developer_vm WHERE id = :id"),
                    {"id": vm_id},
                )
                await session.commit()
                row = await session.execute(
                    _t(
                        "SELECT COUNT(*) AS c FROM vm_agent_token "
                        "WHERE vm_id = :id",
                    ),
                    {"id": vm_id},
                )
                return row.scalar_one()
        remaining = event_loop.run_until_complete(_delete_vm_and_count())
        assert remaining == 0

    def test_vm_agent_token_stores_scopes_array(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        from sqlalchemy import text as _t

        user_id = self._insert_user(
            state_repo, event_loop, email="scopes@example.com",
        )
        vm_id = self._insert_vm(state_repo, event_loop, user_id=user_id)

        async def _mint_and_read() -> list[str]:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                await session.execute(
                    _t(
                        "INSERT INTO vm_agent_token "
                        "(token_jti, vm_id, user_id, scopes, expires_at) "
                        "VALUES (:jti, :vm_id, :user_id, "
                        "         ARRAY['exec', 'dev_server'], "
                        "         NOW() + INTERVAL '1 hour')",
                    ),
                    {"jti": "tok-scopes", "vm_id": vm_id, "user_id": user_id},
                )
                await session.commit()
                row = await session.execute(
                    _t("SELECT scopes FROM vm_agent_token WHERE token_jti = :jti"),
                    {"jti": "tok-scopes"},
                )
                scopes: list[str] = row.scalar_one()
                return scopes
        scopes = event_loop.run_until_complete(_mint_and_read())
        assert set(scopes) == {"exec", "dev_server"}


@pytest.mark.integration
class TestDeveloperVMRepositoryPostgres:
    """T3.3.a — Repository CRUD for DeveloperVM + VMAgentToken."""

    def _insert_user(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        email: str = "vm-repo@example.com",
    ) -> str:
        user = event_loop.run_until_complete(
            state_repo.create_user(
                email=email, name="VM Repo Owner", password_hash="x",
            ),
        )
        return user.id

    def test_create_developer_vm_with_token_atomic(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import datetime as _dt

        user_id = self._insert_user(state_repo, event_loop)
        expires = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=7)
        vm, jti, returned_expires = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id,
                name="alpha",
                scopes=["dev_server", "exec"],
                expires_at=expires,
            ),
        )
        assert vm.user_id == user_id
        assert vm.enrollment_status == "pending"
        assert vm.name == "alpha"
        assert jti  # non-empty
        assert returned_expires == expires

        # Verify the token row landed in the same transaction.
        from sqlalchemy import text as _t

        async def _count() -> int:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                row = await session.execute(
                    _t(
                        "SELECT COUNT(*) AS c FROM vm_agent_token "
                        "WHERE token_jti = :jti AND vm_id = :vm_id "
                        "AND user_id = :user_id "
                        "AND scopes = ARRAY['dev_server', 'exec']::varchar[]",
                    ),
                    {"jti": jti, "vm_id": vm.id, "user_id": user_id},
                )
                return int(row.scalar_one())
        assert event_loop.run_until_complete(_count()) == 1

    def test_list_developer_vms_scoped_by_user(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import datetime as _dt

        u1 = self._insert_user(state_repo, event_loop, email="u1@e.com")
        u2 = self._insert_user(state_repo, event_loop, email="u2@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=u1, name="u1-vm1", scopes=["exec"], expires_at=exp,
            ),
        )
        event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=u1, name="u1-vm2", scopes=["exec"], expires_at=exp,
            ),
        )
        event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=u2, name="u2-vm", scopes=["exec"], expires_at=exp,
            ),
        )

        u1_vms = event_loop.run_until_complete(state_repo.list_developer_vms(u1))
        assert sorted(v.name for v in u1_vms) == ["u1-vm1", "u1-vm2"]
        u2_vms = event_loop.run_until_complete(state_repo.list_developer_vms(u2))
        assert [v.name for v in u2_vms] == ["u2-vm"]

    def test_revoke_developer_vm_cascades_to_live_tokens(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import datetime as _dt

        user_id = self._insert_user(state_repo, event_loop, email="rev@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="victim", scopes=["exec"], expires_at=exp,
            ),
        )

        existed, tokens_revoked = event_loop.run_until_complete(
            state_repo.revoke_developer_vm(vm.id, user_id),
        )
        assert existed is True
        assert tokens_revoked == 1

        # VM status + revoked_at stamped.
        fetched = event_loop.run_until_complete(state_repo.list_developer_vms(user_id))
        assert fetched[0].enrollment_status == "revoked"
        assert fetched[0].revoked_at is not None

        # Second revoke is idempotent-ish: tokens already revoked, so 0.
        existed_again, tokens_again = event_loop.run_until_complete(
            state_repo.revoke_developer_vm(vm.id, user_id),
        )
        assert existed_again is True
        assert tokens_again == 0

    def test_revoke_developer_vm_abandons_active_tasks(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Revoking a VM strands its tasks on a retired vm_id → flip the still-
        active ones to ``abandoned`` (terminal ones are left untouched)."""
        import datetime as _dt
        import uuid as _uuid

        from sqlalchemy import text as _t

        user_id = self._insert_user(state_repo, event_loop, email="abandon@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="strander", scopes=["exec"], expires_at=exp,
            ),
        )
        active_task, done_task = str(_uuid.uuid4()), str(_uuid.uuid4())

        async def _seed() -> None:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                proj = str(_uuid.uuid4())
                await session.execute(
                    _t(
                        "INSERT INTO projects (id, name, owner_id) "
                        "VALUES (:id, :name, :owner)",
                    ),
                    {"id": proj, "name": "abandon-proj", "owner": user_id},
                )
                for tid, status in ((active_task, "active"), (done_task, "completed")):
                    await session.execute(
                        _t(
                            "INSERT INTO task (id, user_id, project_id, vm_id, branch, "
                            "status) VALUES (:id, :u, :p, :vm, 'main', :s)",
                        ),
                        {"id": tid, "u": user_id, "p": proj, "vm": vm.id, "s": status},
                    )
                await session.commit()

        event_loop.run_until_complete(_seed())
        event_loop.run_until_complete(state_repo.revoke_developer_vm(vm.id, user_id))

        async def _row(task_id: str) -> tuple[str, str | None]:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                row = (
                    await session.execute(
                        _t("SELECT status, error_message FROM task WHERE id = :t"),
                        {"t": task_id},
                    )
                ).one()
                return row[0], row[1]

        active_status, active_err = event_loop.run_until_complete(_row(active_task))
        done_status, _ = event_loop.run_until_complete(_row(done_task))
        assert active_status == "abandoned"
        assert active_err and "revoked" in active_err.lower()
        assert done_status == "completed"  # terminal task left untouched

    def test_revoke_other_users_vm_returns_not_found(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Enumeration guard: VM id owned by U2 must look "missing" to U1."""
        import datetime as _dt

        u1 = self._insert_user(state_repo, event_loop, email="leak-u1@e.com")
        u2 = self._insert_user(state_repo, event_loop, email="leak-u2@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        u2_vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=u2, name="u2-owned", scopes=["exec"], expires_at=exp,
            ),
        )
        existed, tokens = event_loop.run_until_complete(
            state_repo.revoke_developer_vm(u2_vm.id, u1),
        )
        assert existed is False
        assert tokens == 0
        # U2's VM still live — U1 could not revoke it.
        still = event_loop.run_until_complete(state_repo.list_developer_vms(u2))
        assert still[0].enrollment_status == "pending"

    def test_delete_revoked_vm_purges_row_cascades_tokens_and_audits(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        """T-VM-purge — deleting a revoked VM drops the row + its tokens,
        and leaves a durable ``delete_vm`` audit entry behind."""
        import datetime as _dt

        from sqlalchemy import text as _t

        user_id = self._insert_user(state_repo, event_loop, email="purge@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="doomed", scopes=["exec"], expires_at=exp,
            ),
        )
        # A historical task pinned to this VM — it must SURVIVE the purge
        # (task.vm_id is SET NULL), not be cascade-deleted with the VM.
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="purge-proj"),
        )
        task = event_loop.run_until_complete(
            state_repo.create_task(
                user_id=user_id, project_id=project.id, vm_id=vm.id,
                branch="main", backend_config={},
            ),
        )
        # Must revoke first — a live VM cannot be purged.
        event_loop.run_until_complete(
            state_repo.revoke_developer_vm(vm.id, user_id),
        )

        existed, was_revoked, tokens_deleted = event_loop.run_until_complete(
            state_repo.delete_developer_vm(vm.id, user_id),
        )
        assert existed is True
        assert was_revoked is True
        assert tokens_deleted == 1

        # Row gone from the owner's list.
        remaining = event_loop.run_until_complete(
            state_repo.list_developer_vms(user_id),
        )
        assert remaining == []

        # Task survived (durable work history) but lost its VM pointer.
        surviving_task = event_loop.run_until_complete(
            state_repo.get_task(task.id),
        )
        assert surviving_task is not None
        assert surviving_task.vm_id is None

        async def _counts() -> tuple[int, int]:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                tok = await session.execute(
                    _t("SELECT COUNT(*) FROM vm_agent_token WHERE vm_id = :id"),
                    {"id": vm.id},
                )
                aud = await session.execute(
                    _t(
                        "SELECT COUNT(*) FROM audit_log "
                        "WHERE entity_type = 'developer_vm' "
                        "AND entity_id = :id AND action = 'delete_vm'",
                    ),
                    {"id": vm.id},
                )
                return int(tok.scalar_one()), int(aud.scalar_one())

        tokens_left, audit_rows = event_loop.run_until_complete(_counts())
        # FK cascade removed the ledger rows; audit survived (no FK to vm).
        assert tokens_left == 0
        assert audit_rows == 1

    def test_delete_active_vm_refused(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A VM that has NOT been revoked cannot be purged — the row stays."""
        import datetime as _dt

        user_id = self._insert_user(state_repo, event_loop, email="active-del@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="still-live", scopes=["exec"], expires_at=exp,
            ),
        )
        existed, was_revoked, tokens_deleted = event_loop.run_until_complete(
            state_repo.delete_developer_vm(vm.id, user_id),
        )
        assert existed is True
        assert was_revoked is False
        assert tokens_deleted == 0
        # Row untouched.
        still = event_loop.run_until_complete(state_repo.list_developer_vms(user_id))
        assert [v.name for v in still] == ["still-live"]

    def test_delete_other_users_vm_returns_not_found(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Enumeration guard: a revoked VM owned by U2 looks "missing" to U1."""
        import datetime as _dt

        u1 = self._insert_user(state_repo, event_loop, email="del-leak-u1@e.com")
        u2 = self._insert_user(state_repo, event_loop, email="del-leak-u2@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        u2_vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=u2, name="u2-owned", scopes=["exec"], expires_at=exp,
            ),
        )
        event_loop.run_until_complete(state_repo.revoke_developer_vm(u2_vm.id, u2))

        existed, was_revoked, tokens_deleted = event_loop.run_until_complete(
            state_repo.delete_developer_vm(u2_vm.id, u1),
        )
        assert existed is False
        assert was_revoked is False
        assert tokens_deleted == 0
        # U2's VM still present (revoked, but not purged).
        still = event_loop.run_until_complete(state_repo.list_developer_vms(u2))
        assert len(still) == 1

    def test_set_developer_vm_host_roundtrip(
        self, state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.c.0 — set + clear vm_host via repo, verify SQL column."""
        import datetime as _dt
        user_id = self._insert_user(
            state_repo, event_loop, email="vm-host-rt@example.com",
        )
        vm, _, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="vm-with-host", scopes=["dev_server"],
                expires_at=_dt.datetime.now(_dt.UTC) + _dt.timedelta(days=7),
            ),
        )
        # Fresh VM has NULL vm_host.
        fresh = event_loop.run_until_complete(state_repo.get_developer_vm(vm.id))
        assert fresh is not None
        assert fresh.vm_host is None

        # Set a host.
        updated = event_loop.run_until_complete(
            state_repo.set_developer_vm_host(vm.id, "192.168.1.50"),
        )
        assert updated is not None
        assert updated.vm_host == "192.168.1.50"

        # Clear it (operator un-configures).
        cleared = event_loop.run_until_complete(
            state_repo.set_developer_vm_host(vm.id, None),
        )
        assert cleared is not None
        assert cleared.vm_host is None

    def test_set_developer_vm_host_missing_vm_returns_none(
        self, state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Repo signals "no row" with None — servicer maps to NOT_FOUND."""
        import uuid
        result = event_loop.run_until_complete(
            state_repo.set_developer_vm_host(str(uuid.uuid4()), "1.2.3.4"),
        )
        assert result is None

    def test_set_developer_vm_host_emits_audit_when_actor_provided(
        self, state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-c — operator-driven write (actor_id present)
        emits an audit_log row with before/after vm_host payloads in
        the same transaction as the UPDATE.  Agent-self-report (no
        actor_id) MUST NOT emit one — operator-only attribution
        keeps the audit log free of per-tick heartbeat noise."""
        import datetime as _dt
        user_id = self._insert_user(
            state_repo, event_loop, email="vm-host-audit@example.com",
        )
        vm, _, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="vm-audit", scopes=["dev_server"],
                expires_at=_dt.datetime.now(_dt.UTC) + _dt.timedelta(days=7),
            ),
        )

        # Agent-style call (no actor_id) — write applies but no audit.
        event_loop.run_until_complete(
            state_repo.set_developer_vm_host(
                vm.id, "192.168.1.50", actor_id=None,
            ),
        )
        agent_entries = event_loop.run_until_complete(
            state_repo.list_audit_entries(entity_type="developer_vm"),
        )
        # Filter to this VM (other tests may leave entries; pin to id).
        for_this_vm = [
            e for e in agent_entries if e.entity_id == vm.id
        ]
        assert len(for_this_vm) == 0, (
            f"agent-self-report path must not emit audit; "
            f"got {len(for_this_vm)} entries"
        )

        # Operator-style call (actor_id set) — audit row appears with
        # before=prior-value, after=new-value.
        event_loop.run_until_complete(
            state_repo.set_developer_vm_host(
                vm.id, "10.0.0.99", actor_id=user_id,
            ),
        )
        op_entries = event_loop.run_until_complete(
            state_repo.list_audit_entries(entity_type="developer_vm"),
        )
        for_this_vm = [e for e in op_entries if e.entity_id == vm.id]
        assert len(for_this_vm) == 1
        audit = for_this_vm[0]
        assert audit.entity_type == "developer_vm"
        assert audit.action == "set_vm_host"
        assert audit.actor_id == user_id
        assert audit.payload_before == {"vm_host": "192.168.1.50"}
        assert audit.payload_after == {"vm_host": "10.0.0.99"}

        # Clear via operator — audit's after carries None.
        event_loop.run_until_complete(
            state_repo.set_developer_vm_host(
                vm.id, None, actor_id=user_id,
            ),
        )
        op_entries = event_loop.run_until_complete(
            state_repo.list_audit_entries(entity_type="developer_vm"),
        )
        for_this_vm = [e for e in op_entries if e.entity_id == vm.id]
        assert len(for_this_vm) == 2  # noqa: PLR2004
        # Most-recent first per list_audit_entries' ORDER BY at DESC.
        latest = for_this_vm[0]
        assert latest.payload_before == {"vm_host": "10.0.0.99"}
        assert latest.payload_after == {"vm_host": None}

    def test_set_developer_vm_host_if_empty_skip_emits_no_audit(
        self, state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """When ``if_empty=True`` AND the row already has a vm_host,
        the UPDATE doesn't apply → no state change → no audit row,
        even if actor_id is somehow set.  (Today's caller chain
        doesn't combine if_empty=True with actor_id; this is a
        defensive invariant pin in case a future caller does.)
        """
        import datetime as _dt
        user_id = self._insert_user(
            state_repo, event_loop, email="vm-host-ifempty@example.com",
        )
        vm, _, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="vm-ifempty",
                scopes=["dev_server"],
                expires_at=_dt.datetime.now(_dt.UTC) + _dt.timedelta(days=7),
            ),
        )
        # Pre-seed a value.
        event_loop.run_until_complete(
            state_repo.set_developer_vm_host(vm.id, "operator-set"),
        )
        # Now try to overwrite with if_empty=True + actor_id — should
        # skip the UPDATE (row non-empty) AND skip the audit.
        result = event_loop.run_until_complete(
            state_repo.set_developer_vm_host(
                vm.id, "agent-detected",
                if_empty=True, actor_id="user-x",
            ),
        )
        assert result is not None
        assert result.vm_host == "operator-set"  # unchanged
        entries = event_loop.run_until_complete(
            state_repo.list_audit_entries(entity_type="developer_vm"),
        )
        for_this_vm = [e for e in entries if e.entity_id == vm.id]
        assert len(for_this_vm) == 0, (
            "skipped if_empty write must NOT emit audit; "
            f"got {len(for_this_vm)} entries"
        )

    def _token_rows(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, vm_id: str,
    ) -> list[tuple[str, list[str], bool, str | None]]:
        from sqlalchemy import text as _t

        async def _read() -> list[tuple[str, list[str], bool, str | None]]:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                rows = await session.execute(
                    _t(
                        "SELECT token_jti, scopes, revoked_at IS NOT NULL, company_id "
                        "FROM vm_agent_token WHERE vm_id = :vm_id ORDER BY issued_at",
                    ),
                    {"vm_id": vm_id},
                )
                return [(r[0], list(r[1]), bool(r[2]), r[3]) for r in rows]

        return event_loop.run_until_complete(_read())

    def test_the_placement_is_stored_with_the_machine(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import datetime as _dt

        user_id = self._insert_user(state_repo, event_loop, email="place@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="council", scopes=["exec"], expires_at=exp,
                placement="council_host",
            ),
        )
        fetched = event_loop.run_until_complete(state_repo.get_developer_vm(vm.id))
        assert fetched is not None
        assert fetched.vm_metadata == {"placement": "council_host"}

    def test_a_fresh_token_keeps_the_machine_and_retires_the_old_one(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """RN-5.2: renewal is a new ledger row for the SAME vm_id — tasks hold that id."""
        import datetime as _dt

        user_id = self._insert_user(state_repo, event_loop, email="renew@e.com")
        now = _dt.datetime.now(_dt.UTC)
        vm, old_jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="council", scopes=["exec", "dev_server"],
                expires_at=now + _dt.timedelta(days=10), placement="council_host",
            ),
        )

        issue = event_loop.run_until_complete(
            state_repo.issue_developer_vm_token(
                vm_id=vm.id, user_id=user_id, expires_at=now + _dt.timedelta(days=365),
            ),
        )

        assert isinstance(issue, VmTokenIssue), issue
        assert issue.vm.id == vm.id
        assert issue.token_jti and issue.token_jti != old_jti
        assert issue.scopes == ("dev_server", "exec")
        assert issue.tokens_retired == 1
        rows = self._token_rows(state_repo, event_loop, vm.id)
        assert [(jti, revoked) for jti, _s, revoked, _c in rows] == [
            (old_jti, True), (issue.token_jti, False),
        ]
        assert sorted(rows[1][1]) == ["dev_server", "exec"]
        # The VM itself is untouched: same row, still enrolled.
        fetched = event_loop.run_until_complete(state_repo.get_developer_vm(vm.id))
        assert fetched is not None
        assert fetched.revoked_at is None
        assert fetched.vm_metadata == {"placement": "council_host"}

    def test_the_ledger_says_which_of_a_machines_tokens_is_live(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """RN-5.2: after a renewal the old jti reads revoked, the new one live, a stranger unknown."""
        import datetime as _dt

        user_id = self._insert_user(state_repo, event_loop, email="state@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=30)
        vm, old_jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="council", scopes=["exec"], expires_at=exp,
            ),
        )
        other_vm, other_jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name="laptop", scopes=["exec"], expires_at=exp,
            ),
        )
        assert event_loop.run_until_complete(
            state_repo.vm_agent_token_state(vm.id, old_jti),
        ) == "live"

        issue = event_loop.run_until_complete(
            state_repo.issue_developer_vm_token(vm_id=vm.id, user_id=user_id, expires_at=exp),
        )
        assert isinstance(issue, VmTokenIssue), issue

        def state(vm_id: str, jti: str) -> str:
            return event_loop.run_until_complete(state_repo.vm_agent_token_state(vm_id, jti))

        assert state(vm.id, old_jti) == "revoked"
        assert state(vm.id, issue.token_jti) == "live"
        # Another VM's live token does not vouch for this one.
        assert state(vm.id, other_jti) == "unknown"
        assert state(other_vm.id, other_jti) == "live"

    def test_a_fresh_token_is_refused_for_a_revoked_or_foreign_machine(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import datetime as _dt

        owner = self._insert_user(state_repo, event_loop, email="own@e.com")
        stranger = self._insert_user(state_repo, event_loop, email="str@e.com")
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=30)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=owner, name="council", scopes=["exec"], expires_at=exp,
            ),
        )

        foreign = event_loop.run_until_complete(
            state_repo.issue_developer_vm_token(vm_id=vm.id, user_id=stranger, expires_at=exp),
        )
        missing = event_loop.run_until_complete(
            state_repo.issue_developer_vm_token(
                vm_id="6f1c3c1e-2b8f-4e43-9a51-0d1d3a7d4b11", user_id=owner, expires_at=exp,
            ),
        )
        event_loop.run_until_complete(state_repo.revoke_developer_vm(vm.id, owner))
        revoked = event_loop.run_until_complete(
            state_repo.issue_developer_vm_token(vm_id=vm.id, user_id=owner, expires_at=exp),
        )

        assert (foreign, missing, revoked) == ("missing", "missing", "revoked")
        # Nothing was minted by any refusal.
        assert len(self._token_rows(state_repo, event_loop, vm.id)) == 1


class TestAMachineIsOpenToCompaniesPostgres:
    """RN-D21: a machine is open to a set of companies, whose members run tasks on it without a
    grant. The local agent starts open to the default company — the installer registers it for the
    team, which must not wait for an admin to switch anything on. A developer's own VM starts open
    to nobody: its tasks spend its owner's vendor subscription."""

    _CO_A = "0a0a0a0a-0000-4000-8000-00000000000a"
    _CO_B = "0b0b0b0b-0000-4000-8000-00000000000b"

    def _machine(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, *,
        email: str, placement: str = "vm", company_id: str | None = None,
    ) -> Any:
        user = event_loop.run_until_complete(
            state_repo.create_user(email=email, name="Machine Owner", password_hash="x"),
        )
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user.id, name=email, scopes=["exec"],
                expires_at=datetime.now(UTC) + timedelta(days=1),
                company_id=company_id, placement=placement,
            ),
        )
        return vm

    def test_the_local_agent_starts_open_to_the_default_company(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        from state_service.config import settings

        vm = self._machine(state_repo, event_loop, email="local@e.com", placement="council_host")

        fetched = event_loop.run_until_complete(state_repo.get_developer_vm(vm.id))
        assert fetched is not None
        assert fetched.shared_company_ids == [settings.default_company_id]

    def test_a_developer_machine_starts_open_to_nobody(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        vm = self._machine(state_repo, event_loop, email="laptop@e.com")

        fetched = event_loop.run_until_complete(state_repo.get_developer_vm(vm.id))
        assert fetched is not None
        assert fetched.shared_company_ids == []

    def test_a_company_lists_a_machine_open_to_it_and_not_one_open_to_another(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        open_to_a = self._machine(state_repo, event_loop, email="open-a@e.com", company_id=self._CO_B)
        closed = self._machine(state_repo, event_loop, email="closed@e.com", company_id=self._CO_B)
        event_loop.run_until_complete(state_repo.set_developer_vm_companies(
            vm_id=open_to_a.id, company_ids=[self._CO_A], actor_id="admin-1",
        ))

        listed_for_a = event_loop.run_until_complete(state_repo.list_developer_vms(company_id=self._CO_A))
        listed_for_b = event_loop.run_until_complete(state_repo.list_developer_vms(company_id=self._CO_B))

        assert [vm.id for vm in listed_for_a] == [open_to_a.id]
        # Its home company still lists it, beside the machine nobody opened.
        assert {vm.id for vm in listed_for_b} == {open_to_a.id, closed.id}

    def test_the_set_is_replaced_whole_and_the_change_is_audited(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        vm = self._machine(state_repo, event_loop, email="audited@e.com", company_id=self._CO_B)
        for company_ids in ([self._CO_A, self._CO_B], [self._CO_B], []):
            event_loop.run_until_complete(state_repo.set_developer_vm_companies(
                vm_id=vm.id, company_ids=company_ids, actor_id="admin-1",
            ))

        fetched = event_loop.run_until_complete(state_repo.get_developer_vm(vm.id))
        assert fetched is not None
        assert fetched.shared_company_ids == []
        entries = event_loop.run_until_complete(state_repo.list_audit_entries(entity_type="developer_vm"))
        mine = [e for e in entries if e.entity_id == vm.id and e.action == "set_vm_companies"]
        # Most recent first.
        assert [(e.payload_before, e.payload_after) for e in mine] == [
            ({"shared_company_ids": [self._CO_B]}, {"shared_company_ids": []}),
            ({"shared_company_ids": [self._CO_A, self._CO_B]}, {"shared_company_ids": [self._CO_B]}),
            ({"shared_company_ids": []}, {"shared_company_ids": [self._CO_A, self._CO_B]}),
        ]
        assert {(e.actor_id, e.company_id) for e in mine} == {("admin-1", self._CO_B)}

    def test_a_machine_that_is_not_there_changes_nothing(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        missing = str(uuid.uuid4())

        result = event_loop.run_until_complete(state_repo.set_developer_vm_companies(
            vm_id=missing, company_ids=[self._CO_A], actor_id="admin-1",
        ))

        assert result is None
        entries = event_loop.run_until_complete(state_repo.list_audit_entries(entity_type="developer_vm"))
        assert [e for e in entries if e.entity_id == missing] == []


class TestExpireStaleDeveloperVMsPostgres:
    """T3.6.e — Batch watchdog sweep flipping silent online VMs to offline.

    Tests the SQL shape: only ``enrollment_status='online'`` rows whose
    ``last_seen_at`` is strictly older than the cutoff get flipped.
    ``revoked`` stays revoked (mirror of the heartbeat one-way lock);
    ``pending`` / ``offline`` / fresh-online are all ignored.
    """

    def _insert_user(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        email: str,
    ) -> str:
        user = event_loop.run_until_complete(
            state_repo.create_user(email=email, name="Watchdog", password_hash="x"),
        )
        return user.id

    def _make_vm_with_status(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        user_id: str,
        *,
        name: str,
        enrollment_status: str,
        last_seen_offset_seconds: int | None,
    ) -> str:
        """Insert a VM and manually set status + last_seen_at to an offset.

        ``last_seen_offset_seconds`` is subtracted from NOW — 120 means
        "seen 120s ago" (stale at a 60s threshold).  ``None`` leaves
        ``last_seen_at`` NULL (the default for pending rows).
        """
        import datetime as _dt

            # Token expiry is irrelevant to this test; pick something in-range.
        exp = _dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1)
        vm, _jti, _ = event_loop.run_until_complete(
            state_repo.create_developer_vm_with_token(
                user_id=user_id, name=name, scopes=["exec"], expires_at=exp,
            ),
        )

        from sqlalchemy import text as _t

        if last_seen_offset_seconds is not None:
            cutoff = _dt.datetime.now(_dt.UTC) - _dt.timedelta(
                seconds=last_seen_offset_seconds,
            )

            async def _patch() -> None:
                async with state_repo._session_factory() as session:  # noqa: SLF001
                    await session.execute(
                        _t(
                            "UPDATE developer_vm SET enrollment_status = :st, "
                            "last_seen_at = :ls WHERE id = :id",
                        ),
                        {"st": enrollment_status, "ls": cutoff, "id": vm.id},
                    )
                    await session.commit()

            event_loop.run_until_complete(_patch())
        elif enrollment_status != "pending":

            async def _patch_status() -> None:
                async with state_repo._session_factory() as session:  # noqa: SLF001
                    await session.execute(
                        _t(
                            "UPDATE developer_vm SET enrollment_status = :st "
                            "WHERE id = :id",
                        ),
                        {"st": enrollment_status, "id": vm.id},
                    )
                    await session.commit()

            event_loop.run_until_complete(_patch_status())
        return vm.id

    def _fetch_status(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        vm_id: str,
    ) -> str:
        vm = event_loop.run_until_complete(state_repo.get_developer_vm(vm_id))
        assert vm is not None
        return vm.enrollment_status

    def test_only_stale_online_rows_flip_to_offline(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = self._insert_user(state_repo, event_loop, "expire-mix@e.com")
        stale_online = self._make_vm_with_status(
            state_repo, event_loop, user_id,
            name="stale", enrollment_status="online",
            last_seen_offset_seconds=120,
        )
        fresh_online = self._make_vm_with_status(
            state_repo, event_loop, user_id,
            name="fresh", enrollment_status="online",
            last_seen_offset_seconds=10,
        )
        pending = self._make_vm_with_status(
            state_repo, event_loop, user_id,
            name="pending", enrollment_status="pending",
            last_seen_offset_seconds=None,
        )
        already_offline = self._make_vm_with_status(
            state_repo, event_loop, user_id,
            name="offline", enrollment_status="offline",
            last_seen_offset_seconds=120,
        )
        revoked_stale = self._make_vm_with_status(
            state_repo, event_loop, user_id,
            name="revoked", enrollment_status="revoked",
            last_seen_offset_seconds=120,
        )

        expired = event_loop.run_until_complete(
            state_repo.expire_stale_developer_vms(60),
        )

        assert expired == 1
        assert self._fetch_status(state_repo, event_loop, stale_online) == "offline"
        assert self._fetch_status(state_repo, event_loop, fresh_online) == "online"
        assert self._fetch_status(state_repo, event_loop, pending) == "pending"
        assert self._fetch_status(state_repo, event_loop, already_offline) == "offline"
        assert self._fetch_status(state_repo, event_loop, revoked_stale) == "revoked"

    def test_multiple_stale_rows_counted(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id = self._insert_user(state_repo, event_loop, "expire-many@e.com")
        for i in range(3):
            self._make_vm_with_status(
                state_repo, event_loop, user_id,
                name=f"stale-{i}", enrollment_status="online",
                last_seen_offset_seconds=120,
            )

        expired = event_loop.run_until_complete(
            state_repo.expire_stale_developer_vms(60),
        )
        assert expired == 3

    def test_zero_threshold_rejected_at_repo(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Defence-in-depth: the repo rejects zero/negative even though
        the servicer already did — direct callers (e.g. scripts) must
        not be able to slip through.
        """
        import pytest

        with pytest.raises(ValueError, match="must be > 0"):
            event_loop.run_until_complete(
                state_repo.expire_stale_developer_vms(0),
            )


@pytest.mark.integration
class TestDevServerRepositoryPostgres:
    """T10.4.b — dev_server table + repo roundtrip against real Postgres."""

    def _insert_user_vm_task(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> tuple[str, str, str]:
        """Create the (user, vm, task) chain dev_server FKs depend on.

        Returns ``(user_id, vm_id, task_id)``.
        """
        import uuid

        from sqlalchemy import text as _t

        user_id = event_loop.run_until_complete(
            state_repo.create_user(
                email=f"devsvr-{uuid.uuid4().hex[:8]}@example.com",
                name="Dev Server Owner",
                password_hash="x",
            ),
        ).id
        vm_id = str(uuid.uuid4())
        task_id = str(uuid.uuid4())

        async def _go() -> None:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                # Use raw SQL for VM + task (avoids depending on full CRUD
                # surfaces for related tables that may have validation
                # paths not relevant to this test).
                # Need an actual project for the task FK.
                project_id = str(uuid.uuid4())
                await session.execute(
                    _t(
                        "INSERT INTO projects (id, name, owner_id) "
                        "VALUES (:id, :name, :owner)",
                    ),
                    {
                        "id": project_id, "name": "dev-server-test-proj",
                        "owner": user_id,
                    },
                )
                await session.execute(
                    _t(
                        "INSERT INTO developer_vm "
                        "(id, user_id, name, enrollment_status, metadata) "
                        "VALUES (:id, :user_id, 'test-vm', 'online', '{}')",
                    ),
                    {"id": vm_id, "user_id": user_id},
                )
                await session.execute(
                    _t(
                        "INSERT INTO task "
                        "(id, user_id, project_id, vm_id, branch, status) "
                        "VALUES (:id, :user, :proj, :vm, 'main', 'active')",
                    ),
                    {
                        "id": task_id, "user": user_id, "proj": project_id,
                        "vm": vm_id,
                    },
                )
                await session.commit()

        event_loop.run_until_complete(_go())
        return user_id, vm_id, task_id

    def test_register_get_unregister_roundtrip(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        started = datetime.now(UTC).replace(microsecond=0)

        # Register
        row = event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1234,
                started_at=started,
            ),
        )
        assert row is not None
        assert row.task_id == task_id
        assert row.status == "starting"
        assert row.port == 3000
        assert row.pid == 1234

        # Get
        fetched = event_loop.run_until_complete(state_repo.get_dev_server(task_id))
        assert fetched is not None
        assert fetched.task_id == task_id

        # Unregister
        deleted = event_loop.run_until_complete(
            state_repo.unregister_dev_server(task_id),
        )
        assert deleted is True
        # Idempotent — second call returns False.
        assert event_loop.run_until_complete(
            state_repo.unregister_dev_server(task_id),
        ) is False
        # Get after delete → None.
        assert event_loop.run_until_complete(
            state_repo.get_dev_server(task_id),
        ) is None

    def test_update_status_to_crashed_with_exit_code_and_error(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3001, pid=2222,
                started_at=datetime.now(UTC),
            ),
        )
        updated = event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="crashed",
                exit_code=137, error_message="OOM kill",
            ),
        )
        assert updated is not None
        assert updated.status == "crashed"
        assert updated.exit_code == 137
        assert updated.error_message == "OOM kill"

    def test_a_crash_cause_longer_than_its_column_is_kept_cut_and_marked(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A cause past its column failed the whole status write, leaving the
        server shown as running after it crashed; it is kept cut and marked."""
        from state_service.models import DevServer
        from state_service.stored_text import CUT_MARK

        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3002, pid=3333,
                started_at=datetime.now(UTC),
            ),
        )
        cause = "Traceback (most recent call last):\n" + "  File \"app.py\", line 1\n" * 200

        updated = event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="crashed", exit_code=1, error_message=cause,
            ),
        )

        limit = DevServer.__table__.c.error_message.type.length  # type: ignore[attr-defined]
        assert updated is not None
        assert updated.status == "crashed"
        assert updated.error_message is not None
        assert len(updated.error_message) == limit
        assert updated.error_message.endswith(CUT_MARK)
        assert cause.startswith(updated.error_message[: -len(CUT_MARK)])

    def test_update_status_missing_row_returns_none(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import uuid
        result = event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=str(uuid.uuid4()), status="running",
                exit_code=0, error_message=None,
            ),
        )
        assert result is None

    def test_list_by_status_returns_oldest_first(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """ORDER BY started_at ASC pinned — reconciliation sweep depends
        on processing oldest stale rows first."""
        _, vm_id_a, task_a = self._insert_user_vm_task(state_repo, event_loop)
        _, _, task_b = self._insert_user_vm_task(state_repo, event_loop)

        older = datetime(2026, 5, 1, tzinfo=UTC)
        newer = datetime(2026, 5, 20, tzinfo=UTC)
        # Insert B first (newer) then A (older) to prove ordering is by
        # started_at not insertion time.
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_b, vm_id=vm_id_a, port=3000, pid=1,
                started_at=newer,
            ),
        )
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_a, vm_id=vm_id_a, port=3001, pid=2,
                started_at=older,
            ),
        )

        rows = event_loop.run_until_complete(
            state_repo.list_dev_servers_by_status(["starting"]),
        )
        task_ids = [r.task_id for r in rows]
        assert task_a in task_ids
        assert task_b in task_ids
        assert task_ids.index(task_a) < task_ids.index(task_b)

    def test_register_on_active_row_returns_none_and_preserves_row(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-e L1 contract: ``INSERT … ON CONFLICT DO UPDATE
        WHERE status IN ('crashed','stopped')`` keeps active
        (``starting`` / ``running``) rows un-overwritten and returns
        ``None`` so the servicer can map to ``ALREADY_EXISTS``.  This
        replaces the pre-followup-e ``IntegrityError`` path.  Pins both
        halves: (a) None return, (b) original row's port/pid preserved
        (a successful overwrite would have changed them)."""
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        original = event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )
        assert original is not None
        assert original.status == "starting"

        second = event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3001, pid=2,
                started_at=datetime.now(UTC),
            ),
        )
        assert second is None, (
            "active row must block in-place overwrite; servicer maps to "
            "ALREADY_EXISTS"
        )
        # Persisted row is the ORIGINAL — second call's port/pid were
        # rejected by the ON CONFLICT WHERE filter.
        preserved = event_loop.run_until_complete(
            state_repo.get_dev_server(task_id),
        )
        assert preserved is not None
        assert preserved.port == 3000
        assert preserved.pid == 1

    def test_register_on_crashed_row_transitions_in_place(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-e L1 contract: ``ON CONFLICT WHERE`` lets
        Start retry overwrite a terminal (``crashed`` / ``stopped``)
        row.  Pins: refreshed vm/port/pid, status flipped back to
        ``starting``, exit_code and error_message cleared."""
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )
        event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="crashed",
                exit_code=137, error_message="OOM kill",
            ),
        )

        # Start retry — must in-place-transition the crashed row.
        new_started = datetime.now(UTC)
        replaced = event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3500, pid=9999,
                started_at=new_started,
            ),
        )
        assert replaced is not None
        assert replaced.status == "starting"
        assert replaced.port == 3500
        assert replaced.pid == 9999
        assert replaced.exit_code is None
        assert replaced.error_message is None

    def test_update_with_expected_from_statuses_rejects_when_mismatch(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-e L1 contract: state-machine gate.  When the
        row's current status is not in ``expected_from_statuses`` the
        write is skipped and ``None`` is returned (servicer surfaces
        ``not_in_expected_state=true``)."""
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )
        # Transition to running first.
        event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="running",
                exit_code=None, error_message=None,
            ),
        )

        # Now an activity tries to flip to running with the expectation
        # that the row is still starting — must be rejected.
        result = event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="running",
                exit_code=None, error_message=None,
                expected_from_statuses=("starting",),
            ),
        )
        assert result is None
        # Row still in running — write was a no-op.
        existing = event_loop.run_until_complete(
            state_repo.get_dev_server(task_id),
        )
        assert existing is not None
        assert existing.status == "running"

    def test_update_with_expected_from_statuses_accepts_when_match(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-e L1 contract: happy path for the gate —
        Start activity's Step-7 flip with ``expected_from=("starting",)``
        succeeds against a row that's still in ``starting``."""
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )
        result = event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="running",
                exit_code=None, error_message=None,
                expected_from_statuses=("starting",),
            ),
        )
        assert result is not None
        assert result.status == "running"

    def test_unregister_with_expected_statuses_skips_on_mismatch(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-e L1 contract: failed-Start cleanup passes
        ``expected_statuses=("starting","crashed")`` so a parallel-Stop's
        already-completed delete isn't redundantly re-attempted on a
        row that some other path transitioned to ``running``.  Pin:
        the row stays put when status is outside the filter."""
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )
        event_loop.run_until_complete(
            state_repo.update_dev_server_status(
                task_id=task_id, status="running",
                exit_code=None, error_message=None,
            ),
        )

        deleted = event_loop.run_until_complete(
            state_repo.unregister_dev_server(
                task_id, expected_statuses=("starting", "crashed"),
            ),
        )
        assert deleted is False
        # Row still present.
        existing = event_loop.run_until_complete(
            state_repo.get_dev_server(task_id),
        )
        assert existing is not None
        assert existing.status == "running"

    def test_unregister_with_expected_statuses_deletes_on_match(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """T10.4.followup-e L1 contract: filter matches → delete fires,
        returns True.  Symmetric to the skips-on-mismatch test."""
        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )

        deleted = event_loop.run_until_complete(
            state_repo.unregister_dev_server(
                task_id, expected_statuses=("starting", "crashed"),
            ),
        )
        assert deleted is True
        assert event_loop.run_until_complete(
            state_repo.get_dev_server(task_id),
        ) is None

    def test_port_check_constraint_rejects_privileged(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """SQL ``CHECK (port BETWEEN 1024 AND 65535)`` is the third line
        of defence after agent (T10.4.a) and servicer (T10.4.b) range
        gates. Hand-edited row / future bug must hit the constraint."""
        import pytest as _pt
        from sqlalchemy.exc import IntegrityError

        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        with _pt.raises(IntegrityError):
            event_loop.run_until_complete(
                state_repo.register_dev_server(
                    task_id=task_id, vm_id=vm_id, port=80, pid=1,
                    started_at=datetime.now(UTC),
                ),
            )

    def test_task_delete_cascades_to_dev_server(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """ON DELETE CASCADE on task_id FK — deleting the parent task
        removes the dev_server row automatically."""
        from sqlalchemy import text as _t

        _, vm_id, task_id = self._insert_user_vm_task(state_repo, event_loop)
        event_loop.run_until_complete(
            state_repo.register_dev_server(
                task_id=task_id, vm_id=vm_id, port=3000, pid=1,
                started_at=datetime.now(UTC),
            ),
        )

        async def _drop_task() -> None:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                await session.execute(
                    _t("DELETE FROM task WHERE id = :id"),
                    {"id": task_id},
                )
                await session.commit()

        event_loop.run_until_complete(_drop_task())
        # dev_server row gone too — no separate Unregister needed.
        assert event_loop.run_until_complete(
            state_repo.get_dev_server(task_id),
        ) is None


@pytest.mark.integration
class TestTaskTokenSummaryPostgres:
    """The budget's spend side against real Postgres: one terminal row per turn, its tokens summed by
    kind. The rows are written through the real ``append_chat_message`` — its supersede path decides what
    a turn's single terminal carries — with the payloads the real projection writes (``tokens_payload``).
    """

    @staticmethod
    def _make_task(
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        *,
        email: str,
    ) -> tuple[str, str]:
        user = event_loop.run_until_complete(
            state_repo.create_user(email=email, name="Budget User", password_hash="x"),
        )
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=user.id, name="budget-proj", languages=["python"]),
        )
        task = event_loop.run_until_complete(
            state_repo.create_task(
                user_id=user.id, project_id=project.id, vm_id=None, branch="main",
                backend_config={"token_caps": {"output_tokens": 1000}},
            ),
        )
        return task.id, user.id

    @staticmethod
    def _tokens(**kinds: int) -> dict[str, Any]:
        from ai_council_proto.ai_council.agent.v1 import ModelTokens, TokenUsage
        from ai_council_shared.prompt_events import tokens_payload

        return tokens_payload(TokenUsage(reported=True, models=[ModelTokens(model="claude-sonnet-5-5", **kinds)]))

    def test_one_turn_per_terminal_and_a_later_verdict_keeps_what_was_spent(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        task_id, user_id = self._make_task(state_repo, event_loop, email="budget-sum@example.com")

        def append(prid: str, kind: str, payload: dict[str, Any], turn_seq: int = 9) -> None:
            event_loop.run_until_complete(state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="assistant", kind=kind, payload=payload,
                prompt_request_id=prid, turn_seq=turn_seq,
            ))

        append("p1", "turn_complete", {"session_id": "s", "tokens": self._tokens(output_tokens=100, input_tokens=5)})
        # The agent's own failure measured its leg; the orchestrator's later verdict measures nothing
        # and supersedes it in place — the turn's spend must survive the rewrite.
        append("p2", "error", {"message": "boom", "code": "claude_error", "tokens": self._tokens(output_tokens=40)})
        append("p2", "error", {"message": "contact lost", "code": "dispatch_lost"})
        # A row written before 2026-10-28: a dollar figure, no tokens — a turn nobody can count.
        append("p3", "turn_complete", {"session_id": "s", "cost_usd": 0.25})
        # Not a terminal: never summed, whatever it carries.
        append("p1", "assistant_text", {"tokens": self._tokens(output_tokens=10**6)}, turn_seq=1)

        summary = event_loop.run_until_complete(state_repo.get_task_token_summary(task_id))
        assert (summary.output_tokens, summary.input_tokens) == (140, 5)
        assert (summary.turns_with_tokens, summary.turns_without_tokens) == (2, 1)

    def test_a_task_with_no_turns_spent_nothing(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        task_id, _user_id = self._make_task(state_repo, event_loop, email="budget-zero@example.com")
        summary = event_loop.run_until_complete(state_repo.get_task_token_summary(task_id))
        assert summary == type(summary)()


class TestTurnTerminalIsSingularPostgres:
    """A turn ends exactly once, whichever producer gets there first.

    Since the workspace-turn incident a turn has three possible producers of a
    terminal row — the agent's own turn_complete/error, agent-gateway's turn
    supervisor (budget expiry / agent disconnect), and the orchestrator (the
    dispatch never reached the agent). They can legitimately race. The UI's
    completion oracle is "a terminal row exists", so two of them would render a
    spurious error bubble under a perfectly good answer.
    """

    @staticmethod
    def _make_task(
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        *,
        email: str,
    ) -> tuple[str, str]:
        user = event_loop.run_until_complete(
            state_repo.create_user(
                email=email, name="Terminal User", password_hash="x",
            ),
        )
        project = event_loop.run_until_complete(
            state_repo.create_project(
                owner_id=user.id, name="terminal-proj", languages=["python"],
            ),
        )
        task = event_loop.run_until_complete(
            state_repo.create_task(
                user_id=user.id, project_id=project.id, vm_id=None,
                branch="main", backend_config={},
            ),
        )
        return task.id, user.id

    def _append(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        task_id: str,
        user_id: str,
        kind: str,
    ):  # noqa: ANN202
        return event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system",
                kind=kind, payload={"code": kind},
                prompt_request_id="turn-1", turn_seq=-1,
            ),
        )

    def test_late_error_after_turn_complete_is_dropped(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-late-error@example.com",
        )
        first = self._append(
            state_repo, event_loop, task_id, user_id, "turn_complete",
        )
        second = self._append(state_repo, event_loop, task_id, user_id, "error")

        assert first is not None
        # The existing row comes back rather than a new one being written.
        assert second is not None
        assert second.id == first.id
        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        terminals = [r for r in rows if r.kind in ("turn_complete", "error")]
        assert len(terminals) == 1
        assert terminals[0].kind == "turn_complete"

    def test_second_error_from_another_producer_is_dropped(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """gateway watchdog and orchestrator both declaring the turn dead."""
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-double-error@example.com",
        )
        self._append(state_repo, event_loop, task_id, user_id, "error")
        self._append(state_repo, event_loop, task_id, user_id, "error")

        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        assert len([r for r in rows if r.kind == "error"]) == 1

    def test_a_completion_supersedes_an_earlier_error(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The turn failed, then it did not — the row must say so.

        "First writer wins" was the wrong tiebreak, and the comment above this
        rule named the very case it gets wrong: "the agent replying just as its
        watchdog fires". The answer is on the user's screen and in history, and
        the turn's terminal says it disconnected.

        Seen live 2026-08-06 (task ddc545bb): the gateway wrote
        ``agent_disconnected`` when its grace expired at 08:39:38, the dispatch
        retry re-ran the same turn, and the agent completed it at 08:41:34 —
        87 s of work, no error. The completion was dropped as a "late terminal"
        and the chat kept the failure.
        """
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-superseded@example.com",
        )
        first = self._append(state_repo, event_loop, task_id, user_id, "error")
        second = self._append(
            state_repo, event_loop, task_id, user_id, "turn_complete",
        )

        assert first is not None
        assert second is not None
        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        terminals = [r for r in rows if r.kind in ("turn_complete", "error")]
        assert len(terminals) == 1, "a turn still ends exactly once"
        assert terminals[0].kind == "turn_complete", (
            "the completion must replace the earlier failure"
        )

    def test_the_superseded_terminal_ends_the_transcript(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """One row, moved to the end — not a second row, and not left mid-stream.

        Keeping the original ``seq`` was the first attempt, and the live run of
        2026-08-06 showed why it is wrong: a turn is only superseded when more
        events arrived AFTER its first terminal, so the row stayed in the middle
        with the retry's work rendered below it. That is the same "work after the
        ending" the agent-side fix removed, reappearing in the transcript.
        """
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-last@example.com",
        )
        first = self._append(state_repo, event_loop, task_id, user_id, "error")
        assert first is not None
        # The retry's output lands after the first terminal.
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="assistant",
                kind="assistant_text", content="the answer, on the second run",
                payload={}, prompt_request_id="turn-1", turn_seq=0,
            ),
        )

        self._append(state_repo, event_loop, task_id, user_id, "turn_complete")

        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        ordered = sorted(rows, key=lambda r: r.seq)
        assert ordered[-1].kind == "turn_complete", (
            "the turn's ending must be the last row of the turn"
        )
        assert ordered[-1].id == first.id, "superseded, not duplicated"
        assert len([r for r in rows if r.kind in ("turn_complete", "error")]) == 1

    def test_supersede_does_not_cross_a_newer_turn(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The move-to-tail is only safe while the tail still belongs to the
        turn being superseded.

        The verdict over an old turn can be argued out between producers AFTER
        a newer turn has already started (the user asked again while the old
        dispatch was still being retried). Moving the old turn's terminal to
        the transcript's tail then lands it inside the NEWER turn's rows — the
        chat reads as if the new turn ended with the old turn's error. The
        supersede must change the verdict in place, at the turn's original
        position.
        """
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-cross-turn@example.com",
        )
        first = self._append(state_repo, event_loop, task_id, user_id, "error")
        assert first is not None
        original_seq = first.seq
        # A newer turn starts and writes its rows past the old turn's terminal.
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="user",
                kind="user_message", content="trying again",
                payload={}, prompt_request_id="turn-2", turn_seq=-1,
            ),
        )
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="assistant",
                kind="assistant_text", content="turn-2 working",
                payload={}, prompt_request_id="turn-2", turn_seq=0,
            ),
        )

        # The old turn's producers finish arguing: a later, better verdict.
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system", kind="error",
                content="Next step: the task's VM is offline or restarting.",
                payload={}, prompt_request_id="turn-1", turn_seq=-1,
            ),
        )

        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        t1_terminals = [
            r for r in rows
            if r.prompt_request_id == "turn-1"
            and r.kind in ("turn_complete", "error")
        ]
        assert len(t1_terminals) == 1, "the old turn still ends exactly once"
        assert t1_terminals[0].id == first.id, "superseded, not duplicated"
        assert "Next step:" in (t1_terminals[0].content or ""), (
            "the verdict changed"
        )
        assert t1_terminals[0].seq == original_seq, (
            "the verdict stays at the turn's original position"
        )
        t2_seqs = [r.seq for r in rows if r.prompt_request_id == "turn-2"]
        assert t1_terminals[0].seq < min(t2_seqs), (
            "the old turn's terminal must not leap into the newer turn"
        )

    def test_a_later_failure_replaces_an_earlier_one(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Both are failures, but the later writer knows everything the earlier
        one did and more — the gateway saw a transport fact, the orchestrator
        gave up after exhausting its retries and can say what to do next."""
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-later-error@example.com",
        )
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system", kind="error",
                content="The agent disconnected before finishing this turn.",
                payload={}, prompt_request_id="turn-1", turn_seq=-1,
            ),
        )
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system", kind="error",
                content="Next step: the task's VM is offline or restarting.",
                payload={}, prompt_request_id="turn-1", turn_seq=-1,
            ),
        )

        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        errors = [r for r in rows if r.kind == "error"]
        assert len(errors) == 1
        assert "Next step:" in (errors[0].content or "")

    def test_a_completion_is_never_undone_by_a_late_failure(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The other direction stays as it was: nothing outranks evidence that
        the work finished. Only the agent can produce a completion, and a
        watchdog firing afterwards is stale by definition."""
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-no-undo@example.com",
        )
        self._append(state_repo, event_loop, task_id, user_id, "turn_complete")
        self._append(state_repo, event_loop, task_id, user_id, "error")
        self._append(state_repo, event_loop, task_id, user_id, "error")

        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        terminals = [r for r in rows if r.kind in ("turn_complete", "error")]
        assert len(terminals) == 1
        assert terminals[0].kind == "turn_complete"

    def test_a_different_turn_still_gets_its_own_terminal(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="terminal-per-turn@example.com",
        )
        self._append(state_repo, event_loop, task_id, user_id, "turn_complete")
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system",
                kind="turn_complete", payload={},
                prompt_request_id="turn-2", turn_seq=-1,
            ),
        )
        rows = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        ).messages
        assert len([r for r in rows if r.kind == "turn_complete"]) == 2


class TestTranscriptReadShapesPostgres:
    """The three read shapes of a task transcript, against real Postgres.

    These exist because of 2026-08-21, when a task with 684 persisted rows
    rendered 500 of them and said nothing about the rest — so the messages
    that would have shown the task had gone off the rails were the exact ones
    the window cut. Reading a long transcript has to be possible, and a poll
    has to see edits, not just appends.
    """

    def _make_task(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        *,
        email: str,
    ) -> tuple[str, str]:
        user = event_loop.run_until_complete(
            state_repo.create_user(
                email=email, name="Transcript User", password_hash="x",
            ),
        )
        project = event_loop.run_until_complete(
            state_repo.create_project(
                owner_id=user.id, name="transcript-proj", languages=["python"],
            ),
        )
        task = event_loop.run_until_complete(
            state_repo.create_task(
                user_id=user.id, project_id=project.id, vm_id=None,
                branch="main", backend_config={},
            ),
        )
        return task.id, user.id

    def _fill(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        task_id: str,
        user_id: str,
        count: int,
        *,
        prid: str = "turn-1",
    ) -> None:
        for i in range(count):
            event_loop.run_until_complete(
                state_repo.append_chat_message(
                    task_id=task_id, user_id=user_id, role="assistant",
                    kind="tool_start", content=f"row {i}",
                    payload={"i": i}, prompt_request_id=prid, turn_seq=-1,
                ),
            )

    def test_paging_back_reconstructs_the_whole_transcript(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Tail plus pages back == every row, once, in order.

        Gaps and repeats are the two ways pagination lies, and both are
        invisible in a single page. Walking the whole way to seq=1 is the only
        assertion that catches either.
        """
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="transcript-paging@example.com",
        )
        total = 37
        self._fill(state_repo, event_loop, task_id, user_id, total)

        page = event_loop.run_until_complete(
            state_repo.list_chat_messages(
                task_id=task_id, user_id=user_id, limit=10,
            ),
        )
        assert page.total_count == total
        assert page.has_more_before is True
        collected = list(page.messages)
        while page.has_more_before:
            page = event_loop.run_until_complete(
                state_repo.list_chat_messages(
                    task_id=task_id, user_id=user_id, limit=10,
                    before_seq=page.oldest_seq,
                ),
            )
            collected = list(page.messages) + collected
        seqs = [r.seq for r in collected]
        assert seqs == sorted(seqs), "pages must splice in order"
        assert len(seqs) == len(set(seqs)) == total, "no gaps, no repeats"
        assert seqs[0] == 1, "paging back reaches the first row of the task"

    def test_delta_carries_a_row_edited_in_place(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The whole reason ``change_seq`` exists.

        A superseded terminal is REWRITTEN, not re-inserted. A poller holding
        a seq cursor would sit past that row forever and keep rendering the
        verdict it already had.
        """
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="transcript-delta@example.com",
        )
        # A turn that ends badly, then a NEWER turn — which is what forces the
        # supersede to edit in place rather than move the row to the tail.
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system", kind="error",
                payload={"code": "agent_disconnected"},
                prompt_request_id="turn-1", turn_seq=-1,
            ),
        )
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="user",
                kind="user_message", content="asking again",
                prompt_request_id="turn-2", turn_seq=0,
            ),
        )
        settled = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        )
        cursor = settled.latest_change_seq
        idle = event_loop.run_until_complete(
            state_repo.list_chat_messages(
                task_id=task_id, user_id=user_id, since_change_seq=cursor,
            ),
        )
        assert idle.messages == [], "an idle poll must cost nothing"
        assert idle.latest_change_seq == cursor, (
            "an empty delta still has to hand back a usable cursor"
        )

        # The agent finished after all — a completion outranks the failure.
        superseded = event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="system",
                kind="turn_complete", payload={"cost_usd": 0.1},
                prompt_request_id="turn-1", turn_seq=-1,
            ),
        )
        assert superseded is not None

        delta = event_loop.run_until_complete(
            state_repo.list_chat_messages(
                task_id=task_id, user_id=user_id, since_change_seq=cursor,
            ),
        )
        assert [r.id for r in delta.messages] == [superseded.id], (
            "the in-place edit is exactly what the delta must carry"
        )
        assert delta.messages[0].kind == "turn_complete"
        assert delta.has_more_before is False, (
            "a delta says nothing about the head of the transcript"
        )
        # And merging by id leaves ONE copy — the trap a seq cursor falls into
        # when a superseded row moves.
        whole = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        )
        merged = {r.id: r for r in whole.messages}
        for r in delta.messages:
            merged[r.id] = r
        assert len([r for r in merged.values() if r.prompt_request_id == "turn-1"]) == 1

    def test_change_seq_is_monotonic_per_task(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="transcript-monotonic@example.com",
        )
        self._fill(state_repo, event_loop, task_id, user_id, 5)
        page = event_loop.run_until_complete(
            state_repo.list_chat_messages(task_id=task_id, user_id=user_id),
        )
        changes = [r.change_seq for r in page.messages]
        assert changes == sorted(changes)
        assert len(set(changes)) == len(changes), "revisions are distinct"
        assert page.latest_change_seq == max(changes)

    def test_targeted_reads_find_a_card_past_the_tail_window(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A question buried under 2000+ rows is still findable.

        This is the threshold the smoke deliberately does not pay for: both
        api-gateway lookups used to read a window (500 rows, and 2000) and
        search it, so a card older than that simply stopped existing and a
        person's answer went nowhere behind a 200.
        """
        task_id, user_id = self._make_task(
            state_repo, event_loop, email="transcript-deep-card@example.com",
        )
        event_loop.run_until_complete(
            state_repo.append_chat_message(
                task_id=task_id, user_id=user_id, role="assistant",
                kind="question_raised", content="which field?",
                payload={"question_id": "q-deep"},
                prompt_request_id="turn-q", turn_seq=-1,
            ),
        )
        # Past BOTH old windows.
        self._fill(state_repo, event_loop, task_id, user_id, 2100, prid="turn-noise")

        found = event_loop.run_until_complete(
            state_repo.find_chat_rows_by_question(
                task_id=task_id, user_id=user_id, question_id="q-deep",
            ),
        )
        assert [r.kind for r in found] == ["question_raised"]
        assert found[0].prompt_request_id == "turn-q"

        turn = event_loop.run_until_complete(
            state_repo.get_turn_chat_rows(
                task_id=task_id, user_id=user_id, prompt_request_id="turn-q",
            ),
        )
        assert [r.kind for r in turn] == ["question_raised"], (
            "the turn's rows come back whole, regardless of what followed"
        )


class TestUpdateProjectSettingsPostgres:
    """Repo-level JSONB top-level merge for project settings (ADR-035, T8.2.d.2.a)."""

    def test_merge_preserves_sibling_sections(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="settings-proj", languages=["python"]),
        )
        # Seed one section.
        event_loop.run_until_complete(
            state_repo.update_project_settings(
                project.id, {"precommit": {"lint_command": "make lint"}},
            ),
        )
        # Add a sibling section — must NOT clobber precommit.
        merged = event_loop.run_until_complete(
            state_repo.update_project_settings(
                project.id, {"other": {"flag": True}},
            ),
        )
        assert merged is not None
        assert merged.settings == {
            "precommit": {"lint_command": "make lint"},
            "other": {"flag": True},
        }

    def test_top_level_key_replaced_wholesale(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop, default_owner: str,
    ) -> None:
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="settings-proj-2", languages=["python"]),
        )
        event_loop.run_until_complete(
            state_repo.update_project_settings(
                project.id, {"precommit": {"lint_command": "a", "test_command": "b"}},
            ),
        )
        # Re-sending the section replaces it wholesale (shallow merge).
        merged = event_loop.run_until_complete(
            state_repo.update_project_settings(
                project.id, {"precommit": {"lint_command": "c"}},
            ),
        )
        assert merged is not None
        assert merged.settings == {"precommit": {"lint_command": "c"}}

    def test_missing_project_returns_none(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        result = event_loop.run_until_complete(
            state_repo.update_project_settings(
                "00000000-0000-0000-0000-000000000000", {"x": 1},
            ),
        )
        assert result is None


@pytest.mark.integration
class TestKnowledgeSeedEligibility:
    """Which repositories still owe a knowledge seed (AM-11.3, audit AF-3).

    This JOIN is the whole reason the sweep can exist. The alternative — starting the seed
    from each route that can give a project a forge repository — is the hand-maintained
    registry this codebase has been bitten by four times, and the route added next month
    would silently not seed.

    So the answer has to be derived from state that already exists, and it has to separate
    three cases a boolean column cannot: never attempted, attempted and failed recently,
    and covered.
    """

    def _project_with_repo(
        self,
        state_repo: StateRepository,
        loop: asyncio.AbstractEventLoop,
        owner: str,
        *,
        name: str,
        provider: str = "gitlab",
        provider_repo_id: str = "42",
    ) -> tuple[str, str]:
        project = loop.run_until_complete(
            state_repo.create_project(owner_id=owner, name=name, languages=["python"]),
        )
        repo = loop.run_until_complete(
            state_repo.add_repository(
                project_id=project.id,
                name="api",
                provider=provider,
                canonical_url=f"https://forge.test/{name}.git",
                provider_repo_id=provider_repo_id,
                default_branch="main",
            ),
        )
        assert repo is not None, "the fixture could not create its repository"
        return project.id, repo.id

    def _record(
        self,
        state_repo: StateRepository,
        loop: asyncio.AbstractEventLoop,
        project_id: str,
        repository_id: str,
        *,
        status: str,
        started_at: datetime | None = None,
    ) -> None:
        loop.run_until_complete(
            state_repo.record_knowledge_seed_run(
                project_id=project_id,
                repository_id=repository_id,
                provider="gitlab",
                provider_repo_id="42",
                status=status,
                captured=1 if status == "succeeded" else 0,
                already_captured=0,
                failed_units=0,
                # `None` for the failed row on purpose: a run that never reached the forge
                # cannot say whether the cap cut its history short, and the column exists to
                # keep that third state from collapsing into "nothing was left out".
                history_truncated=False if status == "succeeded" else None,
                reason="" if status == "succeeded" else "forge unreachable",
                triggered_by="sweep",
                started_at=started_at,
                finished_at=started_at,
            ),
        )

    def test_a_never_seeded_forge_repository_is_eligible(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        _pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="never-seeded",
        )
        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        assert repo_id in [r.id for r, _owner in rows]

    def test_a_successfully_seeded_repository_drops_out(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """Otherwise a settled deployment re-walks every forge every hour, forever."""
        pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="already-seeded",
        )
        self._record(state_repo, event_loop, pid, repo_id, status="succeeded")

        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        assert repo_id not in [r.id for r, _owner in rows]

    def test_a_recent_failure_is_left_alone(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """A forge that is down stays down; re-walking it every fire helps nobody."""
        pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="failed-just-now",
        )
        self._record(state_repo, event_loop, pid, repo_id, status="failed")

        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        assert repo_id not in [r.id for r, _owner in rows]

    def test_an_old_failure_becomes_eligible_again(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """The control case for the one above — without it, a failure is permanent.

        A credential fixed this morning has to take effect without anyone pressing anything.
        """
        pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="failed-long-ago",
        )
        self._record(
            state_repo, event_loop, pid, repo_id, status="failed",
            started_at=datetime.now(UTC) - timedelta(hours=48),
        )

        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        assert repo_id in [r.id for r, _owner in rows]

    def test_a_local_repository_is_eligible_because_its_history_is_its_commits(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """This assertion is the INVERSE of what it was, and the reason is the change.

        It used to read "there is no merge-request history to read on a local-provider
        repository", which was true of the only listing that existed. The seed can now read a
        repository's commits, so the premise is gone rather than the rule being relaxed.

        Sixteen rows on the live install carry `provider='local'`, and not one of them has
        ever entered a sweep.
        """
        _pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="local-only",
            provider="local", provider_repo_id="",
        )
        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        assert repo_id in [r.id for r, _owner in rows]

    def test_a_forge_row_with_no_forge_id_is_eligible_too(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """The input that separates "the filter is gone" from "local was special-cased".

        A `gitlab` row with an empty `provider_repo_id` cannot be asked for merge requests
        and CAN be walked by commits, so it is the one shape on which "admit every provider"
        and "admit local beside the forges" give different answers. Without it the two
        implementations are indistinguishable here, and the narrower one leaves a repository
        that is never seeded with nothing anywhere saying why.
        """
        _pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="forge-without-an-id",
            provider="gitlab", provider_repo_id="",
        )
        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        assert repo_id in [r.id for r, _owner in rows]

    def test_the_explicit_re_run_sees_a_seeded_repository(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """Seeding is idempotent, so answering a human "already done" refuses nothing."""
        pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="re-run-me",
        )
        self._record(state_repo, event_loop, pid, repo_id, status="succeeded")

        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(
                retry_after_hours=24, project_id=pid, include_seeded=True,
            ),
        )
        assert repo_id in [r.id for r, _owner in rows]

    def test_the_owner_travels_with_the_repository(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """Merge requests are listed under the project OWNER's forge token (ADR-024 §3)."""
        _pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="owned",
        )
        rows = event_loop.run_until_complete(
            state_repo.list_repositories_to_seed(retry_after_hours=24),
        )
        owners = {r.id: owner for r, owner in rows}
        assert owners[repo_id] == default_owner

    def test_the_journal_reads_back_newest_first(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        pid, repo_id = self._project_with_repo(
            state_repo, event_loop, default_owner, name="journalled",
        )
        self._record(
            state_repo, event_loop, pid, repo_id, status="failed",
            started_at=datetime.now(UTC) - timedelta(hours=2),
        )
        self._record(state_repo, event_loop, pid, repo_id, status="succeeded")

        runs = event_loop.run_until_complete(
            state_repo.list_knowledge_seed_runs(pid, 10, 0),
        )
        assert [r.status for r in runs] == ["succeeded", "failed"], (
            "an append-only journal must keep BOTH attempts, newest first"
        )


@pytest.mark.integration
class TestBranchSyncJournalReaderPostgres:
    """The install-wide sweep journal, against real SQL (audit AF-340).

    A fake repository cannot see any of this: ``jsonb_array_length`` and the aggregate
    ``FILTER`` clause are Postgres, the join is Postgres, and "which rows count as failed"
    is decided in SQL. This is the same reason the ``vm_resource_sample`` suite runs against
    a real engine — SQLite would accept statements Postgres refuses, and vice versa.
    """

    def _seed(
        self,
        state_repo: StateRepository,
        loop: asyncio.AbstractEventLoop,
        owner: str,
    ) -> tuple[str, str, str, str]:
        co_a, co_b = str(uuid.uuid4()), str(uuid.uuid4())
        proj_a = loop.run_until_complete(
            state_repo.create_project(
                owner_id=owner, name="sweep-a", company_id=co_a,
            ),
        )
        proj_b = loop.run_until_complete(
            state_repo.create_project(
                owner_id=owner, name="sweep-b", company_id=co_b,
            ),
        )
        base = datetime(2026, 8, 27, 6, 0, tzinfo=UTC)
        for idx, (project, errors) in enumerate(
            [
                (proj_a, []),
                (proj_a, ["repo r1: connection refused"]),
                (proj_b, []),
            ],
        ):
            loop.run_until_complete(
                state_repo.record_branch_sync_run(
                    project_id=project.id,
                    trigger="sweep",
                    repos_synced=1,
                    branches_upserted=2,
                    edges_written=2,
                    marked_deleted=0,
                    # Required rather than defaulted: a caller that did not MEASURE
                    # convergence must not be able to record it as true.
                    branches_pending=0,
                    converged=True,
                    overlays_ordered=1,
                    overlays_rebuilt=1,
                    nothing_to_sweep=False,
                    overlays_deferred=0,
                    overlays_dormant=0,
                    overlays_inactive=0,
                    refused=[],
                    errors=errors,
                    started_at=base + timedelta(minutes=idx),
                    finished_at=base + timedelta(minutes=idx, seconds=30),
                ),
            )
        return co_a, co_b, proj_a.id, proj_b.id

    def test_the_company_lens_is_a_real_where_clause(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        co_a, co_b, _, _ = self._seed(state_repo, event_loop, default_owner)

        rows_a, total_a, examined_a = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=co_a, project_id="", only_failed=False, limit=50, offset=0,
            ),
        )
        rows_b, total_b, _ = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=co_b, project_id="", only_failed=False, limit=50, offset=0,
            ),
        )
        rows_all, total_all, _ = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=None, project_id="", only_failed=False, limit=50, offset=0,
            ),
        )

        assert (total_a, total_b, total_all) == (2, 1, 3)
        assert examined_a == 2
        # The join carries the name — without it an install-wide list is UUIDs.
        assert {name for _, name in rows_a} == {"sweep-a"}
        assert {name for _, name in rows_b} == {"sweep-b"}
        assert len(rows_all) == 3

    def test_a_refusal_counts_as_a_failure(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """The discriminating row: a refusal and NO error line.

        Found by looking at the deployed screen, not by a test. The renderer called such a
        pass failing — the graph declined the write, so that repository's branches are not in
        the graph — while this filter counted only ``errors``. Measured live 2026-08-27: two
        passes carried a refusal and no error, showed as failing on the page, and vanished
        under the page's own "failing only" filter. One question, one definition.
        """
        co = str(uuid.uuid4())
        project = event_loop.run_until_complete(
            state_repo.create_project(owner_id=default_owner, name="ref", company_id=co),
        )
        event_loop.run_until_complete(
            state_repo.record_branch_sync_run(
                project_id=project.id,
                trigger="sweep",
                repos_synced=1,
                branches_upserted=0,
                edges_written=0,
                marked_deleted=0,
                # Required rather than defaulted: a caller that did not MEASURE
                # convergence must not be able to record it as true.
                branches_pending=0,
                converged=True,
                overlays_ordered=0,
                overlays_rebuilt=0,
                nothing_to_sweep=False,
                overlays_deferred=0,
                overlays_dormant=0,
                overlays_inactive=0,
                refused=["repo x: empty branch report while the graph knows 154 branches"],
                errors=[],
                started_at=datetime(2026, 8, 27, 1, 0, tzinfo=UTC),
                finished_at=datetime(2026, 8, 27, 1, 0, 30, tzinfo=UTC),
            ),
        )

        rows, total, examined = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=co, project_id="", only_failed=True, limit=50, offset=0,
            ),
        )
        assert (total, examined) == (1, 1)
        assert [r.refused for r, _ in rows] == [
            ["repo x: empty branch report while the graph knows 154 branches"],
        ]

    def test_only_failed_selects_by_error_lines_and_keeps_the_denominator(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        _, _, _, _ = self._seed(state_repo, event_loop, default_owner)

        failed, total, examined = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=None, project_id="", only_failed=True, limit=50, offset=0,
            ),
        )

        assert total == 1
        # The number the whole field exists for: one failure out of three passes, not "1".
        assert examined == 3
        assert [run.errors for run, _ in failed] == [["repo r1: connection refused"]]

    def test_a_clean_install_answers_zero_of_three_rather_than_zero(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        """The control that makes the previous number readable.

        Delete nothing, ask a company whose rows are all clean: the page is empty and the
        denominator is not, which is exactly what separates "nothing is broken" from
        "nothing has ever been swept".
        """
        _, co_b, _, _ = self._seed(state_repo, event_loop, default_owner)

        rows, total, examined = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=co_b, project_id="", only_failed=True, limit=50, offset=0,
            ),
        )
        assert (rows, total, examined) == ([], 0, 1)

        never_swept, n_total, n_examined = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=str(uuid.uuid4()),
                project_id="",
                only_failed=True,
                limit=50,
                offset=0,
            ),
        )
        assert (never_swept, n_total, n_examined) == ([], 0, 0)

    def test_newest_first_and_the_page_window_holds(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        self._seed(state_repo, event_loop, default_owner)

        first, _, _ = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=None, project_id="", only_failed=False, limit=1, offset=0,
            ),
        )
        second, _, _ = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=None, project_id="", only_failed=False, limit=1, offset=1,
            ),
        )

        assert len(first) == len(second) == 1
        assert first[0][0].started_at > second[0][0].started_at

    def test_one_project_narrows_inside_the_lens(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
        default_owner: str,
    ) -> None:
        co_a, _, proj_a, _ = self._seed(state_repo, event_loop, default_owner)

        rows, total, examined = event_loop.run_until_complete(
            state_repo.list_branch_sync_runs(
                company_id=co_a,
                project_id=proj_a,
                only_failed=False,
                limit=50,
                offset=0,
            ),
        )
        assert total == examined == 2
        assert {run.project_id for run, _ in rows} == {proj_a}
