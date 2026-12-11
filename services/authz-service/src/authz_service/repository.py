from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from authz_service.builtin_roles import BuiltinRole, builtin_roles
from authz_service.catalog import FULL_ACCESS_ROLE_NAME
from authz_service.models import (
    AuthzAudit,
    Company,
    CompanyMember,
    Permission,
    Role,
    UserRole,
)

logger = logging.getLogger(__name__)


class AuthzRepository:
    """Data-access layer for the ``ai_council_authz`` database.

    Owns companies (phase 1.1.a); ``company_members`` (phase 1.1.b), roles and
    permissions (phase 2.1) extend it as later phases land.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    # --- Companies ---

    async def create_company(
        self,
        *,
        name: str,
        slug: str | None = None,
        created_by: str | None = None,
        disk_root: str | None = None,
    ) -> Company:
        """Insert a new company. ``slug`` is stored NULL when empty/blank."""
        async with self._session_factory() as session:
            company = Company(
                id=str(uuid4()),
                name=name,
                slug=slug or None,
                created_by=created_by or None,
                disk_root=disk_root or None,
            )
            session.add(company)
            await session.commit()
            await session.refresh(company)
            logger.info("Company created: id=%s name=%s", company.id, company.name)
            return company

    async def ensure_company(
        self, company_id: str, name: str, *, slug: str | None = None,
    ) -> Company:
        """Idempotently ensure a company with a FIXED id exists (default-tenant seed).

        Unlike ``create_company`` (which allocates a fresh UUID), this inserts the
        company with the caller-supplied ``company_id`` so the default tenant has
        the deterministic id both services agree on. No-op when it already exists.
        """
        async with self._session_factory() as session:
            existing = (
                await session.execute(select(Company).where(Company.id == company_id))
            ).scalar_one_or_none()
            if existing is not None:
                return existing
            company = Company(id=company_id, name=name, slug=slug or None)
            session.add(company)
            await session.commit()
            await session.refresh(company)
            logger.info(
                "Default company seeded: id=%s name=%s", company.id, company.name,
            )
            return company

    async def get_company(self, company_id: str) -> Company | None:
        """Fetch a company by ID (returns soft-deleted rows too)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Company).where(Company.id == company_id),
            )
            return result.scalar_one_or_none()

    async def get_company_by_slug(self, slug: str) -> Company | None:
        """Fetch a company by slug (used for ALREADY_EXISTS pre-checks)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Company).where(Company.slug == slug),
            )
            return result.scalar_one_or_none()

    async def list_companies(
        self,
        *,
        offset: int = 0,
        limit: int = 50,
        include_deleted: bool = False,
    ) -> tuple[Sequence[Company], int]:
        """Return a page of companies plus the total count for the same filter."""
        async with self._session_factory() as session:
            base = select(Company)
            count_stmt = select(func.count()).select_from(Company)
            if not include_deleted:
                base = base.where(Company.status != "deleted")
                count_stmt = count_stmt.where(Company.status != "deleted")
            stmt = base.order_by(Company.created_at.desc()).offset(offset).limit(limit)
            rows = (await session.execute(stmt)).scalars().all()
            total = (await session.execute(count_stmt)).scalar_one()
            return rows, int(total)

    async def count_active_companies(self) -> int:
        """Count non-deleted companies (ADR-042 company-cap enforcement)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.count())
                .select_from(Company)
                .where(Company.status != "deleted"),
            )
            return int(result.scalar_one())

    # --- Audit (ADR-041 §3.2, phase 10.1) ---

    async def record_audit(
        self,
        *,
        kind: str,
        company_id: str | None = None,
        actor_user_id: str | None = None,
        target: str = "",
        before: dict | None = None,
        after: dict | None = None,
    ) -> AuthzAudit:
        """Append one audit row. The table is write-only from the service."""
        async with self._session_factory() as session:
            row = AuthzAudit(
                id=str(uuid4()),
                kind=kind,
                company_id=company_id or None,
                actor_user_id=actor_user_id or None,
                target=target,
                before=before,
                after=after,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def update_company(
        self,
        company_id: str,
        *,
        name: str | None = None,
        slug: str | None = None,
        status: str | None = None,
        disk_root: str | None = None,
    ) -> Company | None:
        """Patch non-None fields of a company. Returns None when not found.

        ``disk_root`` (ADR-041 phase 8.2) follows the same partial-patch rule: ``None``
        leaves it unchanged; an empty string clears it (no disk access).
        """
        async with self._session_factory() as session:
            company = (
                await session.execute(select(Company).where(Company.id == company_id))
            ).scalar_one_or_none()
            if company is None:
                return None
            if name is not None:
                company.name = name
            if slug is not None:
                company.slug = slug or None
            if status is not None:
                company.status = status
            if disk_root is not None:
                company.disk_root = disk_root or None
            await session.commit()
            await session.refresh(company)
            return company

    async def soft_delete_company(self, company_id: str) -> Company | None:
        """Mark a company deleted (``status='deleted'`` + ``deleted_at``)."""
        async with self._session_factory() as session:
            company = (
                await session.execute(select(Company).where(Company.id == company_id))
            ).scalar_one_or_none()
            if company is None:
                return None
            company.status = "deleted"
            company.deleted_at = datetime.now(UTC)
            await session.commit()
            await session.refresh(company)
            logger.info("Company soft-deleted: id=%s", company.id)
            return company

    # --- Company members ---

    async def add_company_member(
        self,
        *,
        company_id: str,
        user_id: str,
        is_company_manager: bool = False,
    ) -> CompanyMember:
        """Add a user to a company, reactivating a soft-removed membership.

        The ``(company_id, user_id)`` UNIQUE constraint means at most one row
        ever exists per pair, so re-adding a previously removed member clears
        ``deleted_at`` and resets ``status`` instead of inserting a duplicate.
        """
        async with self._session_factory() as session:
            existing = (
                await session.execute(
                    select(CompanyMember).where(
                        CompanyMember.company_id == company_id,
                        CompanyMember.user_id == user_id,
                    ),
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.is_company_manager = is_company_manager
                existing.status = "active"
                existing.deleted_at = None
                member = existing
            else:
                member = CompanyMember(
                    id=str(uuid4()),
                    company_id=company_id,
                    user_id=user_id,
                    is_company_manager=is_company_manager,
                )
                session.add(member)
            await session.commit()
            await session.refresh(member)
            return member

    async def get_company_member(
        self, company_id: str, user_id: str,
    ) -> CompanyMember | None:
        """Fetch a membership row (including soft-removed)."""
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(CompanyMember).where(
                        CompanyMember.company_id == company_id,
                        CompanyMember.user_id == user_id,
                    ),
                )
            ).scalar_one_or_none()

    async def count_active_company_members(self, company_id: str) -> int:
        """Count active members of a company (ADR-042 seat-limit enforcement)."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.count())
                .select_from(CompanyMember)
                .where(
                    CompanyMember.company_id == company_id,
                    CompanyMember.status == "active",
                    CompanyMember.deleted_at.is_(None),
                ),
            )
            return int(result.scalar_one())

    async def update_company_member(
        self,
        company_id: str,
        user_id: str,
        *,
        is_company_manager: bool | None = None,
        status: str | None = None,
    ) -> CompanyMember | None:
        """Patch a membership's manager flag and/or status. None when missing."""
        async with self._session_factory() as session:
            member = (
                await session.execute(
                    select(CompanyMember).where(
                        CompanyMember.company_id == company_id,
                        CompanyMember.user_id == user_id,
                    ),
                )
            ).scalar_one_or_none()
            if member is None:
                return None
            if is_company_manager is not None:
                member.is_company_manager = is_company_manager
            if status is not None:
                member.status = status
            await session.commit()
            await session.refresh(member)
            return member

    async def remove_company_member(
        self, company_id: str, user_id: str,
    ) -> CompanyMember | None:
        """Soft-remove a membership (``deleted_at``). None when missing."""
        async with self._session_factory() as session:
            member = (
                await session.execute(
                    select(CompanyMember).where(
                        CompanyMember.company_id == company_id,
                        CompanyMember.user_id == user_id,
                    ),
                )
            ).scalar_one_or_none()
            if member is None:
                return None
            member.deleted_at = datetime.now(UTC)
            await session.commit()
            await session.refresh(member)
            return member

    async def list_company_members(
        self, company_id: str, *, include_removed: bool = False,
    ) -> Sequence[CompanyMember]:
        """List a company's memberships (active only unless ``include_removed``)."""
        async with self._session_factory() as session:
            stmt = select(CompanyMember).where(CompanyMember.company_id == company_id)
            if not include_removed:
                stmt = stmt.where(CompanyMember.deleted_at.is_(None))
            stmt = stmt.order_by(CompanyMember.created_at.asc())
            return (await session.execute(stmt)).scalars().all()

    async def list_companies_for_user(
        self, user_id: str, *, include_removed: bool = False,
    ) -> Sequence[tuple[CompanyMember, Company]]:
        """List ``(membership, company)`` pairs a user belongs to.

        Excludes soft-deleted companies always, and soft-removed memberships
        unless ``include_removed``. Used by the gateway (phase 1.5) to build the
        JWT membership list and the GET /companies view.
        """
        async with self._session_factory() as session:
            stmt = (
                select(CompanyMember, Company)
                .join(Company, CompanyMember.company_id == Company.id)
                .where(
                    CompanyMember.user_id == user_id,
                    Company.status != "deleted",
                )
            )
            if not include_removed:
                stmt = stmt.where(CompanyMember.deleted_at.is_(None))
            stmt = stmt.order_by(Company.created_at.desc())
            rows = (await session.execute(stmt)).all()
            return [(m, c) for m, c in rows]

    # --- Roles (ADR-041, phase 2.1) ---

    async def create_role(
        self,
        *,
        company_id: str,
        name: str,
        description: str = "",
        is_system: bool = False,
        project_id: str = "",
    ) -> Role:
        """Create a role. ``project_id=''`` → global; a value ties it to a project."""
        async with self._session_factory() as session:
            role = Role(
                id=str(uuid4()),
                company_id=company_id,
                project_id=project_id,
                name=name,
                description=description,
                is_system=is_system,
            )
            session.add(role)
            await session.commit()
            await session.refresh(role)
            return role

    async def get_role(self, role_id: str) -> Role | None:
        async with self._session_factory() as session:
            return (
                await session.execute(select(Role).where(Role.id == role_id))
            ).scalar_one_or_none()

    async def get_role_by_name(
        self, company_id: str, name: str, *, project_id: str = "",
    ) -> Role | None:
        """Fetch a role by (company, project, name). ``project_id=''`` = global."""
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(Role).where(
                        Role.company_id == company_id,
                        Role.project_id == project_id,
                        Role.name == name,
                    ),
                )
            ).scalar_one_or_none()

    async def list_roles(
        self,
        company_id: str,
        *,
        include_deleted: bool = False,
        project_id: str | None = None,
    ) -> Sequence[Role]:
        """List a company's roles.

        ``project_id`` filters: ``None`` = every role, ``''`` = global roles
        only, a project UUID = roles tied to that project.
        """
        async with self._session_factory() as session:
            stmt = select(Role).where(Role.company_id == company_id)
            if project_id is not None:
                stmt = stmt.where(Role.project_id == project_id)
            if not include_deleted:
                stmt = stmt.where(Role.deleted_at.is_(None))
            stmt = stmt.order_by(Role.created_at.asc())
            return (await session.execute(stmt)).scalars().all()

    async def update_role(
        self, role_id: str, *, name: str | None = None, description: str | None = None,
    ) -> Role | None:
        async with self._session_factory() as session:
            role = (
                await session.execute(select(Role).where(Role.id == role_id))
            ).scalar_one_or_none()
            if role is None:
                return None
            if name is not None:
                role.name = name
            if description is not None:
                role.description = description
            await session.commit()
            await session.refresh(role)
            return role

    async def soft_delete_role(self, role_id: str) -> Role | None:
        async with self._session_factory() as session:
            role = (
                await session.execute(select(Role).where(Role.id == role_id))
            ).scalar_one_or_none()
            if role is None:
                return None
            role.deleted_at = datetime.now(UTC)
            await session.commit()
            await session.refresh(role)
            return role

    # --- Role assignments (user_roles) ---

    async def assign_role(self, role_id: str, user_id: str) -> UserRole:
        """Assign a user to a role (idempotent — returns the existing row if any)."""
        async with self._session_factory() as session:
            existing = (
                await session.execute(
                    select(UserRole).where(
                        UserRole.role_id == role_id, UserRole.user_id == user_id,
                    ),
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing
            assignment = UserRole(id=str(uuid4()), role_id=role_id, user_id=user_id)
            session.add(assignment)
            await session.commit()
            await session.refresh(assignment)
            return assignment

    async def unassign_role(self, role_id: str, user_id: str) -> bool:
        """Remove a role assignment. Returns True when a row was deleted."""
        async with self._session_factory() as session:
            result = await session.execute(
                delete(UserRole).where(
                    UserRole.role_id == role_id, UserRole.user_id == user_id,
                ),
            )
            await session.commit()
            # DELETE returns a CursorResult; pyright narrows to base Result.
            return bool(result.rowcount)  # type: ignore[attr-defined]

    async def list_role_user_ids(self, role_id: str) -> Sequence[str]:
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(UserRole.user_id).where(UserRole.role_id == role_id),
                )
            ).scalars().all()

    async def list_role_ids_for_user(
        self, user_id: str, *, company_id: str | None = None,
    ) -> Sequence[str]:
        """Role ids a user is assigned to, optionally scoped to one company.

        Excludes soft-deleted roles. Feeds the permission-resolution path (phase 2.2).
        """
        async with self._session_factory() as session:
            stmt = (
                select(UserRole.role_id)
                .join(Role, UserRole.role_id == Role.id)
                .where(UserRole.user_id == user_id, Role.deleted_at.is_(None))
            )
            if company_id is not None:
                stmt = stmt.where(Role.company_id == company_id)
            return (await session.execute(stmt)).scalars().all()

    # --- Permissions ---

    async def set_permission(
        self,
        *,
        role_id: str,
        resource_type: str,
        action: str,
        effect: int,
        scope_id: str = "",
        feature: str = "",
    ) -> Permission:
        """Upsert a tri-state grant on a role (by its unique resource+action key)."""
        async with self._session_factory() as session:
            existing = (
                await session.execute(
                    select(Permission).where(
                        Permission.role_id == role_id,
                        Permission.resource_type == resource_type,
                        Permission.scope_id == scope_id,
                        Permission.feature == feature,
                        Permission.action == action,
                    ),
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.effect = effect
                perm = existing
            else:
                perm = Permission(
                    id=str(uuid4()),
                    role_id=role_id,
                    resource_type=resource_type,
                    scope_id=scope_id,
                    feature=feature,
                    action=action,
                    effect=effect,
                )
                session.add(perm)
            await session.commit()
            await session.refresh(perm)
            return perm

    async def delete_permission(
        self,
        *,
        role_id: str,
        resource_type: str,
        action: str,
        scope_id: str = "",
        feature: str = "",
    ) -> bool:
        """Remove a grant (returns it to the 'undefined' state). True when deleted."""
        async with self._session_factory() as session:
            result = await session.execute(
                delete(Permission).where(
                    Permission.role_id == role_id,
                    Permission.resource_type == resource_type,
                    Permission.scope_id == scope_id,
                    Permission.feature == feature,
                    Permission.action == action,
                ),
            )
            await session.commit()
            # DELETE returns a CursorResult; pyright narrows to base Result.
            return bool(result.rowcount)  # type: ignore[attr-defined]

    async def list_permissions(self, role_id: str) -> Sequence[Permission]:
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(Permission).where(Permission.role_id == role_id),
                )
            ).scalars().all()

    async def list_permissions_for_roles(
        self, role_ids: Sequence[str],
    ) -> Sequence[Permission]:
        """All grants across the given roles (permission-resolution input, phase 2.2)."""
        if not role_ids:
            return []
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(Permission).where(Permission.role_id.in_(list(role_ids))),
                )
            ).scalars().all()

    # --- Built-in roles (ADR-041 phase 2.4, OC-5.1) ---

    async def ensure_builtin_roles(self, company_id: str) -> list[Role]:
        """Create every built-in role of a company, or bring it back to its spec, unassigned.

        One transaction per role. A role the company made itself under a built-in name is left
        as it is, and that built-in role is then absent from the company and from the answer.
        """
        seeded: list[Role] = []
        for spec in builtin_roles():
            async with self._session_factory() as session:
                role = await _builtin_role_row(session, company_id, spec)
                if role is not None:
                    await _sync_grants(session, role.id, spec)
                    seeded.append(role)
                await session.commit()
        return seeded

    async def assign_full_access(self, company_id: str, user_id: str) -> None:
        """Assign the company's Full Access role to a user, if the role exists."""
        role = await self.get_role_by_name(company_id, FULL_ACCESS_ROLE_NAME)
        if role is not None:
            await self.assign_role(role.id, user_id)


