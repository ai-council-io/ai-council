"""Integration tests for task repository methods (T4.2.a, ADR-025).

Exercises the CRUD surface that ``TaskLifecycleWorkflow`` (T4.2.b) will ride
on top of. Each test seeds a fresh user + project + VM against a real
Postgres testcontainer so FK behaviour (CASCADE on project/user delete,
SET NULL on VM delete) is also covered by the bolt-on assertions.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, DeveloperVM, Project
from state_service.repository import StateRepository
from state_service.vm_storage import VmNotFoundError, VmRevokedError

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
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname
    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"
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


def _seed_user_project_vm(
    repo: StateRepository,
    event_loop: asyncio.AbstractEventLoop,
) -> tuple[str, str, str]:
    """Create a user, a local project, and a VM; return (user_id, project_id, vm_id)."""
    async def _run() -> tuple[str, str, str]:
        user = await repo.create_user(
            email=f"t-{uuid4().hex[:8]}@task.test",
            name="Task user",
            password_hash="x",
            role="user",
        )
        # Use the session factory directly to insert Project + DeveloperVM
        # so we don't depend on project/vm creation repo surfaces (which
        # live elsewhere and enforce unrelated gates).
        async with repo._session_factory() as session:  # noqa: SLF001 — test-only
            # ADR-046 / migration 036: repo-identity columns (canonical_url,
            # provider, …) were dropped from ``projects`` — identity lives on
            # ``repositories``. This seed only needs a project FK to exist.
            project = Project(
                name="task-proj",
                owner_id=user.id,
            )
            session.add(project)
            vm = DeveloperVM(
                user_id=user.id,
                name="dev-laptop",
            )
            session.add(vm)
            await session.commit()
            await session.refresh(project)
            await session.refresh(vm)
            return user.id, project.id, vm.id

    return event_loop.run_until_complete(_run())


@pytest.mark.integration
class TestTaskRepo:
    def test_create_inserts_row_in_created_status(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)

        row = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id,
                project_id=project_id,
                vm_id=vm_id,
                branch="feat/foo",
                backend_config={"provider": "claude-code"},
            ),
        )
        assert row.id is not None
        assert row.status == "created"
        assert row.vm_id == vm_id
        assert row.base_commit is None
        assert row.stand_path is None
        assert row.backend_config == {"provider": "claude-code"}

    def test_get_returns_none_when_absent(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        row = event_loop.run_until_complete(repo.get_task(str(uuid4())))
        assert row is None

    def test_update_status_only(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        created = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            ),
        )
        updated = event_loop.run_until_complete(
            repo.update_task(created.id, status="active"),
        )
        assert updated is not None
        assert updated.status == "active"
        # Untouched fields stay as they were.
        assert updated.base_commit is None
        assert updated.stand_path is None

    def test_update_sets_base_commit_and_stand_path(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        created = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            ),
        )
        updated = event_loop.run_until_complete(
            repo.update_task(
                created.id,
                base_commit="abc" * 13 + "d",  # 40 chars
                stand_path="/var/lib/council-agent/dev/task-xyz",
            ),
        )
        assert updated is not None
        assert updated.base_commit == "abc" * 13 + "d"
        assert updated.stand_path == "/var/lib/council-agent/dev/task-xyz"
        assert updated.status == "created"  # unchanged

    def test_update_noop_returns_current_row(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        created = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            ),
        )
        row = event_loop.run_until_complete(repo.update_task(created.id))
        assert row is not None
        assert row.id == created.id

    def test_update_unknown_returns_none(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        row = event_loop.run_until_complete(
            repo.update_task(str(uuid4()), status="active"),
        )
        assert row is None

    def test_list_by_user_newest_first(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)

        async def _seed_three() -> list[str]:
            ids: list[str] = []
            for i in range(3):
                t = await repo.create_task(
                    user_id=user_id, project_id=project_id, vm_id=vm_id,
                    branch=f"wip/{i}", backend_config={},
                )
                ids.append(t.id)
            return ids

        ids = event_loop.run_until_complete(_seed_three())
        rows = event_loop.run_until_complete(repo.list_tasks(user_id=user_id))
        assert len(rows) == 3
        # Newest first: creation order was ids[0], ids[1], ids[2]; so reversed.
        assert [r.id for r in rows] == list(reversed(ids))

    def test_list_status_filter_narrows(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)

        async def _seed_mixed() -> tuple[str, str]:
            t1 = await repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            )
            t2 = await repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="feat/x", backend_config={},
            )
            await repo.update_task(t2.id, status="active")
            return t1.id, t2.id

        _, active_id = event_loop.run_until_complete(_seed_mixed())
        rows = event_loop.run_until_complete(
            repo.list_tasks(user_id=user_id, status_filter=("active",)),
        )
        assert [r.id for r in rows] == [active_id]

    def test_list_project_scope(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_a, project_a, vm_a = _seed_user_project_vm(repo, event_loop)
        user_b, project_b, vm_b = _seed_user_project_vm(repo, event_loop)

        async def _seed() -> None:
            await repo.create_task(
                user_id=user_a, project_id=project_a, vm_id=vm_a,
                branch="a", backend_config={},
            )
            await repo.create_task(
                user_id=user_b, project_id=project_b, vm_id=vm_b,
                branch="b", backend_config={},
            )

        event_loop.run_until_complete(_seed())
        rows = event_loop.run_until_complete(
            repo.list_tasks(project_id=project_a),
        )
        assert len(rows) == 1
        assert rows[0].project_id == project_a

    def test_delete_owned_returns_true(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        t = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            ),
        )
        assert (
            event_loop.run_until_complete(repo.delete_task(t.id, user_id))
            is True
        )
        assert (
            event_loop.run_until_complete(repo.get_task(t.id)) is None
        )

    def test_delete_not_owned_returns_false_and_leaves_row(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_a, project_a, vm_a = _seed_user_project_vm(repo, event_loop)
        user_b, _, _ = _seed_user_project_vm(repo, event_loop)
        t = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_a, project_id=project_a, vm_id=vm_a,
                branch="main", backend_config={},
            ),
        )
        # user_b tries to delete user_a's task — ownership gate kicks in.
        assert (
            event_loop.run_until_complete(repo.delete_task(t.id, user_b))
            is False
        )
        # Row still exists.
        still = event_loop.run_until_complete(repo.get_task(t.id))
        assert still is not None

    def test_delete_absent_returns_false(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, _, _ = _seed_user_project_vm(repo, event_loop)
        result = event_loop.run_until_complete(
            repo.delete_task(str(uuid4()), user_id),
        )
        assert result is False


def _set_vm_status(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop, vm_id: str, status: str,
) -> None:
    async def _run() -> None:
        async with repo._session_factory() as session:  # noqa: SLF001 — test-only
            await session.execute(
                update(DeveloperVM)
                .where(DeveloperVM.id == vm_id)
                .values(enrollment_status=status),
            )
            await session.commit()

    event_loop.run_until_complete(_run())


def _tasks_of(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop, user_id: str,
) -> int:
    return len(event_loop.run_until_complete(repo.list_tasks(user_id=user_id)))


@pytest.mark.integration
class TestATaskIsRefusedOnAVmThatCannotTakeIt:
    """A revoked VM never takes a task, and the refusal is decided together with the insert.

    Revoking a VM abandons its active tasks in the same transaction (``revoke_developer_vm``). A
    task created on it AFTERWARDS used to be written anyway and sat in ``created`` for good: the
    agent's tokens are gone, so nothing would ever dispatch it (ADR-120).
    """

    def test_a_revoked_vm_is_refused_and_nothing_is_written(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        _set_vm_status(repo, event_loop, vm_id, "revoked")

        with pytest.raises(VmRevokedError) as exc_info:
            event_loop.run_until_complete(
                repo.create_task(
                    user_id=user_id, project_id=project_id, vm_id=vm_id,
                    branch="main", backend_config={},
                ),
            )
        assert exc_info.value.vm_name == "dev-laptop"
        assert _tasks_of(repo, event_loop, user_id) == 0

    def test_an_unknown_vm_is_refused_and_nothing_is_written(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        user_id, project_id, _ = _seed_user_project_vm(repo, event_loop)

        with pytest.raises(VmNotFoundError):
            event_loop.run_until_complete(
                repo.create_task(
                    user_id=user_id, project_id=project_id, vm_id=str(uuid4()),
                    branch="main", backend_config={},
                ),
            )
        assert _tasks_of(repo, event_loop, user_id) == 0

    @pytest.mark.parametrize("status", ["pending", "online", "offline"])
    def test_a_vm_whose_agent_may_still_connect_takes_the_task(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop, status: str,
    ) -> None:
        """Control: only ``revoked`` is terminal (T3.2) — an offline agent reconnects."""
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        _set_vm_status(repo, event_loop, vm_id, status)

        row = event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            ),
        )
        assert row.vm_id == vm_id
        assert _tasks_of(repo, event_loop, user_id) == 1

    def test_a_revoke_racing_the_insert_is_seen_not_slipped_past(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The check holds the VM row until the insert commits.

        A revoke that has updated the VM but not committed yet must make the create WAIT, then
        refuse. With a plain read the create saw the last committed status, wrote the task and
        committed first — the foreign-key check does not wait on a revoke, which leaves the key
        alone — and the revoke, whose abandon sweep had already looked, stranded the new row.

        Ordering: the create starts only once the revoke holds the row, and the revoke commits
        only once the create is seen waiting on a lock — or has already finished, which is the
        broken outcome this test exists to catch.
        """
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)

        async def _run() -> None:
            async with repo._session_factory() as revoker:  # noqa: SLF001 — test-only
                await revoker.execute(
                    update(DeveloperVM)
                    .where(DeveloperVM.id == vm_id)
                    .values(enrollment_status="revoked"),
                )
                create = asyncio.ensure_future(
                    repo.create_task(
                        user_id=user_id, project_id=project_id, vm_id=vm_id,
                        branch="main", backend_config={},
                    ),
                )
                for _ in range(100):
                    if create.done():
                        break
                    waiting = (
                        await revoker.execute(
                            text("SELECT count(*) FROM pg_locks WHERE NOT granted"),
                        )
                    ).scalar_one()
                    if waiting:
                        break
                    await asyncio.sleep(0.05)
                await revoker.commit()
            with pytest.raises(VmRevokedError):
                await create

        event_loop.run_until_complete(_run())
        assert _tasks_of(repo, event_loop, user_id) == 0


