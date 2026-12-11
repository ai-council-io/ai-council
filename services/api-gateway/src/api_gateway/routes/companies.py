"""Company-context endpoints — ADR-041, phase 1.5.b.

``GET /companies`` lists the caller's companies; ``POST /companies/switch``
re-mints the access token with a different active company; ``POST
/companies/{id}/members`` adds (or links by email) a user to a company.

Administering a company's members goes through the gateway's permission cache like every
other gate (``enforce_user_management``, ADR-120): a platform admin, a Company Manager of the
TARGET company, or a member holding ``settings:user_management`` there. The manager flag
itself stays with managers (``enforce_company_manager``). This router used to read the manager
flag off its own membership list without looking at the membership's status, so a suspended
manager kept administering the company; reading it from the cache closes that, because a
frozen membership has no effective set.
"""

from __future__ import annotations

import json
import logging

from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    AssignRoleRequest,
    CompanyMember,
    CompanyMembershipView,
    ListCompaniesForUserRequest,
    ListCompaniesRequest,
    ListCompanyMembersRequest,
    ListRoleMembersRequest,
    ListRolesRequest,
    RemoveCompanyMemberRequest,
    UpdateCompanyMemberRequest,
)
from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import (
    AdminSetPasswordRequest,
    BatchGetUsersRequest,
    GetUserByEmailRequest,
    GetUserRequest,
    ListProjectsRequest,
    ListUsersRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateUserRequest as GrpcCreateUserRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateUserRequest as GrpcUpdateUserRequest,
)
from ai_council_shared.tenant_scope import scope_for_company
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.context_delivery import limits_from_settings, load_user, write_limits
from api_gateway.dependencies import (
    enforce_company_manager,
    enforce_user_management,
    manages_company,
)
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.routes.auth import (
    ACTIVE_COMPANY_SETTING,
    _create_access_token,
    _set_preview_access_cookie,
)
from api_gateway.schemas.companies import (
    AddMemberRequest,
    CompaniesResponse,
    CompanyMemberDetail,
    CompanyMembersResponse,
    CompanyProjectsResponse,
    CompanyProjectView,
    CompanyView,
    MemberResponse,
    RoleRef,
    SetMemberPasswordRequest,
    SwitchCompanyRequest,
    SwitchCompanyResponse,
    UpdateMemberRequest,
    UserSearchResponse,
    UserSearchResult,
)
from api_gateway.schemas.users import ContextDeliveryLimits, SetContextDeliveryLimits

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/companies", tags=["companies"])

# What a call the breaker refused (``RuntimeError``) answers with — 503, "not now". A gRPC
# STATUS is a different thing and goes through the shared table (``grpc_error_to_http_text``).
_AUTHZ_UNAVAILABLE = "Authorization service unavailable"
_STATE_UNAVAILABLE = "State service unavailable"


async def _user_memberships(
    grpc_pool: GRPCClientPool, user_id: str,
) -> list[CompanyMembershipView]:
    """Return the caller's company memberships (raises on authz failure)."""
    resp = await grpc_pool.authz.list_companies_for_user(
        ListCompaniesForUserRequest(user_id=user_id),
    )
    return list(resp.memberships)


_MANAGER_TARGET_DENIED = (
    "Suspending, removing or resetting the password of a company manager needs a company manager"
)
_REACH_UNKNOWN = "Cannot tell which companies this account belongs to"


async def _member_of(
    grpc_pool: GRPCClientPool, company_id: str, user_id: str,
) -> CompanyMember | None:
    """``user_id``'s membership row in ``company_id``, or None when they are not a member."""
    try:
        resp = await grpc_pool.authz.list_company_members(
            ListCompanyMembersRequest(company_id=company_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc
    return next((m for m in resp.members if m.user_id == user_id), None)


async def _enforce_standing_change(
    request: Request, company_id: str, user_id: str, *, denied: str = _MANAGER_TARGET_DENIED,
) -> CompanyMember | None:
    """Change a member's standing — suspend, reactivate, remove, reset the password (ADR-120).

    ``user_management:edit`` administers a company's members; its managers are not the
    delegate's to act on. One who could suspend, remove or re-key a manager could take the
    company from the people who delegated to them — a password reset hands the manager's
    account over outright. So a target who manages the company needs a caller who does too.

    Returns the target's membership row (None when they are not a member), looked up once for
    the caller that needs it.
    """
    await enforce_user_management(request, company_id, write=True)
    target = await _member_of(request.app.state.grpc_pool, company_id, user_id)
    if (
        target is not None
        and target.is_company_manager
        and not await manages_company(request, company_id)
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=denied)
    return target


async def _refuse_an_account_reaching_past(
    grpc_pool: GRPCClientPool, company_id: str, user_id: str,
) -> None:
    """Refuse re-keying an account whose reach is wider than ``company_id``.

    A platform admin's account reaches everything; a member of another company reaches that
    company. The other companies are not named in the refusal: which companies a person
    belongs to is theirs, not this company's administrators'.
    """
    try:
        user = (await grpc_pool.state.get_user(GetUserRequest(id=user_id))).user
        memberships = await _user_memberships(grpc_pool, user_id)
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc, fallback=_REACH_UNKNOWN) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_REACH_UNKNOWN,
        ) from exc
    if (user.role or "user") == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This is a platform admin's account; only a platform admin can reset its password",
        )
    if any(m.company.id != company_id for m in memberships):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "This account also belongs to another company, and one password serves all of "
                "them; only a platform admin can reset it"
            ),
        )


