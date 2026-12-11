"""A row owned by a project or a VM carries THAT owner's company, and state-service writes it.

Measured on the stand 2026-09-21: no writer of these rows set ``company_id`` at all, and
state-service stamped the DEFAULT company on every empty row at each start
(``backfill_company_id``). 607 audit rows, 962 analysis jobs and 872 chat messages of projects in
another company were filed under Default Company. Nothing reads these tables by company yet, so
nothing showed it — and no test existed that could.

The rule pinned here:

* the company of a child row is its owner's company AT THE MOMENT OF WRITING — the project for
  audit rows, analysis jobs, tasks, conversations and messages; the VM for its token and for the
  audit rows about it;
* the caller does not supply it, so it cannot supply a wrong one;
* a project moved to another company keeps its past where it happened (the owner's decision);
* a row with no tenant owner — a platform setting, a user's own credential — carries none;
* the startup backfill no longer stamps children with the default company.

Every scenario puts the project in a company that is NOT the default, so the old behaviour —
NULL at insert, Default after the next restart — fails each assertion.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_shared import toolkit_status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

COMPANY_X = "11111111-1111-4111-8111-111111111111"
COMPANY_Y = "22222222-2222-4222-8222-222222222222"
DEFAULT_COMPANY = "00000000-0000-0000-0000-000000000001"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def store(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[StateRepository, async_sessionmaker[Any]], None, None]:
    """A repository on a real PostgreSQL, plus the session factory to read rows back raw.

    Rows are read back with SQL, not through the objects the repository returns: an attribute
    set in Python and never persisted would pass a test that reads the object.
    """
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:{postgres_container.password}"
        f"@{postgres_container.get_container_host_ip()}:{postgres_container.get_exposed_port(5432)}"
        f"/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    factory = event_loop.run_until_complete(_setup())
    yield StateRepository(factory), factory

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


async def _companies(factory: async_sessionmaker[Any], sql: str, **params: object) -> list[str | None]:
    async with factory() as session:
        rows = (await session.execute(text(sql), params)).all()
    return [None if row[0] is None else str(row[0]) for row in rows]


async def _audit_companies(
    factory: async_sessionmaker[Any], entity_id: str,
) -> list[str | None]:
    return await _companies(
        factory,
        "SELECT company_id FROM audit_log WHERE entity_id = :e ORDER BY id",
        e=entity_id,
    )


async def _owner_and_project(
    repo: StateRepository, *, company_id: str | None = COMPANY_X,
) -> tuple[str, str]:
    user = await repo.create_user(
        email=f"owner-{uuid.uuid4()}@test.local", name="Owner", password_hash="x", role="admin",
    )
    project = await repo.create_project(
        owner_id=user.id, name=f"p-{uuid.uuid4().hex[:8]}", languages=["python"],
        company_id=company_id,
    )
    return user.id, project.id


async def _vm(repo: StateRepository, user_id: str, company_id: str) -> str:
    vm, _jti, _expires = await repo.create_developer_vm_with_token(
        user_id=user_id, name=f"vm-{uuid.uuid4().hex[:6]}", scopes=["agent"],
        expires_at=datetime.now(UTC) + timedelta(days=1), company_id=company_id,
    )
    return vm.id


@pytest.mark.integration
class TestAChildRowTakesItsProjectsCompany:
    def test_an_analysis_job(self, store: tuple[StateRepository, Any], event_loop: Any) -> None:
        repo, factory = store

        async def run() -> list[str | None]:
            _user, project = await _owner_and_project(repo)
            job = await repo.create_job(project_id=project)
            return await _companies(
                factory, "SELECT company_id FROM analysis_jobs WHERE id = :i", i=job.id,
            )

        assert event_loop.run_until_complete(run()) == [COMPANY_X]

    def test_a_task_follows_its_project_not_the_vm_it_runs_on(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """The VM belongs to another company on purpose: the work is the project's tenant's."""
        repo, factory = store

        async def run() -> list[str | None]:
            user, project = await _owner_and_project(repo)
            vm = await _vm(repo, user, COMPANY_Y)
            task = await repo.create_task(
                user_id=user, project_id=project, vm_id=vm, branch="main", backend_config={},
            )
            return await _companies(
                factory, "SELECT company_id FROM task WHERE id = :i", i=task.id,
            )

        assert event_loop.run_until_complete(run()) == [COMPANY_X]

    def test_a_task_chat_message(self, store: tuple[StateRepository, Any], event_loop: Any) -> None:
        repo, factory = store

        async def run() -> list[str | None]:
            user, project = await _owner_and_project(repo)
            task = await repo.create_task(
                user_id=user, project_id=project, vm_id=None, branch="main", backend_config={},
            )
            message = await repo.append_chat_message(
                task_id=task.id, user_id=user, role="user", kind="user_message",
                content="hello", prompt_request_id="p-1",
            )
            assert message is not None
            return await _companies(
                factory, "SELECT company_id FROM chat_messages WHERE task_id = :t", t=task.id,
            )

        assert event_loop.run_until_complete(run()) == [COMPANY_X]

    def test_a_conversation_and_every_way_a_message_lands_in_it(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        repo, factory = store

        async def run() -> tuple[list[str | None], list[str | None]]:
            user, project = await _owner_and_project(repo)
            conversation = await repo.create_conversation(user_id=user, project_id=project)
            await repo.append_conversation_message(
                conversation_id=conversation.id, user_id=user, role="user",
                kind="user_message", content="question", prompt_request_id="p-1",
            )
            await repo.append_conversation_messages(
                conversation_id=conversation.id, user_id=user, messages=[
                    {"kind": "assistant_text", "role": "assistant", "content": "answer",
                     "prompt_request_id": "p-1", "turn_seq": 1},
                    {"kind": "turn_complete", "role": "assistant",
                     "prompt_request_id": "p-1", "turn_seq": 2},
                ],
            )
            conv = await _companies(
                factory, "SELECT company_id FROM conversations WHERE id = :i", i=conversation.id,
            )
            messages = await _companies(
                factory,
                "SELECT company_id FROM conversation_messages WHERE conversation_id = :c ORDER BY seq",
                c=conversation.id,
            )
            return conv, messages

        conv, messages = event_loop.run_until_complete(run())
        assert conv == [COMPANY_X]
        assert messages == [COMPANY_X, COMPANY_X, COMPANY_X]

    def test_an_audit_row_resolves_each_entrys_project_on_its_own(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """One batch, several projects: each row gets ITS project's company, and an entry whose
        project cannot be resolved gets none — never a guess, never a crash."""
        repo, factory = store

        async def run() -> dict[str, list[str | None]]:
            _u1, project_x = await _owner_and_project(repo, company_id=COMPANY_X)
            _u2, project_y = await _owner_and_project(repo, company_id=COMPANY_Y)
            await repo.record_audit_entries([
                {"entity_type": "knowledge", "entity_id": "k-x", "action": "create",
                 "project_id": project_x},
                {"entity_type": "knowledge", "entity_id": "k-y", "action": "create",
                 "project_id": project_y},
                {"entity_type": "knowledge", "entity_id": "k-gone", "action": "create",
                 "project_id": str(uuid.uuid4())},
                {"entity_type": "knowledge", "entity_id": "k-garbled", "action": "create",
                 "project_id": "not-a-uuid"},
                {"entity_type": "knowledge", "entity_id": "k-none", "action": "create"},
            ])
            return {
                entity: await _audit_companies(factory, entity)
                for entity in ("k-x", "k-y", "k-gone", "k-garbled", "k-none")
            }

        got = event_loop.run_until_complete(run())
        assert got == {
            "k-x": [COMPANY_X], "k-y": [COMPANY_Y],
            "k-gone": [None], "k-garbled": [None], "k-none": [None],
        }

    def test_a_deleted_deployment_secret_is_audited_under_the_projects_company(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        repo, factory = store

        async def run() -> list[str | None]:
            _user, project = await _owner_and_project(repo)
            await repo.upsert_project_deployment_secret(
                project_id=project, kind="variable", name="TOKEN", target_path="",
                description="", value_enc=b"secret",
            )
            assert await repo.delete_project_deployment_secret(
                project_id=project, kind="variable", name="TOKEN",
            )
            return await _audit_companies(factory, f"{project}:variable:TOKEN")

        assert event_loop.run_until_complete(run()) == [COMPANY_X]


@pytest.mark.integration
class TestAVmsRowsTakeTheVmsCompany:
    def test_the_agent_token(self, store: tuple[StateRepository, Any], event_loop: Any) -> None:
        repo, factory = store

        async def run() -> list[str | None]:
            user, _project = await _owner_and_project(repo)
            vm = await _vm(repo, user, COMPANY_Y)
            return await _companies(
                factory, "SELECT company_id FROM vm_agent_token WHERE vm_id = :v", v=vm,
            )

        assert event_loop.run_until_complete(run()) == [COMPANY_Y]

    def test_every_audit_row_about_the_vm(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """The four VM audit sites: host override, toolkit request, toolkit result, purge."""
        repo, factory = store

        async def run() -> list[str | None]:
            user, _project = await _owner_and_project(repo)
            vm = await _vm(repo, user, COMPANY_Y)
            await repo.set_developer_vm_host(vm, "10.0.0.5", actor_id=user)
            await repo.begin_toolkit_update(vm, "bundle-1", actor_id=user)
            await repo.record_toolkit_update_result(
                vm, toolkit_status.SUCCEEDED, bundle_id="bundle-1", actor_id=user,
            )
            await repo.revoke_developer_vm(vm, user)
            existed, was_revoked, _tokens = await repo.delete_developer_vm(vm, user)
            assert existed and was_revoked
            return await _audit_companies(factory, vm)

        assert event_loop.run_until_complete(run()) == [COMPANY_Y] * 4


@pytest.mark.integration
class TestARowWithNoTenantOwnerNamesNoCompany:
    def test_platform_settings_and_a_users_own_credential(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """Pinned for the direction a well-meant fix would take: stamping the ACTOR's company
        here would file a platform setting under whichever company its editor sat in."""
        repo, factory = store

        async def run() -> tuple[list[str | None], list[str | None]]:
            user, _project = await _owner_and_project(repo)
            await repo.set_system_config(key="smtp.host", value_enc=b"x", actor_id=user)
            await repo.upsert_forge_credential(
                user_id=user, provider="gitlab", client_id="c", client_secret_enc=b"s",
            )
            return (
                await _audit_companies(factory, "smtp.host"),
                await _audit_companies(factory, f"{user}:gitlab"),
            )

        setting, credential = event_loop.run_until_complete(run())
        assert setting == [None]
        assert credential == [None]


@pytest.mark.integration
class TestHistoryStaysWhereItHappened:
    def test_a_move_does_not_rewrite_the_past(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """Owner's decision 2026-09-21: rows written before a project moved stay with the
        company they were written under; rows written after it carry the new one."""
        repo, factory = store

        async def run() -> tuple[list[str | None], list[str | None], list[str | None]]:
            _user, project = await _owner_and_project(repo)
            before = await repo.create_job(project_id=project)
            await repo.record_audit_entries([
                {"entity_type": "knowledge", "entity_id": "k-before", "action": "create",
                 "project_id": project},
            ])
            # The very write MoveProjectToCompany performs (servicer.move_project_to_company):
            # a stand-in for the move would prove nothing about the move.
            await repo.update_project(project, company_id=COMPANY_Y)
            after = await repo.create_job(project_id=project)
            await repo.record_audit_entries([
                {"entity_type": "knowledge", "entity_id": "k-after", "action": "create",
                 "project_id": project},
            ])
            jobs = await _companies(
                factory, "SELECT company_id FROM analysis_jobs WHERE id IN (:a, :b) "
                "ORDER BY created_at", a=before.id, b=after.id,
            )
            return (
                jobs,
                await _audit_companies(factory, "k-before"),
                await _audit_companies(factory, "k-after"),
            )

        jobs, audit_before, audit_after = event_loop.run_until_complete(run())
        assert jobs == [COMPANY_X, COMPANY_Y]
        assert audit_before == [COMPANY_X]
        assert audit_after == [COMPANY_Y]

    def test_an_artifact_follows_the_project_at_write_time_not_its_conversation(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """The artifact writer used to copy the CONVERSATION's company. The conversation was
        written before the move, so copying it would file a new artifact under the old company."""
        repo, factory = store

        async def run() -> tuple[list[str | None], list[str | None]]:
            user, project = await _owner_and_project(repo)
            conversation = await repo.create_conversation(user_id=user, project_id=project)
            await repo.update_project(project, company_id=COMPANY_Y)
            artifact = await repo.create_conversation_artifact(
                conversation_id=conversation.id, filename="report.txt", content=b"body",
            )
            assert artifact is not None
            return (
                await _companies(
                    factory, "SELECT company_id FROM conversations WHERE id = :i",
                    i=conversation.id,
                ),
                await _companies(
                    factory, "SELECT company_id FROM conversation_artifacts WHERE id = :i",
                    i=artifact.id,
                ),
            )

        conversation, artifact = event_loop.run_until_complete(run())
        assert conversation == [COMPANY_X]
        assert artifact == [COMPANY_Y]

    def test_a_fork_is_written_under_the_company_of_the_moment(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        repo, factory = store

        async def run() -> dict[str, list[str | None]]:
            user, project = await _owner_and_project(repo)
            source = await repo.create_conversation(user_id=user, project_id=project)
            await repo.append_conversation_messages(
                conversation_id=source.id, user_id=user, messages=[
                    {"kind": "user_message", "role": "user", "content": "q",
                     "prompt_request_id": "p-1", "turn_seq": 0},
                    {"kind": "turn_complete", "role": "assistant",
                     "prompt_request_id": "p-1", "turn_seq": 1},
                ],
            )
            await repo.update_project(project, company_id=COMPANY_Y)
            fork = await repo.fork_conversation(
                source_conversation_id=source.id, target_user_id=user, actor_user_id=user,
            )
            assert fork is not None
            conv_sql = "SELECT company_id FROM conversations WHERE id = :i"
            msg_sql = (
                "SELECT company_id FROM conversation_messages WHERE conversation_id = :c "
                "ORDER BY seq"
            )
            return {
                "source": await _companies(factory, conv_sql, i=source.id),
                "source_messages": await _companies(factory, msg_sql, c=source.id),
                "fork": await _companies(factory, conv_sql, i=fork.id),
                "fork_messages": await _companies(factory, msg_sql, c=fork.id),
            }

        got = event_loop.run_until_complete(run())
        assert got == {
            "source": [COMPANY_X], "source_messages": [COMPANY_X, COMPANY_X],
            "fork": [COMPANY_Y], "fork_messages": [COMPANY_Y, COMPANY_Y],
        }


@pytest.mark.integration
class TestTheStartupBackfillLeavesChildrenAlone:
    def test_roots_keep_the_legacy_stamp_and_children_keep_what_they_were_written_with(
        self, store: tuple[StateRepository, Any], event_loop: Any,
    ) -> None:
        """The ADR-041 phase 1.4 pass still gives a company-less legacy PROJECT the default company —
        that is what it was for. It must no longer touch a child row: an unresolvable audit row
        stays without a company instead of becoming Default Company's, and a correctly written
        row keeps its own."""
        repo, factory = store

        async def run() -> dict[str, list[str | None]]:
            _user, project = await _owner_and_project(repo)
            _legacy_user, legacy_project = await _owner_and_project(repo, company_id=None)
            job = await repo.create_job(project_id=project)
            # Written while its project had no company: it has none, and the pass that stamps
            # the project must not reach it (a child table in the stamp would).
            legacy_job = await repo.create_job(project_id=legacy_project)
            await repo.record_audit_entries([
                {"entity_type": "knowledge", "entity_id": "k-unowned", "action": "create"},
            ])
            await repo.backfill_company_id(DEFAULT_COMPANY)
            job_sql = "SELECT company_id FROM analysis_jobs WHERE id = :i"
            return {
                "legacy_project": await _companies(
                    factory, "SELECT company_id FROM projects WHERE id = :i", i=legacy_project,
                ),
                "job": await _companies(factory, job_sql, i=job.id),
                "legacy_job": await _companies(factory, job_sql, i=legacy_job.id),
                "unowned_audit": await _audit_companies(factory, "k-unowned"),
            }

        got = event_loop.run_until_complete(run())
        assert got == {
            "legacy_project": [DEFAULT_COMPANY],
            "job": [COMPANY_X],
            "legacy_job": [None],
            "unowned_audit": [None],
        }