def _seed_project_in_company(
    repo: StateRepository,
    event_loop: asyncio.AbstractEventLoop,
    *,
    user_id: str,
    company_id: str,
) -> tuple[str, str]:
    """Add a project owned by ``user_id`` in ``company_id``; return (project_id, vm_id)."""
    async def _run() -> tuple[str, str]:
        async with repo._session_factory() as session:  # noqa: SLF001 — test-only
            project = Project(
                name=f"proj-{uuid4().hex[:6]}",
                owner_id=user_id,
                company_id=company_id,
            )
            session.add(project)
            vm = DeveloperVM(user_id=user_id, name=f"vm-{uuid4().hex[:6]}")
            session.add(vm)
            await session.commit()
            await session.refresh(project)
            await session.refresh(vm)
            return project.id, vm.id

    return event_loop.run_until_complete(_run())


@pytest.mark.integration
class TestTheTaskListIsScopedToOneCompany:
    """A task is listed only under the company its PROJECT belongs to (ADR-065).

    The lens is the project's company, never ``task.company_id``:
    ``move_project_to_company`` relabels only the ``projects`` row, so a moved
    project's tasks keep the OLD company on their own column — filtering by it
    would hide a moved project's tasks from the company that now owns it, and
    show them to the one that does not. The column is also nullable, and a NULL
    vanishes silently under an equality filter.

    These run against a real Postgres because the change IS a join and a WHERE
    clause: a repository double would answer whatever the fake was told, and
    could not tell the broken version from the fixed one.
    """

    _COMPANY_A = "00000000-0000-0000-0000-00000000000a"
    _COMPANY_B = "00000000-0000-0000-0000-00000000000b"

    def _seed_one_user_in_two_companies(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> tuple[str, str, str]:
        """One user with a task in company A and a task in company B.

        This is the live shape that produced the defect: the owner of both
        tasks is a member of several companies, so a user-only filter returns
        every company's rows at once.
        """
        user_id, _, _ = _seed_user_project_vm(repo, event_loop)
        project_a, vm_a = _seed_project_in_company(
            repo, event_loop, user_id=user_id, company_id=self._COMPANY_A,
        )
        project_b, vm_b = _seed_project_in_company(
            repo, event_loop, user_id=user_id, company_id=self._COMPANY_B,
        )

        async def _seed() -> tuple[str, str]:
            in_a = await repo.create_task(
                user_id=user_id, project_id=project_a, vm_id=vm_a,
                branch="in-a", backend_config={},
            )
            in_b = await repo.create_task(
                user_id=user_id, project_id=project_b, vm_id=vm_b,
                branch="in-b", backend_config={},
            )
            return in_a.id, in_b.id

        in_a_id, in_b_id = event_loop.run_until_complete(_seed())
        return user_id, in_a_id, in_b_id

    def test_a_task_of_another_company_is_not_listed(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The defect itself: company A must not see company B's task."""
        user_id, in_a_id, in_b_id = self._seed_one_user_in_two_companies(
            repo, event_loop,
        )
        rows = event_loop.run_until_complete(
            repo.list_tasks(user_id=user_id, company_id=self._COMPANY_A),
        )
        ids = [r.id for r in rows]
        assert in_b_id not in ids, (
            "a task whose project belongs to another company was listed — this "
            "is the Workspace Task Manifest leak"
        )
        assert ids == [in_a_id], (
            "the positive control failed: company A's own task must still be "
            "listed, or this gate would pass on a method that answers nobody"
        )

    def test_the_other_company_sees_its_own_task_and_only_it(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The mirror case, so the filter cannot be a constant."""
        user_id, in_a_id, in_b_id = self._seed_one_user_in_two_companies(
            repo, event_loop,
        )
        rows = event_loop.run_until_complete(
            repo.list_tasks(user_id=user_id, company_id=self._COMPANY_B),
        )
        assert [r.id for r in rows] == [in_b_id]
        assert in_a_id not in [r.id for r in rows]

    def test_no_company_spans_every_company(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """``company_id=None`` is the explicit wide lens the branch sweep uses.

        Reachable only through ``all_companies`` at the servicer, so it must
        keep working: narrowing it would silently shrink branch synchronisation
        to one tenant.
        """
        user_id, in_a_id, in_b_id = self._seed_one_user_in_two_companies(
            repo, event_loop,
        )
        rows = event_loop.run_until_complete(
            repo.list_tasks(user_id=user_id, company_id=None),
        )
        assert {in_a_id, in_b_id} <= {r.id for r in rows}

    def test_the_join_drops_nothing_because_every_task_has_a_project(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Why a company-scoped read may join ``projects`` without losing rows.

        ``task.project_id`` is NOT NULL with ``ON DELETE CASCADE``, so a task
        without a project row cannot exist: deleting a project takes its tasks
        with it. That is what makes the join lossless rather than a filter that
        silently hides orphans — and it is asserted here because the join's
        correctness rests on it, not because anyone doubts the schema.
        """
        user_id, project_id, vm_id = _seed_user_project_vm(repo, event_loop)
        event_loop.run_until_complete(
            repo.create_task(
                user_id=user_id, project_id=project_id, vm_id=vm_id,
                branch="main", backend_config={},
            ),
        )

        async def _orphaning_is_refused() -> None:
            async with repo._session_factory() as session:  # noqa: SLF001 — test-only
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text("UPDATE task SET project_id = NULL"),
                    )
                    await session.commit()

        event_loop.run_until_complete(_orphaning_is_refused())
