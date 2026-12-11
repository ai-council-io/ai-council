"""Integration tests for authz-service repository with real PostgreSQL (phase 2.1)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_shared.authz_resolution import Grant, is_allowed
from authz_service.builtin_roles import BuiltinRole, builtin_roles
from authz_service.models import Base
from authz_service.repository import AuthzRepository
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

COMPANY = "11111111-1111-1111-1111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"

Row = tuple[str, str, str, str, int]


def _spec_keys(spec: BuiltinRole) -> set[Row]:
    return {(g.resource_type, g.scope_id, g.feature, g.action, 1) for g in spec.grants}


async def _keys(repo: AuthzRepository, role_id: str) -> set[Row]:
    return {
        (p.resource_type, p.scope_id, p.feature, p.action, p.effect)
        for p in await repo.list_permissions(role_id)
    }


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def authz_repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[AuthzRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    session_factory = event_loop.run_until_complete(_setup())
    yield AuthzRepository(session_factory)

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


@pytest.mark.integration
class TestAuthzRepository:
    def test_role_lifecycle(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            role = await authz_repo.create_role(
                company_id=co.id, name="dev", description="developers",
            )
            assert role.id and role.name == "dev" and role.is_system is False
            assert (await authz_repo.get_role(role.id)).name == "dev"  # type: ignore[union-attr]
            by_name = await authz_repo.get_role_by_name(co.id, "dev")
            assert by_name is not None and by_name.id == role.id
            assert [r.id for r in await authz_repo.list_roles(co.id)] == [role.id]

            updated = await authz_repo.update_role(role.id, name="developer")
            assert updated is not None and updated.name == "developer"

            deleted = await authz_repo.soft_delete_role(role.id)
            assert deleted is not None and deleted.deleted_at is not None
            assert list(await authz_repo.list_roles(co.id)) == []
            assert len(await authz_repo.list_roles(co.id, include_deleted=True)) == 1

        event_loop.run_until_complete(go())

    def test_role_assignments(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            role = await authz_repo.create_role(company_id=co.id, name="dev")
            a1 = await authz_repo.assign_role(role.id, USER)
            a2 = await authz_repo.assign_role(role.id, USER)  # idempotent
            assert a1.id == a2.id
            assert list(await authz_repo.list_role_user_ids(role.id)) == [USER]
            assert list(
                await authz_repo.list_role_ids_for_user(USER, company_id=co.id),
            ) == [role.id]

            # Soft-deleted roles drop out of the resolution input.
            await authz_repo.soft_delete_role(role.id)
            assert list(await authz_repo.list_role_ids_for_user(USER)) == []

            role2 = await authz_repo.create_role(company_id=co.id, name="ops")
            await authz_repo.assign_role(role2.id, USER)
            assert await authz_repo.unassign_role(role2.id, USER) is True
            assert await authz_repo.unassign_role(role2.id, USER) is False

        event_loop.run_until_complete(go())

    def test_permissions_upsert_and_list(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            role = await authz_repo.create_role(company_id=co.id, name="dev")

            perm = await authz_repo.set_permission(
                role_id=role.id, resource_type="project_feature",
                scope_id="proj-1", feature="knowledge", action="view", effect=1,
            )
            assert perm.effect == 1
            # Upsert on the same (resource, action) key updates effect in place.
            perm2 = await authz_repo.set_permission(
                role_id=role.id, resource_type="project_feature",
                scope_id="proj-1", feature="knowledge", action="view", effect=0,
            )
            assert perm2.id == perm.id and perm2.effect == 0
            assert len(await authz_repo.list_permissions(role.id)) == 1

            # Settings grant uses the default '' scope/feature.
            await authz_repo.set_permission(
                role_id=role.id, resource_type="settings",
                feature="user_management", action="edit", effect=1,
            )
            assert len(await authz_repo.list_permissions(role.id)) == 2
            assert len(await authz_repo.list_permissions_for_roles([role.id])) == 2
            assert list(await authz_repo.list_permissions_for_roles([])) == []

            assert await authz_repo.delete_permission(
                role_id=role.id, resource_type="settings",
                feature="user_management", action="edit",
            ) is True
            assert len(await authz_repo.list_permissions(role.id)) == 1

        event_loop.run_until_complete(go())

    def test_builtin_roles_are_seeded_unassigned(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            roles = await authz_repo.ensure_builtin_roles(co.id)
            assert [r.name for r in roles] == [b.name for b in builtin_roles()]
            for role, spec in zip(roles, builtin_roles(), strict=True):
                assert role.is_system is True
                assert await _keys(authz_repo, role.id) == _spec_keys(spec)
                assert list(await authz_repo.list_role_user_ids(role.id)) == []

            # Idempotent — re-ensure neither duplicates a role nor its grants.
            again = await authz_repo.ensure_builtin_roles(co.id)
            assert [r.id for r in again] == [r.id for r in roles]
            assert len(await authz_repo.list_roles(co.id)) == 3

        event_loop.run_until_complete(go())

    def test_a_system_role_is_brought_back_to_its_spec(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A built-in role cannot be edited, so whatever its rows say beyond the code is stale."""
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            viewer = (await authz_repo.ensure_builtin_roles(co.id))[0]
            await authz_repo.set_permission(
                role_id=viewer.id, resource_type="project_feature", scope_id="*",
                feature="code", action="edit", effect=1,
            )
            await authz_repo.set_permission(
                role_id=viewer.id, resource_type="project_feature", scope_id="*",
                feature="code", action="view", effect=0,
            )
            await authz_repo.delete_permission(
                role_id=viewer.id, resource_type="project_feature", scope_id="*",
                feature="knowledge", action="view",
            )
            await authz_repo.ensure_builtin_roles(co.id)
            assert await _keys(authz_repo, viewer.id) == _spec_keys(builtin_roles()[0])

        event_loop.run_until_complete(go())

    def test_a_company_role_holding_a_builtin_name_is_left_alone(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            own = await authz_repo.create_role(company_id=co.id, name="Viewer")
            await authz_repo.set_permission(
                role_id=own.id, resource_type="project_feature", scope_id="*",
                feature="code", action="edit", effect=1,
            )
            await authz_repo.assign_role(own.id, USER)
            roles = await authz_repo.ensure_builtin_roles(co.id)
            assert [r.name for r in roles] == ["Developer", "Full Access"]
            kept = await authz_repo.get_role(own.id)
            assert kept is not None and kept.is_system is False
            assert await _keys(authz_repo, own.id) == {("project_feature", "*", "code", "edit", 1)}
            assert list(await authz_repo.list_role_user_ids(own.id)) == [USER]

        event_loop.run_until_complete(go())

    def test_full_access_assignment_survives_reseeding(
        self, authz_repo: AuthzRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def go() -> None:
            co = await authz_repo.ensure_company(COMPANY, "Acme")
            role = (await authz_repo.ensure_builtin_roles(co.id))[-1]
            assert role.name == "Full Access"
            await authz_repo.assign_full_access(co.id, USER)
            await authz_repo.ensure_builtin_roles(co.id)
            role_ids = await authz_repo.list_role_ids_for_user(USER, company_id=co.id)
            assert list(role_ids) == [role.id]
            grants = [
                Grant(g.resource_type, g.scope_id, g.feature, g.action, g.effect)
                for g in await authz_repo.list_permissions_for_roles(role_ids)
            ]
            assert is_allowed(grants, "project_feature", "any-project", "knowledge", "view")
            assert is_allowed(grants, "project_feature", "any-project", "code", "edit")
            assert is_allowed(grants, "settings", "", "user_management", "edit")

        event_loop.run_until_complete(go())