async def _builtin_role_row(session: AsyncSession, company_id: str, spec: BuiltinRole) -> Role | None:
    """The company's row of a built-in role, added to the session when it has none yet.

    ``None`` when the company's own role (``is_system`` false, deleted or not) holds the name:
    the unique (company, project, name) key leaves no room, and taking over a role somebody
    assigned and edited would change what its members may do.
    """
    role = (
        await session.execute(
            select(Role).where(
                Role.company_id == company_id, Role.project_id == "", Role.name == spec.name,
            ),
        )
    ).scalar_one_or_none()
    if role is not None and not role.is_system:
        logger.warning(
            "Built-in role %r is not seeded in company %s: the company's own role %s holds the name",
            spec.name, company_id, role.id,
        )
        return None
    if role is None:
        role = Role(id=str(uuid4()), company_id=company_id, project_id="", name=spec.name, is_system=True)
        session.add(role)
    role.description = spec.description
    await session.flush()
    return role


async def _sync_grants(session: AsyncSession, role_id: str, spec: BuiltinRole) -> None:
    """Make the role's rows exactly the spec's allow-grants: a built-in role is not editable,
    so a row beyond the spec (a key since removed, a deny) is stale and goes."""
    wanted = {(g.resource_type, g.scope_id, g.feature, g.action) for g in spec.grants}
    held = (await session.execute(select(Permission).where(Permission.role_id == role_id))).scalars()
    present: set[tuple[str, str, str, str]] = set()
    for perm in held:
        key = (perm.resource_type, perm.scope_id, perm.feature, perm.action)
        if key in wanted:
            perm.effect = 1
            present.add(key)
        else:
            await session.delete(perm)
    for resource_type, scope_id, feature, action in sorted(wanted - present):
        session.add(Permission(
            id=str(uuid4()), role_id=role_id, resource_type=resource_type,
            scope_id=scope_id, feature=feature, action=action, effect=1,
        ))
    await session.flush()
