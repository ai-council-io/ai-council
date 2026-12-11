"""Authorization dependencies for FastAPI routes (ADR-041, phase 3.1).

``require_permission`` / ``require_project_permission`` are dependency factories
that gate a route on the RBAC permission model (via the gateway permission
cache). Platform admins bypass; project routes additionally hide cross-company
projects as 404 (existence-hiding, like ``routes/export.py``) and honour the
project-owner bypass.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable

from ai_council_proto.ai_council.state.v1 import GetProjectRequest
from ai_council_proto.ai_council.state.v1 import Project as ProtoProject
from ai_council_shared.authz_resolution import WILDCARD_SCOPE, Grant, is_allowed
from ai_council_shared.tenant_scope import TenantScope, scope_for_company
from fastapi import HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.authz_cache import permission_cache
from api_gateway.extension import installed_extension

logger = logging.getLogger(__name__)

# Resource-type discriminators (ADR-041 §3.2).
PROJECT_FEATURE = "project_feature"
SETTINGS = "settings"
PROJECT_CREATE = "project_create"
VM = "vm"

_Dependency = Callable[[Request], Awaitable[None]]


#: The one action a read-only token may be granted (ADR-195, KC-2.4).
_READING_ACTION = "view"


def _is_platform_admin(request: Request) -> bool:
    """The platform super-admin — never a read-only token, whatever role it was minted with.

    The admin bypass skips every permission question, so a read-only identity that took it
    would be refused nothing a route asks about — the narrowing would hold only by method.
    """
    if getattr(request.state, "read_only", False) is True:
        return False
    return getattr(request.state, "user_role", "user") == "admin"


def _refuse_a_reader(request: Request, action: str) -> None:
    """403 for a read-only token asked about anything but ``view`` (ADR-195, KC-2.4).

    Before the permission cache, not inside it: the owner of a project passes every question
    there by the owner bypass, and the reviewer's token rides on the owner's identity — the
    narrowing must hold where that bypass cannot reach. The middleware refuses a write by its
    METHOD; this refuses it by what the route says the call does, which covers a GET whose
    route demands more than reading.
    """
    if getattr(request.state, "read_only", False) is True and action != _READING_ACTION:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This token reads only: the call needs the {action!r} permission, and the "
                f"holder — the knowledge reviewer — may only view"
            ),
        )


def require_platform_admin(request: Request) -> None:
    """Require the caller to be a platform super-admin (global ``admin`` role)."""
    if not _is_platform_admin(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform admin access required",
        )


# Back-compat alias for routers that still import ``require_admin``. The platform
# super-admin is exactly the legacy ``admin`` role, so the behaviour is identical.
require_admin = require_platform_admin


def list_tenant_scope(request: Request) -> TenantScope | None:
    """The tenant lens for a tenant-scoped LIST endpoint (ADR-041, ADR-065).

    Returns the scope every row must sit inside, or ``None`` meaning **refuse** —
    the caller has no active company and must return an empty list rather than
    query without a lens.

    Two properties worth stating, because getting either wrong leaks tenants:

    * ``None`` is never a scope object. The return type is what makes the
      obvious mistake — ``list_tenant_scope(request) or <fallback>`` — fail type
      checking instead of quietly reading every tenant, which is exactly what
      the previous ``str | None`` shape allowed via ``or ""``.
    * **A platform admin is scoped like everyone else.** Admin privilege means
      they may *enter* any company — which is what the company switcher is for —
      not that every list silently spans all tenants at once. Without this,
      switching company changed some screens and not others, and an admin
      "inside" one company was shown another company's rows as if they were
      hers. Reaching a specific cross-company resource by id is a separate
      question, and there the admin bypass stays (see ``_require_vm_access``).
    """
    company_id = getattr(request.state, "company_id", "") or ""
    return scope_for_company(company_id) if company_id else None


def may_list_across_companies(request: Request) -> bool:
    """Whether this caller may ask for a cross-tenant listing (ADR-041).

    Only a platform admin, and only when they explicitly ask — never a default.
    This exists so *name resolution* can follow the same authority rule as
    by-id access: an admin already reads and writes any company's resources by
    id, so refusing to turn a name into that id was a lookup obstacle, not a
    security boundary. Listing "what is there" stays scoped
    (:func:`list_tenant_scope`); this only answers "which resource do you
    mean".

    This is the ONE definition of cross-tenant authority in the gateway. It used
    to have a second copy — ``routes/telemetry.py`` decided the same question
    with its own inline ``user_role == "admin"`` — and two literals answering one
    question is how they drift apart.

    For a non-admin the flag is ignored rather than rejected: they cannot use a
    cross-company id anyway (``require_project_permission`` 404s it), so
    honouring it would only move the same failure later and confuse.
    """
    return _is_platform_admin(request)


async def enforce_company_manager(request: Request, company_id: str) -> None:
    """Require platform admin OR Company Manager of ``company_id`` (ADR-041 phase 6).

    Backs the admin tooling (role / permission management): a Company Manager
    administers only their own company; a platform admin administers any.
    Resolution goes through the cached effective-permission set. Denied → 403;
    authz unreachable (cache cold) → fail-closed 403.
    """
    if not await manages_company(request, company_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Company manager access required",
        )


async def manages_company(request: Request, company_id: str) -> bool:
    """Whether the caller is a platform admin or an active Company Manager of ``company_id``.

    A fact, not a gate — for a route whose rule depends on WHO acts as well as on the grant
    (ADR-120: a delegate administers members, not managers). A frozen membership is no
    manager: authz-service reports the flag False when access is disabled.
    """
    return _is_platform_admin(request) or await _is_company_manager(request, company_id)


async def enforce_user_management(request: Request, company_id: str, *, write: bool) -> None:
    """Administer WITHIN ``company_id``: its members and its roles (ADR-041 phase 6, ADR-120).

    A platform admin, a Company Manager of ``company_id``, or a member holding
    ``settings:user_management`` there — ``view`` to read the members, the roles and the
    permission matrix, ``edit`` (``write``) to change them. The grant is read in the TARGET
    company, never the caller's active one: a grant counts where it was given.

    What it does NOT open: the manager flag (``enforce_company_manager``) and the company's own
    lifecycle (``require_platform_admin``). Know what ``edit`` does hand out, though: its
    holder can build a role with every grant the catalog has and assign it to themselves.
    """
    action = "edit" if write else "view"
    await enforce_permission(
        request,
        resource_type="settings",
        feature="user_management",
        action=action,
        company_id=company_id,
        denial_detail=(
            "Administering this company's members and roles needs the User Management · "
            f"{action.capitalize()} permission"
        ),
    )


async def _is_company_manager(request: Request, company_id: str) -> bool:
    """Whether the caller manages ``company_id``, through the cached effective set."""
    user_id = getattr(request.state, "user_id", "") or ""
    eff = await permission_cache.get_effective(
        request.app.state.grpc_pool, user_id, company_id,
    )
    return eff is not None and bool(eff.is_company_manager)


async def may_manage_project(request: Request, project_id: str) -> bool:
    """Whether the caller administers ``project_id`` — a fact, not a gate (ADR-116).

    The same three bypasses ``enforce_project_permission`` and ``permission_cache.check``
    grant (ADR-041): a platform admin, the project's owner, a company manager of the
    project's company. Returned rather than enforced, because the caller decides what it
    permits: moving somebody else's knowledge entry to another branch is an admin's call,
    and graph-service applies it together with the author check it owns.

    What it does NOT do is fail open. A lookup that cannot be answered — project or authz
    unreachable — answers False and logs the cause: an outage must not promote every member
    to somebody allowed to move anybody's entry. The author half still works without it.
    """
    if getattr(request.state, "read_only", False) is True:
        # Administering is the authority to change somebody else's things — the one fact a
        # read-only token must never be granted, even though it rides on the owner's identity.
        return False
    if _is_platform_admin(request):
        return True
    user_id = getattr(request.state, "user_id", "") or ""
    try:
        resp = await request.app.state.grpc_pool.state.get_project(
            GetProjectRequest(id=project_id),
        )
        project = resp.project
        if project.owner_id and project.owner_id == user_id:
            return True
        return bool(project.company_id) and await _is_company_manager(
            request, project.company_id,
        )
    except Exception:  # noqa: BLE001 — degrades to "not an admin", logged with its cause
        logger.warning(
            "could not establish whether user %s administers project %s; treating them as "
            "not an admin", user_id, project_id, exc_info=True,
        )
        return False


async def enforce_permission(
    request: Request,
    *,
    resource_type: str,
    feature: str,
    action: str,
    scope_id: str = "",
    denial_detail: str = "Permission denied",
    company_id: str | None = None,
) -> None:
    """Authorize a non-project ``(resource, feature, action)`` permission (ADR-041).

    Shared core for the ``require_permission`` dependency and for handlers that
    must decide the feature from the request body (e.g. create-project, where the
    ``project_create`` source — ``disk`` vs ``forge`` — depends on the payload).
    Platform admins bypass; otherwise the gateway permission cache decides.
    Denied → 403, with ``denial_detail`` — name the grant, so a person told "no"
    knows what to ask an administrator for.

    ``company_id`` is the company the grant is read IN — the caller's active one unless a
    route administers another (``enforce_user_management``): a grant counts where it was
    given, and a manager's bypass is the manager of THAT company.
    """
    _refuse_a_reader(request, action)
    target = company_id if company_id is not None else getattr(request.state, "company_id", "")
    allowed = await permission_cache.check(
        request.app.state.grpc_pool,
        user_id=getattr(request.state, "user_id", "") or "",
        company_id=target or "",
        is_platform_admin=_is_platform_admin(request),
        resource_type=resource_type,
        scope_id=scope_id,
        feature=feature,
        action=action,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=denial_detail,
        )


def require_permission(
    resource_type: str,
    feature: str,
    action: str,
    *,
    scope_id: str = "",
    denial_detail: str = "Permission denied",
) -> _Dependency:
    """Gate a (non-project) route on a ``(resource, action)`` permission.

    Thin wrapper around :func:`enforce_permission` for ``settings`` /
    ``project_create`` / ``vm`` resources.
    """

    async def _dep(request: Request) -> None:
        await enforce_permission(
            request, resource_type=resource_type, feature=feature,
            action=action, scope_id=scope_id, denial_detail=denial_detail,
        )

    return _dep


async def admit_company_work(request: Request) -> None:
    """Let the gateway extension refuse new work of the caller's active company (ADR-230).

    A platform admin acts across companies, and a caller with no active company has none to be
    refused for: the extension is not asked about either.
    """
    if _is_platform_admin(request):
        return
    company_id = getattr(request.state, "company_id", "") or ""
    if not company_id:
        return
    await installed_extension(request).admit_company_work(company_id)


async def enforce_project_permission(
    request: Request,
    project_id: str,
    *,
    feature: str,
    action: str,
    hide_denial: bool = False,
    denial_detail: str = "Permission denied",
) -> ProtoProject:
    """Authorize a ``project_feature`` action for ``project_id`` (ADR-041).

    Shared core for the route dependency (``project_id`` from the path) and for
    handlers that carry ``project_id`` in the request body (e.g. the enforcement
    tools). Resolves the project, hides cross-company / missing projects as 404
    (existence-hiding), applies the project-owner bypass, then checks the feature
    permission. A project that is in the caller's company but for which they lack
    the permission yields 403 (its existence is not hidden in that case).

    Returns the resolved project so a handler that needs its fields (name,
    owner) does not pay for a second ``GetProject``.

    ``hide_denial`` turns the 403 into a 404 for surfaces that deliberately
    refuse to confirm a project exists (knowledge export/import): there, "exists
    but not yours" and "does not exist" must be indistinguishable.
    """
    if not project_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing project id",
        )
    grpc_pool = request.app.state.grpc_pool

    try:
        resp = await grpc_pool.state.get_project(GetProjectRequest(id=project_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found",
            ) from exc
        raise
    except RuntimeError as exc:
        # Channel acquisition failure (_HealingStubProxy contract, ADR-032) is
        # a dependency outage, not a caller error — 503, not a bare 500.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    project = resp.project
    if not project.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found",
        )
    await authorize_project_permission(
        request, project, feature=feature, action=action,
        hide_denial=hide_denial, denial_detail=denial_detail,
    )
    return project


async def authorize_project_permission(
    request: Request,
    project: ProtoProject,
    *,
    feature: str,
    action: str,
    hide_denial: bool = False,
    denial_detail: str = "Permission denied",
) -> None:
    """The authorization half of :func:`enforce_project_permission`, for a project already read.

    For a handler that has the row in hand and must not fetch it again — or that must answer
    a different question first (``create_task`` hides a project the caller cannot SEE as 404
    before telling one they can see that they may not change it). Same order, same answers:
    another company's project is 404, the owner passes, then the lattice decides, and a denial
    is 403 unless ``hide_denial``.
    """
    _refuse_a_reader(request, action)
    is_admin = _is_platform_admin(request)
    company_id = getattr(request.state, "company_id", "") or ""
    user_id = getattr(request.state, "user_id", "") or ""
    # Cross-company project: hide its existence (404) for non-admins.
    if not is_admin and project.company_id and project.company_id != company_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found",
        )

    is_owner = bool(project.owner_id) and project.owner_id == user_id
    allowed = await permission_cache.check(
        request.app.state.grpc_pool,
        user_id=user_id,
        company_id=company_id,
        is_platform_admin=is_admin,
        resource_type=PROJECT_FEATURE,
        scope_id=project.id,
        feature=feature,
        action=action,
        is_owner=is_owner,
    )
    if not allowed:
        if hide_denial:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found",
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=denial_detail,
        )


def project_visible_from_grants(grants: Iterable[Grant], project_id: str) -> bool:
    """Whether a role-based grant set makes a project visible (ADR-041 phase 6.2).

    A regular member sees a project when at least one of their grants allows a
    ``project_feature`` action on it — either a role tied to the project
    (scope = project_id) or a global role such as Full Access (scope = '*').
    Deny-override still applies per (feature, action): a specific deny that
    cancels a wildcard allow hides the project. Only allow-grants seed the
    candidate set, so the check is proportional to the user's own grants.
    """
    grants = list(grants)
    candidates = {
        (g.feature, g.action)
        for g in grants
        if g.resource_type == PROJECT_FEATURE
        and g.scope_id in (project_id, WILDCARD_SCOPE)
        and g.effect == 1
    }
    return any(
        # permission-key: each (feature, action) is taken from the caller's own grants, so this
        # asks "does anything they hold open the project", not for one named permission
        is_allowed(grants, PROJECT_FEATURE, project_id, feature, action)
        for feature, action in candidates
    )


async def is_project_visible(request: Request, project: object) -> bool:
    """Whether the caller may see ``project`` (ADR-041 phase 6.2 visibility gate).

    Visible to: platform admin, Company Manager, the project owner, a Full
    Access holder, or a member with a role tied to the project. Cross-company
    projects are never visible to non-admins. A frozen tenant (suspended
    company / membership) sees nothing. Mirrors the ``list_vms`` per-item filter
    but derives visibility from the project's own ``project_feature`` grants
    rather than a single canonical grant.

    ``project`` is a betterproto ``Project`` (from get_project / list_projects);
    only ``id``, ``company_id`` and ``owner_id`` are read.
    """
    if _is_platform_admin(request):
        return True
    company_id = getattr(request.state, "company_id", "") or ""
    user_id = getattr(request.state, "user_id", "") or ""
    project_company = getattr(project, "company_id", "") or ""
    if project_company and project_company != company_id:
        return False
    grpc_pool = request.app.state.grpc_pool
    eff = await permission_cache.get_effective(grpc_pool, user_id, company_id)
    if eff is None or not eff.access_enabled:
        return False
    if eff.is_company_manager:
        return True
    owner_id = getattr(project, "owner_id", "") or ""
    if owner_id and owner_id == user_id:
        return True
    return project_visible_from_grants(eff.grants, getattr(project, "id", "") or "")


def require_project_permission(
    feature: str, action: str, *, param: str = "project_id",
) -> _Dependency:
    """Gate a project-scoped route on a ``project_feature`` permission.

    Thin wrapper around :func:`enforce_project_permission` that reads the
    project id from the path parameter ``param``.
    """

    async def _dep(request: Request) -> None:
        await enforce_project_permission(
            request, request.path_params.get(param, ""), feature=feature, action=action,
        )

    return _dep
