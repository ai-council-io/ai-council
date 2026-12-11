"""What a build may add to authz-service (ADR-230): admissions, companies, custom roles, the matrix.

`AuthzExtension`'s own methods are the open behaviour. `main.build_servicer` asks
`ai_council_shared.extensions.load_extension` for the build's extension — an instance of a
subclass — and the servicer calls it:

- right before it writes a membership (`admit_member`): the open behaviour refuses nothing;
- for creating another company, suspending or reactivating one and deleting one: the open
  behaviour refuses each with FAILED_PRECONDITION before anything is read. The installation's
  one company is created by the service itself at its first start (`main._seed_default_company`);
- for the five RPCs that create, rename and delete a role and edit its permission matrix:
  the open behaviour refuses each the same way. The built-in roles are seeded by the service
  itself (`builtin_roles`), not through these RPCs.

A refusal is a raised `grpclib.GRPCError`, which reaches the caller as it is.

What this does not do: it counts nothing itself. Counts are handed over as coroutine
functions, and the company and role operations get the service's store and side effects in a
`Desk`, so the open behaviour asks the database nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import grpclib

if TYPE_CHECKING:
    from ai_council_proto.ai_council.authz.v1 import (
        CreateCompanyRequest,
        CreateRoleRequest,
        DeletePermissionRequest,
        SetPermissionRequest,
        SoftDeleteCompanyRequest,
        SoftDeleteRoleRequest,
        UpdateCompanyRequest,
        UpdateRoleRequest,
    )

    from authz_service.models import Company, Permission, Role
    from authz_service.repository import AuthzRepository

Count = Callable[[], Awaitable[int]]
Question = Callable[[], Awaitable[bool]]


# Appends a best-effort row to the permissions journal (`authz_audit`):
# `audit(kind, *, company_id=None, actor_user_id=None, target="", before=None, after=None)`.
Audit = Callable[..., Awaitable[None]]


@dataclass(frozen=True)
class Desk:
    """What an extension's company and role operations work with: the store and two side effects.

    `permissions_changed(company_id, user_id)` tells the gateway's cache that a user's
    permissions moved — an empty `user_id` means every member of the company; `audit` writes
    the journal row. Both are best-effort.
    """

    repository: AuthzRepository
    audit: Audit
    permissions_changed: Callable[[str, str], Awaitable[None]]


def not_in_this_build(subject: str, instead: str) -> grpclib.GRPCError:
    """The refusal of a feature this build does not carry.

    `subject` ends with its verb; `instead` says what the build has in its place.
    """
    return grpclib.GRPCError(
        grpclib.const.Status.FAILED_PRECONDITION,
        f"{subject} not part of this build of AI Council: {instead}",
    )


_BUILT_IN_ROLES = (
    "the built-in roles Viewer, Developer and Full Access are fixed and can be assigned on Users & Access"
)
_ONE_COMPANY = "this installation has the one company it was set up with"


class AuthzExtension:
    """The contract a build's extension keeps; built with no arguments."""

    async def admit_member(self, company_id: str, *, is_active_member: Question, active_members: Count) -> None:
        """Return to let the user join the company; raise a `grpclib.GRPCError` to refuse it.

        `is_active_member` answers whether the user already holds an active membership of the
        company; `active_members` counts the company's active members.
        """
        del company_id, is_active_member, active_members

    async def create_company(self, request: CreateCompanyRequest, desk: Desk) -> Company:
        """Create a company beside the installation's own, with the built-in roles seeded."""
        del request, desk
        raise not_in_this_build("Creating another company is", _ONE_COMPANY)

    async def set_company_status(self, request: UpdateCompanyRequest, desk: Desk) -> Company:
        """Suspend or reactivate a company (`request.status`); its other fields are not written here.

        The servicer writes a rename or a disk root carried by the same request afterwards, in
        a write of its own.
        """
        del request, desk
        raise not_in_this_build("Suspending and reactivating a company is", _ONE_COMPANY)

    async def soft_delete_company(self, request: SoftDeleteCompanyRequest, desk: Desk) -> Company:
        """Delete a company; its members lose access."""
        del request, desk
        raise not_in_this_build("Deleting a company is", _ONE_COMPANY)

    async def create_role(self, request: CreateRoleRequest, desk: Desk) -> Role:
        """Create a role of the company, global or tied to one project."""
        del request, desk
        raise not_in_this_build("Custom roles are", _BUILT_IN_ROLES)

    async def update_role(self, request: UpdateRoleRequest, desk: Desk) -> Role:
        """Rename a role or change its description."""
        del request, desk
        raise not_in_this_build("Custom roles are", _BUILT_IN_ROLES)

    async def soft_delete_role(self, request: SoftDeleteRoleRequest, desk: Desk) -> Role:
        """Delete a role; its holders lose what it granted."""
        del request, desk
        raise not_in_this_build("Custom roles are", _BUILT_IN_ROLES)

    async def set_permission(self, request: SetPermissionRequest, desk: Desk) -> Permission:
        """Set one cell of a role's matrix to allow or deny (a per-VM grant included)."""
        del request, desk
        raise not_in_this_build("Editing a role's permissions is", _BUILT_IN_ROLES)

    async def delete_permission(self, request: DeletePermissionRequest, desk: Desk) -> bool:
        """Return one cell of a role's matrix to "not set"; True when a row was removed."""
        del request, desk
        raise not_in_this_build("Editing a role's permissions is", _BUILT_IN_ROLES)
