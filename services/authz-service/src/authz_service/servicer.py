from __future__ import annotations

import logging
import secrets
from datetime import datetime

import grpclib
from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    AddCompanyMemberResponse,
    AssignRoleRequest,
    AssignRoleResponse,
    AuthzServiceBase,
    BatchCheckPermissionRequest,
    BatchCheckPermissionResponse,
    CheckPermissionRequest,
    CheckPermissionResponse,
    CompanyMembershipView,
    CreateCompanyRequest,
    CreateCompanyResponse,
    CreateRoleRequest,
    CreateRoleResponse,
    DeletePermissionRequest,
    DeletePermissionResponse,
    EffectivePermission,
    GetCompanyRequest,
    GetCompanyResponse,
    GetEffectivePermissionsRequest,
    GetEffectivePermissionsResponse,
    GetServiceInfoRequest,
    GetServiceInfoResponse,
    ListCompaniesForUserRequest,
    ListCompaniesForUserResponse,
    ListCompaniesRequest,
    ListCompaniesResponse,
    ListCompanyMembersRequest,
    ListCompanyMembersResponse,
    ListPermissionsRequest,
    ListPermissionsResponse,
    ListRoleMembersRequest,
    ListRoleMembersResponse,
    ListRolesRequest,
    ListRolesResponse,
    ListUserRolesRequest,
    ListUserRolesResponse,
    PurgeProjectRolesRequest,
    PurgeProjectRolesResponse,
    RemoveCompanyMemberRequest,
    RemoveCompanyMemberResponse,
    SetPermissionRequest,
    SetPermissionResponse,
    SoftDeleteCompanyRequest,
    SoftDeleteCompanyResponse,
    SoftDeleteRoleRequest,
    SoftDeleteRoleResponse,
    UnassignRoleRequest,
    UnassignRoleResponse,
    UpdateCompanyMemberRequest,
    UpdateCompanyMemberResponse,
    UpdateCompanyRequest,
    UpdateCompanyResponse,
    UpdateRoleRequest,
    UpdateRoleResponse,
)
from ai_council_proto.ai_council.authz.v1 import (
    Company as ProtoCompany,
)
from ai_council_proto.ai_council.authz.v1 import (
    CompanyMember as ProtoCompanyMember,
)
from ai_council_proto.ai_council.authz.v1 import (
    Permission as ProtoPermission,
)
from ai_council_proto.ai_council.authz.v1 import (
    Role as ProtoRole,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_shared.authz_resolution import Grant, is_allowed
from ai_council_shared.metrics import authz_permission_denied_total

from authz_service.config import settings
from authz_service.events import publish_permissions_changed
from authz_service.extension import AuthzExtension, Desk
from authz_service.models import Company, CompanyMember, Permission, Role
from authz_service.repository import AuthzRepository

logger = logging.getLogger(__name__)

# Authz contract version — bump when ``proto/ai_council/authz/v1/authz.proto``
# changes (mirrors the proto's documented semver).
_CONTRACT_VERSION = "0.1.0"

# Membership statuses — soft-removal is a ``deleted_at`` stamp, not a status.
_SETTABLE_MEMBER_STATUSES = frozenset({"active", "suspended"})

_DEFAULT_PAGE_LIMIT = 50


def _ts(dt: datetime | None) -> Timestamp:
    """Convert a (timezone-aware) datetime to a proto Timestamp; unset → zero."""
    return Timestamp(seconds=int(dt.timestamp())) if dt else Timestamp()


def _company_to_proto(c: Company) -> ProtoCompany:
    return ProtoCompany(
        id=c.id,
        name=c.name,
        slug=c.slug or "",
        status=c.status,
        created_by=c.created_by or "",
        created_at=_ts(c.created_at),
        updated_at=_ts(c.updated_at),
        deleted_at=_ts(c.deleted_at),
        disk_root=c.disk_root or "",
    )


def _member_to_proto(m: CompanyMember) -> ProtoCompanyMember:
    return ProtoCompanyMember(
        id=m.id,
        company_id=m.company_id,
        user_id=m.user_id,
        is_company_manager=m.is_company_manager,
        status=m.status,
        created_at=_ts(m.created_at),
        deleted_at=_ts(m.deleted_at),
    )


def _role_to_proto(r: Role) -> ProtoRole:
    return ProtoRole(
        id=r.id,
        company_id=r.company_id,
        name=r.name,
        description=r.description or "",
        is_system=r.is_system,
        created_at=_ts(r.created_at),
        updated_at=_ts(r.updated_at),
        project_id=r.project_id or "",
    )


def _permission_to_proto(p: Permission) -> ProtoPermission:
    return ProtoPermission(
        id=p.id,
        role_id=p.role_id,
        resource_type=p.resource_type,
        scope_id=p.scope_id,
        feature=p.feature,
        action=p.action,
        effect=p.effect,
    )


def _membership_view_to_proto(m: CompanyMember, c: Company) -> CompanyMembershipView:
    return CompanyMembershipView(
        company=_company_to_proto(c),
        is_company_manager=m.is_company_manager,
        member_status=m.status,
    )


def _membership_active(m: CompanyMember | None) -> bool:
    """A membership counts only when present, not soft-removed, and active."""
    return m is not None and m.deleted_at is None and m.status == "active"


class AuthzServiceImpl(AuthzServiceBase):
    """gRPC implementation of AuthzService (betterproto/grpclib).

    phase 1.1.a adds company CRUD. ``company_members`` (phase 1.1.b), roles/permissions
    (phase 2.1) and the resolution RPCs (phase 2.2) extend this class as later phases
    land. ``repository`` is optional only so unit tests can inject a mock; the
    company RPCs require it (production wires the real repo in ``main.py``).
    """

    def __init__(
        self,
        repository: AuthzRepository | None = None,
        *,
        extension: AuthzExtension | None = None,
    ) -> None:
        self._repo = repository
        # What the build adds (ADR-230): main.build_servicer passes the build's extension, and
        # without one the contract's own methods run — the open behaviour.
        self._extension = extension if extension is not None else AuthzExtension()

    @property
    def _repository(self) -> AuthzRepository:
        if self._repo is None:
            msg = "AuthzServiceImpl has no repository wired"
            raise grpclib.GRPCError(grpclib.const.Status.INTERNAL, msg)
        return self._repo

    @property
    def _desk(self) -> Desk:
        """The store and side effects the extension's company and role operations work with."""
        return Desk(
            repository=self._repository, audit=self._audit,
            permissions_changed=publish_permissions_changed,
        )

    async def _audit(
        self,
        kind: str,
        *,
        company_id: str | None = None,
        actor_user_id: str | None = None,
        target: str = "",
        before: dict | None = None,
        after: dict | None = None,
    ) -> None:
        """Append an audit row, best-effort (ADR-041 §3.2, phase 10.1).

        Auditing must NEVER fail the mutation it records, so all errors are
        swallowed with a warning. ``actor_user_id`` is best-effort until
        phase 10.1.b threads it through every request.
        """
        try:
            await self._repository.record_audit(
                kind=kind,
                company_id=company_id,
                actor_user_id=actor_user_id,
                target=target,
                before=before,
                after=after,
            )
        except Exception:  # noqa: BLE001 — audit is best-effort, never blocks the op
            logger.warning("authz audit failed for kind=%s target=%s", kind, target)

    async def _admit_member(self, company_id: str, user_id: str) -> None:
        """Ask the build's extension whether the user may join the company (ADR-230)."""

        async def is_active_member() -> bool:
            return _membership_active(await self._repository.get_company_member(company_id, user_id))

        async def active_members() -> int:
            return await self._repository.count_active_company_members(company_id)

        await self._extension.admit_member(
            company_id, is_active_member=is_active_member, active_members=active_members,
        )

    async def get_service_info(
        self, get_service_info_request: GetServiceInfoRequest
    ) -> GetServiceInfoResponse:
        # Request carries no fields — it is a parameterless connectivity probe.
        del get_service_info_request
        return GetServiceInfoResponse(
            service_name="authz-service",
            contract_version=_CONTRACT_VERSION,
        )

    # --- Companies (ADR-041, phase 1.1.a) ---

    async def create_company(
        self, create_company_request: CreateCompanyRequest
    ) -> CreateCompanyResponse:
        company = await self._extension.create_company(create_company_request, self._desk)
        return CreateCompanyResponse(company=_company_to_proto(company))

    async def get_company(
        self, get_company_request: GetCompanyRequest
    ) -> GetCompanyResponse:
        company = await self._repository.get_company(get_company_request.id)
        if company is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"company not found: {get_company_request.id}",
            )
        return GetCompanyResponse(company=_company_to_proto(company))

    async def list_companies(
        self, list_companies_request: ListCompaniesRequest
    ) -> ListCompaniesResponse:
        req = list_companies_request
        limit = req.limit or _DEFAULT_PAGE_LIMIT
        rows, total = await self._repository.list_companies(
            offset=max(req.offset, 0),
            limit=limit,
            include_deleted=req.include_deleted,
        )
        return ListCompaniesResponse(
            companies=[_company_to_proto(c) for c in rows],
            total=total,
        )

    async def update_company(
        self, update_company_request: UpdateCompanyRequest
    ) -> UpdateCompanyResponse:
        req = update_company_request
        if not req.id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "company id is required",
            )
        # Suspending and reactivating belong to the build's extension; it writes the status
        # and nothing else, so the request's other fields are written below as before.
        company = (
            await self._extension.set_company_status(req, self._desk) if req.status.strip() else None
        )
        name = req.name.strip() or None
        slug = req.slug.strip() or None
        # ADR-041 phase 8.2: ``disk_root`` is a proto3 ``optional`` — present (even as
        # "") means set/clear; absent means leave unchanged.
        if company is not None and name is None and slug is None and req.disk_root is None:
            return UpdateCompanyResponse(company=_company_to_proto(company))
        if slug is not None:
            existing = await self._repository.get_company_by_slug(slug)
            if existing is not None and existing.id != req.id:
                raise grpclib.GRPCError(
                    grpclib.const.Status.ALREADY_EXISTS,
                    f"company slug already in use: {slug}",
                )
        company = await self._repository.update_company(
            req.id, name=name, slug=slug, disk_root=req.disk_root,
        )
        if company is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"company not found: {req.id}",
            )
        await self._audit(
            "company.update",
            company_id=company.id,
            actor_user_id=req.actor_user_id,
            target=company.id,
            after={
                "name": company.name,
                "slug": company.slug or "",
                "status": company.status,
                "disk_root": company.disk_root or "",
            },
        )
        return UpdateCompanyResponse(company=_company_to_proto(company))

    async def soft_delete_company(
        self, soft_delete_company_request: SoftDeleteCompanyRequest
    ) -> SoftDeleteCompanyResponse:
        company = await self._extension.soft_delete_company(soft_delete_company_request, self._desk)
        return SoftDeleteCompanyResponse(company=_company_to_proto(company))

    # --- Company members (ADR-041, phase 1.1.b) ---

    async def _require_live_company(self, company_id: str) -> None:
        """Raise NOT_FOUND when the company is missing or soft-deleted."""
        company = await self._repository.get_company(company_id)
        if company is None or company.status == "deleted":
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"company not found: {company_id}",
            )

    async def add_company_member(
        self, add_company_member_request: AddCompanyMemberRequest
    ) -> AddCompanyMemberResponse:
        req = add_company_member_request
        if not req.company_id or not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "company_id and user_id are required",
            )
        await self._require_live_company(req.company_id)
        await self._admit_member(req.company_id, req.user_id)
        member = await self._repository.add_company_member(
            company_id=req.company_id,
            user_id=req.user_id,
            is_company_manager=req.is_company_manager,
        )
        # ADR-041 (phase 2.4-rev): a new member gets NO roles by default — strict
        # default-deny. Access is granted only by an admin/manager explicitly
        # assigning a role (incl. "Full Access"). Membership alone gives nothing
        # beyond what the company-manager / platform-admin bypasses already cover.
        await publish_permissions_changed(req.company_id, req.user_id)
        await self._audit(
            "member.add",
            company_id=req.company_id,
            actor_user_id=req.actor_user_id,
            target=req.user_id,
            after={"user_id": req.user_id, "is_company_manager": req.is_company_manager},
        )
        return AddCompanyMemberResponse(member=_member_to_proto(member))

    async def update_company_member(
        self, update_company_member_request: UpdateCompanyMemberRequest
    ) -> UpdateCompanyMemberResponse:
        req = update_company_member_request
        if not req.company_id or not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "company_id and user_id are required",
            )
        status = req.status.strip() or None
        if status is not None and status not in _SETTABLE_MEMBER_STATUSES:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "status must be 'active' or 'suspended' "
                "(use RemoveCompanyMember to revoke)",
            )
        member = await self._repository.update_company_member(
            req.company_id,
            req.user_id,
            is_company_manager=req.is_company_manager,
            status=status,
        )
        if member is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"membership not found: company={req.company_id} user={req.user_id}",
            )
        await publish_permissions_changed(req.company_id, req.user_id)
        await self._audit(
            "member.update",
            company_id=req.company_id,
            actor_user_id=req.actor_user_id,
            target=req.user_id,
            after={"is_company_manager": member.is_company_manager, "status": member.status},
        )
        return UpdateCompanyMemberResponse(member=_member_to_proto(member))

    async def remove_company_member(
        self, remove_company_member_request: RemoveCompanyMemberRequest
    ) -> RemoveCompanyMemberResponse:
        req = remove_company_member_request
        member = await self._repository.remove_company_member(
            req.company_id, req.user_id,
        )
        if member is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"membership not found: company={req.company_id} user={req.user_id}",
            )
        await publish_permissions_changed(req.company_id, req.user_id)
        await self._audit(
            "member.remove",
            company_id=req.company_id,
            actor_user_id=req.actor_user_id,
            target=req.user_id,
            after={"removed": True},
        )
        return RemoveCompanyMemberResponse(member=_member_to_proto(member))

    async def list_company_members(
        self, list_company_members_request: ListCompanyMembersRequest
    ) -> ListCompanyMembersResponse:
        req = list_company_members_request
        members = await self._repository.list_company_members(
            req.company_id, include_removed=req.include_removed,
        )
        return ListCompanyMembersResponse(
            members=[_member_to_proto(m) for m in members],
        )

    async def list_companies_for_user(
        self, list_companies_for_user_request: ListCompaniesForUserRequest
    ) -> ListCompaniesForUserResponse:
        req = list_companies_for_user_request
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        rows = await self._repository.list_companies_for_user(
            req.user_id, include_removed=req.include_removed,
        )
        return ListCompaniesForUserResponse(
            memberships=[_membership_view_to_proto(m, c) for m, c in rows],
        )

    # --- Permission resolution (ADR-041, phase 2.2) ---

    async def _load_permissions(
        self, user_id: str, company_id: str,
    ) -> list[Grant]:
        """All grants across the user's (non-deleted) roles in the company."""
        role_ids = await self._repository.list_role_ids_for_user(
            user_id, company_id=company_id,
        )
        perms = await self._repository.list_permissions_for_roles(role_ids)
        return [
            Grant(p.resource_type, p.scope_id, p.feature, p.action, p.effect)
            for p in perms
        ]

    async def _company_is_active(self, company_id: str) -> bool:
        """True only when the company exists and is active (not suspended/deleted).

        ADR-041: a suspended or deleted company freezes access for ALL its
        members and managers — only the platform-admin bypass (resolved at the
        gateway / short-circuited above) reaches a frozen tenant. Gating here
        makes ``CheckPermission`` and ``GetEffectivePermissions`` honour company
        suspension, not just membership status.
        """
        company = await self._repository.get_company(company_id)
        return company is not None and company.status == "active"

    async def _record_permission_denial(
        self, req: CheckPermissionRequest, reason: str,
    ) -> None:
        """Emit denial telemetry + a sampled audit row (ADR-041 §3.2, phase 10.1/phase 10.3).

        The Prometheus counter is bumped on EVERY denial (aggregate signal); the
        ``authz_audit`` forensic row is written only for a sampled fraction.
        """
        authz_permission_denied_total.labels(reason=reason).inc()
        rate = settings.audit_denial_sample_rate
        if rate <= 0.0:
            return
        # secrets (not random) keeps the sampler off ruff's PRNG-for-security path.
        if rate < 1.0 and secrets.randbelow(1000) >= int(rate * 1000):
            return
        c = req.check
        await self._audit(
            "permission.denied",
            company_id=req.company_id,
            actor_user_id=req.user_id,
            target=f"{c.resource_type}:{c.scope_id}:{c.feature}:{c.action}",
            after={
                "reason": reason,
                "resource_type": c.resource_type,
                "scope_id": c.scope_id,
                "feature": c.feature,
                "action": c.action,
            },
        )

    async def check_permission(
        self, check_permission_request: CheckPermissionRequest
    ) -> CheckPermissionResponse:
        req = check_permission_request
        if req.is_platform_admin:
            return CheckPermissionResponse(allowed=True)
        membership = await self._repository.get_company_member(
            req.company_id, req.user_id,
        )
        if not _membership_active(membership):
            await self._record_permission_denial(req, "not_a_member")
            return CheckPermissionResponse(allowed=False)
        if not await self._company_is_active(req.company_id):
            await self._record_permission_denial(req, "company_inactive")
            return CheckPermissionResponse(allowed=False)
        if membership is not None and membership.is_company_manager:
            return CheckPermissionResponse(allowed=True)
        if req.is_resource_owner:
            return CheckPermissionResponse(allowed=True)
        perms = await self._load_permissions(req.user_id, req.company_id)
        c = req.check
        allowed = is_allowed(perms, c.resource_type, c.scope_id, c.feature, c.action)
        if not allowed:
            await self._record_permission_denial(req, "lattice_deny")
        return CheckPermissionResponse(allowed=allowed)

    async def batch_check_permission(
        self, batch_check_permission_request: BatchCheckPermissionRequest
    ) -> BatchCheckPermissionResponse:
        req = batch_check_permission_request
        n = len(req.checks)
        if req.is_platform_admin:
            return BatchCheckPermissionResponse(allowed=[True] * n)
        membership = await self._repository.get_company_member(
            req.company_id, req.user_id,
        )
        if not _membership_active(membership):
            return BatchCheckPermissionResponse(allowed=[False] * n)
        if not await self._company_is_active(req.company_id):
            return BatchCheckPermissionResponse(allowed=[False] * n)
        if membership is not None and membership.is_company_manager:
            return BatchCheckPermissionResponse(allowed=[True] * n)
        # Batch has no per-check owner bypass (owner is per-resource); callers
        # that need it issue a single CheckPermission with is_resource_owner.
        perms = await self._load_permissions(req.user_id, req.company_id)
        allowed = [
            is_allowed(perms, c.resource_type, c.scope_id, c.feature, c.action)
            for c in req.checks
        ]
        return BatchCheckPermissionResponse(allowed=allowed)

    async def get_effective_permissions(
        self, get_effective_permissions_request: GetEffectivePermissionsRequest
    ) -> GetEffectivePermissionsResponse:
        req = get_effective_permissions_request
        membership = await self._repository.get_company_member(
            req.company_id, req.user_id,
        )
        # ADR-041: a user has effective permissions only while BOTH their
        # membership AND the company are active. A removed/suspended member or a
        # suspended/deleted company resolves to nothing — this keeps the cached
        # gateway path (GetEffectivePermissions) consistent with CheckPermission,
        # which gates on membership. Without it a de-provisioned user kept their
        # role grants (and access) until their session token expired, and role
        # assignments resurrected silently on re-add.
        if not _membership_active(membership) or not await self._company_is_active(
            req.company_id,
        ):
            # access_enabled=False tells the gateway to deny even an owner /
            # manager bypass — a removed member or a suspended company is frozen.
            return GetEffectivePermissionsResponse(
                is_company_manager=False, permissions=[], access_enabled=False,
            )
        is_manager = bool(membership and membership.is_company_manager)
        perms = await self._load_permissions(req.user_id, req.company_id)
        return GetEffectivePermissionsResponse(
            is_company_manager=is_manager,
            access_enabled=True,
            permissions=[
                EffectivePermission(
                    resource_type=p.resource_type,
                    scope_id=p.scope_id,
                    feature=p.feature,
                    action=p.action,
                    allow=(p.effect == 1),
                )
                for p in perms
            ],
        )

    # --- Roles and their matrix (ADR-041 phase 6.1; custom roles belong to a build's extension, OC-D20) ---

    async def create_role(
        self, create_role_request: CreateRoleRequest
    ) -> CreateRoleResponse:
        role = await self._extension.create_role(create_role_request, self._desk)
        return CreateRoleResponse(role=_role_to_proto(role))


    async def list_roles(
        self, list_roles_request: ListRolesRequest
    ) -> ListRolesResponse:
        req = list_roles_request
        if not req.company_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "company_id is required",
            )
        roles = await self._repository.list_roles(
            req.company_id, include_deleted=req.include_deleted,
        )
        return ListRolesResponse(roles=[_role_to_proto(r) for r in roles])

    async def update_role(
        self, update_role_request: UpdateRoleRequest
    ) -> UpdateRoleResponse:
        role = await self._extension.update_role(update_role_request, self._desk)
        return UpdateRoleResponse(role=_role_to_proto(role))

    async def soft_delete_role(
        self, soft_delete_role_request: SoftDeleteRoleRequest
    ) -> SoftDeleteRoleResponse:
        role = await self._extension.soft_delete_role(soft_delete_role_request, self._desk)
        return SoftDeleteRoleResponse(role=_role_to_proto(role))


    async def purge_project_roles(
        self, purge_project_roles_request: PurgeProjectRolesRequest
    ) -> PurgeProjectRolesResponse:
        """Soft-delete every project-scoped role of one project in one company.

        Used when a project moves to another company (ADR-041/045): the source
        company's project-scoped roles are the RBAC anchor that made the project
        visible to that tenant's members. Once the project leaves, those roles
        must go — otherwise old-company members keep a grant that no longer
        maps to a project they can reach, and the moved project cannot get a
        clean role set in the target company. Dropping them mirrors how removing
        a member clears their roles.

        Only project-scoped roles for ``(company_id, project_id)`` are touched;
        global and system roles are never affected (project-scoped roles are
        never system, but the guard is kept for safety). Idempotent — a second
        call finds nothing left and removes zero.
        """
        req = purge_project_roles_request
        if not req.company_id or not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "company_id and project_id are required",
            )
        roles = await self._repository.list_roles(
            req.company_id, project_id=req.project_id,
        )
        removed = 0
        for role in roles:
            if role.is_system:
                continue
            # Capture members before deletion so we can invalidate their caches.
            member_ids = list(await self._repository.list_role_user_ids(role.id))
            deleted = await self._repository.soft_delete_role(role.id)
            if deleted is None:
                continue
            removed += 1
            for uid in member_ids:
                await publish_permissions_changed(role.company_id, uid)
            await self._audit(
                "role.soft_delete",
                company_id=role.company_id,
                actor_user_id=req.actor_user_id,
                target=role.id,
                after={"deleted": True, "reason": "project_moved"},
            )
        return PurgeProjectRolesResponse(removed_count=removed)

    # --- Permission matrix (tri-state cells) ---

    async def set_permission(
        self, set_permission_request: SetPermissionRequest
    ) -> SetPermissionResponse:
        perm = await self._extension.set_permission(set_permission_request, self._desk)
        return SetPermissionResponse(permission=_permission_to_proto(perm))

    async def delete_permission(
        self, delete_permission_request: DeletePermissionRequest
    ) -> DeletePermissionResponse:
        deleted = await self._extension.delete_permission(delete_permission_request, self._desk)
        return DeletePermissionResponse(deleted=deleted)


    async def list_permissions(
        self, list_permissions_request: ListPermissionsRequest
    ) -> ListPermissionsResponse:
        req = list_permissions_request
        if not req.role_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "role_id is required",
            )
        perms = await self._repository.list_permissions(req.role_id)
        return ListPermissionsResponse(
            permissions=[_permission_to_proto(p) for p in perms],
        )

    # --- Role assignments (user ↔ role) ---

    async def assign_role(
        self, assign_role_request: AssignRoleRequest
    ) -> AssignRoleResponse:
        req = assign_role_request
        if not req.role_id or not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "role_id and user_id are required",
            )
        role = await self._repository.get_role(req.role_id)
        if role is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"role not found: {req.role_id}",
            )
        await self._repository.assign_role(req.role_id, req.user_id)
        await publish_permissions_changed(role.company_id, req.user_id)
        await self._audit(
            "role.assign",
            company_id=role.company_id,
            actor_user_id=req.actor_user_id,
            target=req.user_id,
            after={"role_id": req.role_id, "user_id": req.user_id},
        )
        return AssignRoleResponse()

    async def unassign_role(
        self, unassign_role_request: UnassignRoleRequest
    ) -> UnassignRoleResponse:
        req = unassign_role_request
        if not req.role_id or not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "role_id and user_id are required",
            )
        role = await self._repository.get_role(req.role_id)
        removed = await self._repository.unassign_role(req.role_id, req.user_id)
        if removed and role is not None:
            await publish_permissions_changed(role.company_id, req.user_id)
            await self._audit(
                "role.unassign",
                company_id=role.company_id,
                actor_user_id=req.actor_user_id,
                target=req.user_id,
                after={"role_id": req.role_id, "user_id": req.user_id},
            )
        return UnassignRoleResponse(removed=removed)

    async def list_role_members(
        self, list_role_members_request: ListRoleMembersRequest
    ) -> ListRoleMembersResponse:
        req = list_role_members_request
        if not req.role_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "role_id is required",
            )
        ids = await self._repository.list_role_user_ids(req.role_id)
        return ListRoleMembersResponse(user_ids=list(ids))

    async def list_user_roles(
        self, list_user_roles_request: ListUserRolesRequest
    ) -> ListUserRolesResponse:
        req = list_user_roles_request
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        ids = await self._repository.list_role_ids_for_user(
            req.user_id, company_id=req.company_id or None,
        )
        return ListUserRolesResponse(role_ids=list(ids))