async def _company_role_ids(grpc_pool: GRPCClientPool, company_id: str) -> set[str]:
    """The set of (non-deleted) role ids defined in ``company_id``."""
    resp = await grpc_pool.authz.list_roles(ListRolesRequest(company_id=company_id))
    return {r.id for r in resp.roles}


async def _member_roles_map(
    grpc_pool: GRPCClientPool, company_id: str,
) -> dict[str, list[RoleRef]]:
    """Map ``user_id`` → assigned company roles, resolved once per company.

    Walks the company's roles and their member lists (O(#roles) authz calls, not
    per-member), inverting into a user→roles map so the members table can render
    role-name chips directly.
    """
    roles_resp = await grpc_pool.authz.list_roles(
        ListRolesRequest(company_id=company_id),
    )
    mapping: dict[str, list[RoleRef]] = {}
    for role in roles_resp.roles:
        ref = RoleRef(id=role.id, name=role.name)
        members = await grpc_pool.authz.list_role_members(
            ListRoleMembersRequest(role_id=role.id),
        )
        for uid in members.user_ids:
            mapping.setdefault(uid, []).append(ref)
    return mapping


@router.get("", response_model=CompaniesResponse)
async def list_my_companies(request: Request) -> CompaniesResponse:
    """List the companies the caller may switch into.

    A platform admin sits *outside* companies and may enter any of them, so we
    return **all** live companies for them (not a membership subset) — this backs
    the all-companies header switcher and the admin view of the Access screen.
    A regular user gets only the companies they are a member of.
    """
    grpc_pool = request.app.state.grpc_pool
    active = getattr(request.state, "company_id", "") or ""

    if request.state.user_role == "admin":
        try:
            resp = await grpc_pool.authz.list_companies(
                ListCompaniesRequest(offset=0, limit=500, include_deleted=False),
            )
        except GRPCError as exc:
            raise grpc_error_to_http_text(exc) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=_AUTHZ_UNAVAILABLE,
            ) from exc
        # The admin is not a "member" — is_company_manager is irrelevant to their
        # (bypassing) access; expose it false and let the client treat admin as
        # all-access.
        companies = [
            CompanyView(
                id=c.id, name=c.name, slug=c.slug or "",
                is_company_manager=False, member_status="active",
            )
            for c in resp.companies
        ]
        return CompaniesResponse(companies=companies, active_company_id=active)

    try:
        memberships = await _user_memberships(grpc_pool, request.state.user_id)
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc
    companies = [
        CompanyView(
            id=m.company.id,
            name=m.company.name,
            slug=m.company.slug,
            is_company_manager=m.is_company_manager,
            member_status=m.member_status,
        )
        for m in memberships
    ]
    return CompaniesResponse(
        companies=companies,
        active_company_id=active,
    )


@router.post("/switch", response_model=SwitchCompanyResponse)
async def switch_company(
    request: Request, body: SwitchCompanyRequest, response: Response,
) -> SwitchCompanyResponse:
    """Re-mint the access token with a different active company, and remember it.

    The caller must be a member of the target company (platform admins may
    switch to any). The refresh token is unchanged.

    The choice is **persisted** to the user's settings, so it survives the
    access-token TTL: every token mint (login and refresh) reads it back as the
    preferred company. Without that the switch lasted exactly one token and the
    user was silently returned to the membership tiebreak — the frontend was
    expected to re-switch after each refresh (phase 5), which no other client, and no
    non-browser caller, would do.
    """
    grpc_pool = request.app.state.grpc_pool
    role = request.state.user_role
    try:
        memberships = await _user_memberships(grpc_pool, request.state.user_id)
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc
    member_ids = {m.company.id for m in memberships}
    if body.company_id not in member_ids and role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not a member of the requested company",
        )
    token = _create_access_token(
        request.state.user_id,
        request.state.user_email,
        role,
        company_id=body.company_id,
    )
    # Best-effort: the switch itself has already succeeded and the token is
    # minted. A settings write that fails costs persistence across the TTL, not
    # this switch, so it must not turn a successful switch into an error.
    # state-service merges settings patches, so this leaves draft_mode intact.
    try:
        await grpc_pool.state.update_user(
            GrpcUpdateUserRequest(
                id=request.state.user_id,
                settings_json=json.dumps(
                    {ACTIVE_COMPANY_SETTING: body.company_id},
                ),
            ),
        )
    except (RuntimeError, GRPCError):
        logger.warning(
            "could not persist active company %s for %s; the switch holds for "
            "this token only",
            body.company_id,
            request.state.user_id,
        )
    _set_preview_access_cookie(response, token)
    return SwitchCompanyResponse(access_token=token, company_id=body.company_id)


@router.post("/{company_id}/members", response_model=MemberResponse, status_code=201)
async def add_member(
    request: Request, company_id: str, body: AddMemberRequest,
) -> MemberResponse:
    """Add a user to a company, creating them if the email is unknown."""
    grpc_pool = request.app.state.grpc_pool
    if body.is_company_manager:
        # The same rule as the PATCH below: appointing a manager stays with managers, through
        # whichever door it is asked (ADR-120).
        await enforce_company_manager(request, company_id)
    else:
        await enforce_user_management(request, company_id, write=True)

    try:
        found = await grpc_pool.state.get_user_by_email(
            GetUserByEmailRequest(email=body.email),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_STATE_UNAVAILABLE,
        ) from exc

    if found.found:
        target_user_id = found.user.id
    else:
        if not body.password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="password is required to create a new user",
            )
        try:
            created = await grpc_pool.state.create_user(
                GrpcCreateUserRequest(
                    email=body.email,
                    name=body.name or body.email.split("@")[0],
                    password=body.password,
                    role="user",
                ),
            )
        except GRPCError as exc:
            if exc.status == GRPCStatus.ALREADY_EXISTS:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Email already registered",
                ) from exc
            if exc.status == GRPCStatus.RESOURCE_EXHAUSTED:
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail=str(exc.message) or "User limit reached",
                ) from exc
            raise
        target_user_id = created.user.id

    try:
        resp = await grpc_pool.authz.add_company_member(
            AddCompanyMemberRequest(
                company_id=company_id,
                user_id=target_user_id,
                is_company_manager=body.is_company_manager,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Company not found: {company_id}",
            ) from exc
        raise
    member = resp.member

    # Assign the requested company roles in the same flow. Only roles that belong
    # to this company are honoured (a role id from another company is ignored, not
    # an error) — the membership is already created, so a stray id shouldn't fail
    # the whole "add user" action.
    if body.role_ids:
        actor = getattr(request.state, "user_id", "") or ""
        valid = await _company_role_ids(grpc_pool, company_id)
        for role_id in body.role_ids:
            if role_id not in valid:
                continue
            try:
                await grpc_pool.authz.assign_role(
                    AssignRoleRequest(
                        role_id=role_id, user_id=target_user_id, actor_user_id=actor,
                    ),
                )
            except GRPCError:
                logger.exception(
                    "Failed to assign role %s to user %s in company %s",
                    role_id, target_user_id, company_id,
                )

    return MemberResponse(
        user_id=member.user_id,
        company_id=member.company_id,
        is_company_manager=member.is_company_manager,
        status=member.status,
    )


@router.get("/{company_id}/members", response_model=CompanyMembersResponse)
async def list_members(request: Request, company_id: str) -> CompanyMembersResponse:
    """List a company's members with their user details resolved.

    Combines authz membership (the manager flag + status) with state-service user
    details (email + name) via a single ``BatchGetUsers`` call — no per-member
    fan-out. Only the company's own members are returned; the batch lookup is an
    internal resolution step, never exposed to the caller.
    """
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=False)

    try:
        members_resp = await grpc_pool.authz.list_company_members(
            ListCompanyMembersRequest(company_id=company_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc

    members = list(members_resp.members)
    user_ids = [m.user_id for m in members]
    details: dict[str, tuple[str, str]] = {}
    if user_ids:
        try:
            users_resp = await grpc_pool.state.batch_get_users(
                BatchGetUsersRequest(ids=user_ids),
            )
        except GRPCError as exc:
            raise grpc_error_to_http_text(exc) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=_STATE_UNAVAILABLE,
            ) from exc
        details = {u.id: (u.email, u.name) for u in users_resp.users}

    try:
        roles_by_user = await _member_roles_map(grpc_pool, company_id)
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc

    return CompanyMembersResponse(
        members=[
            CompanyMemberDetail(
                user_id=m.user_id,
                email=details.get(m.user_id, ("", ""))[0],
                name=details.get(m.user_id, ("", ""))[1],
                is_company_manager=m.is_company_manager,
                status=m.status,
                roles=roles_by_user.get(m.user_id, []),
            )
            for m in members
        ],
    )


@router.patch("/{company_id}/members/{user_id}", response_model=MemberResponse)
async def update_member(
    request: Request, company_id: str, user_id: str, body: UpdateMemberRequest,
) -> MemberResponse:
    """Update a membership inline — Manager toggle and/or active/suspend status."""
    grpc_pool = request.app.state.grpc_pool
    if body.is_company_manager is not None:
        # Appointing or removing a manager stays with managers: a delegate who could set the
        # flag could appoint themselves out of every limit their grant sets (ADR-120).
        await enforce_company_manager(request, company_id)
    else:
        await _enforce_standing_change(request, company_id, user_id)
    try:
        resp = await grpc_pool.authz.update_company_member(
            UpdateCompanyMemberRequest(
                company_id=company_id,
                user_id=user_id,
                is_company_manager=body.is_company_manager,
                status=body.status,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Member not found",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc.message),
            ) from exc
        raise
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc
    member = resp.member
    return MemberResponse(
        user_id=member.user_id,
        company_id=member.company_id,
        is_company_manager=member.is_company_manager,
        status=member.status,
    )


@router.get("/{company_id}/user-search", response_model=UserSearchResponse)
async def search_users(
    request: Request, company_id: str, q: str = Query(""),
) -> UserSearchResponse:
    """Search all users by email/name to link an existing account to the company.

    The ``company_id`` path is the authorization context (manager-of-company or
    platform admin); results deliberately span **all** users so an existing
    account from another company can be picked. Matching is a gateway-side
    substring filter over a page of users, capped to a short candidate list.
    """
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=True)
    term = q.strip().lower()
    try:
        resp = await grpc_pool.state.list_users(
            ListUsersRequest(pagination=Pagination(page=1, page_size=500)),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_STATE_UNAVAILABLE,
        ) from exc
    # Only surface users who are NOT already members of this company — the picker
    # exists to bring in someone new (e.g. from another company); re-adding an
    # existing member is a no-op and would only confuse.
    try:
        members_resp = await grpc_pool.authz.list_company_members(
            ListCompanyMembersRequest(company_id=company_id),
        )
        member_ids = {m.user_id for m in members_resp.members}
    except (RuntimeError, GRPCError):
        member_ids = set()
    results: list[UserSearchResult] = []
    for u in resp.users:
        if u.id in member_ids:
            continue
        name = u.name or ""
        if term and term not in u.email.lower() and term not in name.lower():
            continue
        results.append(UserSearchResult(id=u.id, email=u.email, name=name))
        if len(results) >= 20:
            break
    return UserSearchResponse(users=results)


@router.delete("/{company_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(request: Request, company_id: str, user_id: str) -> None:
    """Remove (soft) a user from a company. Their access is revoked immediately."""
    grpc_pool = request.app.state.grpc_pool
    await _enforce_standing_change(request, company_id, user_id)
    try:
        await grpc_pool.authz.remove_company_member(
            RemoveCompanyMemberRequest(
                company_id=company_id,
                user_id=user_id,
                actor_user_id=getattr(request.state, "user_id", "") or "",
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Member not found",
            ) from exc
        raise
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_AUTHZ_UNAVAILABLE,
        ) from exc

    await _deactivate_if_orphaned(grpc_pool, user_id)


async def _deactivate_if_orphaned(grpc_pool: GRPCClientPool, user_id: str) -> None:
    """Enforce the "≥1 company" invariant after a membership is removed.

    A regular user with no remaining active membership must not linger as a
    company-less account (only the single platform super-admin lives outside
    companies), so we deactivate them. Best-effort: failures here never surface
    to the caller — the membership removal already succeeded.
    """
    try:
        remaining = await _user_memberships(grpc_pool, user_id)
    except (RuntimeError, GRPCError):
        return
    if remaining:
        return
    try:
        user_resp = await grpc_pool.state.get_user(GetUserRequest(id=user_id))
    except (RuntimeError, GRPCError):
        return
    # Never deactivate the platform super-admin (they legitimately have no
    # membership), and skip if already inactive.
    if (user_resp.user.role or "user") == "admin" or not user_resp.user.is_active:
        return
    try:
        await grpc_pool.state.update_user(
            GrpcUpdateUserRequest(id=user_id, is_active=False),
        )
    except (RuntimeError, GRPCError):
        logger.exception("Failed to deactivate orphaned user %s", user_id)


@router.get("/{company_id}/projects", response_model=CompanyProjectsResponse)
async def list_company_projects(
    request: Request, company_id: str,
) -> CompanyProjectsResponse:
    """List a company's projects for the Access-screen projects table (phase 6.2).

    Gated like the rest of the company's administration (``enforce_user_management``:
    platform admin, Company Manager, or ``settings:user_management:view`` in
    ``company_id``) — this is the administrator's view of *every* project in the
    company (used to attach roles to projects), independent of the caller's own
    per-project visibility.
    """
    grpc_pool = request.app.state.grpc_pool
    await enforce_user_management(request, company_id, write=False)
    try:
        resp = await grpc_pool.state.list_projects(
            ListProjectsRequest(
                pagination=Pagination(page=1, page_size=500),
                # The company being administered IS the lens here, and the
                # caller has already been proved to administer it above.
                scope=scope_for_company(company_id),
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_STATE_UNAVAILABLE,
        ) from exc
    return CompanyProjectsResponse(
        projects=[
            CompanyProjectView(id=p.id, name=p.name, owner_id=p.owner_id or "")
            for p in resp.projects
        ],
    )


@router.post(
    "/{company_id}/members/{user_id}/set-password",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def set_member_password(
    request: Request, company_id: str, user_id: str, body: SetMemberPasswordRequest,
) -> Response:
    """Reset a member's password (whoever administers the company's members, ADR-041/120).

    Company-scoped for authorization — the caller must administer ``company_id``'s
    members and the target must be a member of it — but the password is the ACCOUNT's,
    and an account can reach past this company. So besides the standing rule every
    member action follows (a manager is acted on by managers), an account that belongs
    to another company too, or is a platform admin's, is re-keyed by a platform admin
    only: from here it would hand this company's administrators that reach. No
    old-password check; the actor is trusted after the gate.
    """
    grpc_pool = request.app.state.grpc_pool
    target = await _enforce_standing_change(request, company_id, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    if getattr(request.state, "user_role", "user") != "admin":
        await _refuse_an_account_reaching_past(grpc_pool, company_id, user_id)
    try:
        resp = await grpc_pool.state.admin_set_password(
            AdminSetPasswordRequest(user_id=user_id, new_password=body.new_password),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_STATE_UNAVAILABLE,
        ) from exc
    if not resp.success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=resp.error_detail or "Failed to set password",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- A member's context-delivery limits (ADR-149) ---

_MANAGER_LIMITS_DENIED = "Changing a company manager's context-delivery limits needs a company manager"
_ADMIN_LIMITS_DENIED = (
    "This is a platform admin's account; only a platform admin can change its context-delivery "
    "limits"
)


@router.get(
    "/{company_id}/members/{user_id}/context-delivery", response_model=ContextDeliveryLimits,
)
async def get_member_context_delivery(
    request: Request, company_id: str, user_id: str,
) -> ContextDeliveryLimits:
    """A member's context-delivery limits, for whoever administers the company's members."""
    await enforce_user_management(request, company_id, write=False)
    grpc_pool = request.app.state.grpc_pool
    if await _member_of(grpc_pool, company_id, user_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    user = await load_user(grpc_pool, user_id)
    return limits_from_settings(str(getattr(user, "settings_json", "") or ""))


@router.put(
    "/{company_id}/members/{user_id}/context-delivery", response_model=ContextDeliveryLimits,
)
async def put_member_context_delivery(
    request: Request, company_id: str, user_id: str, body: SetContextDeliveryLimits,
) -> ContextDeliveryLimits:
    """Set a member's limits: the rule every action on a member follows (ADR-120).

    ``user_management:edit`` in this company, a manager's limits set by a manager, and a platform
    admin's account left to platform admins — the limits are the ACCOUNT's, and that account's
    reach is not this company's to steer. An account that also belongs to another company is
    deliberately NOT refused, unlike a password reset: a limit only narrows what the hooks push
    into that person's context, it hands nobody any reach, and the person sees and can change it
    in their own Profile.
    """
    grpc_pool = request.app.state.grpc_pool
    target = await _enforce_standing_change(
        request, company_id, user_id, denied=_MANAGER_LIMITS_DENIED,
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    if getattr(request.state, "user_role", "user") != "admin":
        user = await load_user(grpc_pool, user_id)
        if (getattr(user, "role", "") or "user") == "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_ADMIN_LIMITS_DENIED)
    return await write_limits(grpc_pool, user_id, body)
