from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    GetCompanyRequest,
    ListCompaniesForUserRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    AuthenticateUserRequest,
    GetTaskRequest,
    GetUserByEmailRequest,
    HasAnyUsersRequest,
)
from fastapi import APIRouter, HTTPException, Request, Response, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.authz_cache import permission_cache
from api_gateway.config import settings
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.middleware.login_limits import admit_sign_in, count_failed_sign_in
from api_gateway.middleware.rate_limit import limiter, refresh_rate_limit_key
from api_gateway.schemas.auth import (
    AuthResponse,
    EffectivePermissionItem,
    LoginRequest,
    MePermissionsResponse,
    SetupStatusResponse,
    UserInfo,
    WhoAmIResponse,
)
from api_gateway.token_store import (
    create_refresh_token,
    revoke_refresh_token,
    rotate_refresh_token,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

REFRESH_COOKIE = "refresh_token"
# Access-token cookie for preview-URL auth gate (T10.3).  Carries the
# same JWT that the UI puts in localStorage + Authorization header,
# but as a cookie scoped to the parent domain so cross-subdomain
# preview requests (`<task-id>.preview.<domain>`) can carry it.
# Read by ``/api/v1/auth/preview-check`` via Caddy's forward_auth.
PREVIEW_ACCESS_COOKIE = "ai_council_access"


def _extract_draft_mode(settings_json: str) -> bool:
    """Extract draft_mode from user settings JSON string."""
    if not settings_json:
        return False
    try:
        return bool(json.loads(settings_json).get("draft_mode", False))
    except (json.JSONDecodeError, TypeError, AttributeError):
        return False


# Key under which ``POST /companies/switch`` persists the user's chosen active
# company (state-service merges settings patches, so it coexists with
# ``draft_mode``).  Read back on every token mint so a switch outlives the
# access-token TTL.
ACTIVE_COMPANY_SETTING = "active_company_id"


def _extract_active_company(settings_json: str) -> str:
    """Extract the user's persisted active company, or "" if none is stored.

    Tolerant by design: the value is a hint used to *prefer* a company the
    caller is then re-authorised against, never an authorisation input. Junk in
    the settings blob must degrade to "no preference", not break login.
    """
    if not settings_json:
        return ""
    try:
        stored = json.loads(settings_json).get(ACTIVE_COMPANY_SETTING, "")
    except (json.JSONDecodeError, TypeError, AttributeError):
        return ""
    return stored if isinstance(stored, str) else ""


def _create_access_token(
    user_id: str, email: str, role: str = "user", *, draft_mode: bool = False,
    company_id: str = "",
) -> str:
    """Create short-lived JWT access token (10 min default).

    The ``type="session"`` claim was introduced in T3.1 (ADR-025) to
    distinguish interactive browser sessions from ``vm_agent`` tokens
    issued by the Developer VMs flow (T3.3). Every token minted here is
    a session token — the agent path uses :func:`_create_vm_agent_token`.

    ``company_id`` (ADR-041, phase 1.5) carries the user's active company so
    AuthMiddleware can stamp ``request.state.company_id`` and downstream
    routes scope by tenant. Empty string until the user has a membership.
    """
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "type": "session",
        "draft_mode": draft_mode,
        "company_id": company_id,
        "exp": datetime.now(UTC)
        + timedelta(minutes=settings.jwt_expiration_minutes),
        "iat": datetime.now(UTC),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def _membership_is_usable(view: Any) -> bool:  # noqa: ANN401 — betterproto view
    """True when a membership can serve as the active company.

    A suspended company (or a suspended membership in it) freezes access for its
    members — landing there means every company-scoped read comes back empty
    right after login, which reads as "my data is gone" rather than "this tenant
    is frozen". Prefer a company the user can actually work in.
    """
    company = getattr(view, "company", None)
    if company is None or not getattr(company, "id", ""):
        return False
    if (getattr(company, "status", "") or "active") != "active":
        return False
    return (getattr(view, "member_status", "") or "active") == "active"


def _oldest_first(view: Any) -> tuple[int, str]:  # noqa: ANN401 — betterproto view
    """Sort key making the fallback choice stable and total.

    Oldest company first, ties broken by id. Deliberately computed here rather
    than taken as ``memberships[0]``: authz orders that list ``created_at DESC``
    for the header switcher's UI, and inheriting a *display* ordering as the
    *scope* decision is what let a newly created company relocate existing users
    on their next login. Age is stable — a new company never displaces it.
    """
    created = getattr(getattr(view, "company", None), "created_at", None)
    return (int(getattr(created, "seconds", 0) or 0), getattr(view.company, "id", ""))


async def _company_is_active(grpc_pool: GRPCClientPool, company_id: str) -> bool:
    """True when ``company_id`` exists and is not suspended/deleted.

    Swallows its own transport failures: this lookup only *enriches* the choice
    for a platform admin. Letting it raise would discard the membership list we
    already fetched successfully and drop the user into the default company —
    a strictly worse answer than the stable fallback we can still compute.
    Cannot confirm ⇒ do not honour the preference.
    """
    try:
        resp = await grpc_pool.authz.get_company(
            GetCompanyRequest(id=company_id),
        )
    except (RuntimeError, GRPCError):
        logger.warning(
            "could not verify preferred company %s; ignoring the preference",
            company_id,
        )
        return False
    company = resp.company
    return bool(getattr(company, "id", "")) and company.status == "active"


async def _resolve_active_company(
    grpc_pool: GRPCClientPool, user_id: str, role: str, *, preferred: str = "",
) -> str:
    """Resolve the user's active company, auto-enrolling into the default one.

    Login auto-enroll (ADR-041, phase 1.5): a user with no company membership is
    added to the default company; an ``admin`` becomes its Company Manager.

    Otherwise, in order:

    1. ``preferred`` — the company the user last switched into, persisted in
       their settings by ``POST /companies/switch``. Honoured when it is a
       usable membership; for a platform admin, also when it is merely an
       active company (admins may switch into any tenant, and demanding
       membership here would evict them on the next token refresh, mid-audit).
    2. the oldest usable membership — a *stable* fallback, see
       :func:`_oldest_first`.
    3. the default company.

    Fail-soft: if authz is unreachable this returns the default company rather
    than failing login — company context is not an enforcement gate (that is
    fail-closed at permission checks, ADR-041 §3.7), so login must stay up.
    """
    default = settings.default_company_id
    try:
        resp = await grpc_pool.authz.list_companies_for_user(
            ListCompaniesForUserRequest(user_id=user_id),
        )
        memberships = list(resp.memberships)
        if not memberships:
            await grpc_pool.authz.add_company_member(
                AddCompanyMemberRequest(
                    company_id=default,
                    user_id=user_id,
                    is_company_manager=(role == "admin"),
                    # ADR-041 phase 10.1.b: self-enrolment at login → actor is the user.
                    actor_user_id=user_id,
                ),
            )
            return default

        usable = [m for m in memberships if _membership_is_usable(m)]
        if preferred:
            if preferred in {m.company.id for m in usable}:
                return preferred
            # Platform admins operate across tenants; keep them where they
            # navigated to, provided that tenant is still active.
            if role == "admin" and await _company_is_active(grpc_pool, preferred):
                return preferred

        if usable:
            return min(usable, key=_oldest_first).company.id
        # Every membership is frozen — the default company is a better landing
        # spot than a tenant we just judged unusable.
        return default
    except (RuntimeError, GRPCError):
        logger.warning(
            "authz unavailable resolving active company for %s; using default",
            user_id,
        )
        return default


async def access_token_for(grpc_pool: GRPCClientPool, user: Any) -> str:  # noqa: ANN401 — state UserInfo
    """The access token a sign-in hands ``user``: its role, draft mode and active company.

    The one place a session is minted for a person — login and the operator's command on the
    Council host (:mod:`api_gateway.operator_session`) both call it, so the two cannot drift.
    """
    role = user.role or "user"
    company_id = await _resolve_active_company(
        grpc_pool, user.id, role, preferred=_extract_active_company(user.settings_json),
    )
    return _create_access_token(
        user.id, user.email, role,
        draft_mode=_extract_draft_mode(user.settings_json), company_id=company_id,
    )


def _create_vm_agent_token(
    *,
    user_id: str,
    vm_id: str,
    jti: str,
    scopes: list[str],
    expires_at: datetime,
) -> str:
    """Encode a long-lived agent JWT (T3.3.b, ADR-025).

    The ``jti`` value is minted by ``state-service.CreateDeveloperVM``
    (T3.3.a): the ledger row stored there is the source of truth for
    revocation. api-gateway only holds the signing key and encodes — it
    MUST NOT ship a `jti` it didn't get back from state-service, or the
    revocation ledger and the token would diverge.

    Scopes go into a dedicated claim so future route gates can compare
    without round-tripping to the DB. ``sub`` carries the owning user_id
    (not the VM id) so existing AuthMiddleware plumbing that stamps
    ``request.state.user_id`` keeps working — per-VM checks read
    ``request.state.vm_id`` (T3.1).

    ``iat`` is explicit so ledger queries that want to tie a token to
    an issuance window can do so without re-parsing the JWT from the row.

    There is deliberately no ``draft_mode`` claim, so a task agent never writes
    drafts whatever its owner's Draft Mode says (ADR-167): its knowledge already
    stays on the task's branch until merged, and the Profile page promises this.
    Pinned by ``tests/unit/api_gateway/test_a_task_agent_writes_no_drafts.py``.
    """
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "type": "vm_agent",
        "vm_id": vm_id,
        "jti": jti,
        "scopes": list(scopes),
        "iat": now,
        "exp": expires_at,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def _set_refresh_cookie(response: Response, token: str) -> None:
    """Set refresh token as httpOnly secure cookie."""
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        max_age=settings.refresh_token_ttl_days * 86400,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,  # True when served over HTTPS (T10.2)
        path="/api/v1/auth",  # Only sent to auth endpoints
    )


def _clear_refresh_cookie(response: Response) -> None:
    """Clear refresh token cookie."""
    response.delete_cookie(
        key=REFRESH_COOKIE,
        path="/api/v1/auth",
    )


def _set_preview_access_cookie(response: Response, token: str) -> None:
    """Set access-token cookie for preview-URL auth gate (T10.3).

    Domain scope: when ``settings.preview_cookie_domain`` is non-empty
    (production with shared parent domain like ``.council.example``),
    the cookie is sent on all subdomains including
    ``*.preview.council.example``.  When unset (default for local
    dev where main UI lives on ``localhost`` and previews on
    ``*.preview.localhost`` — two effectively-separate cookie scopes
    in browsers), the cookie is set with default scope (the gateway
    host) and the preview gate does NOT see it; local-dev previews
    can be served without auth via Caddy bypass or with manual token
    injection per request.  Document tested deployment recipes in
    the operator runbook.
    """
    # Explicit kwargs (not dict-spread) so pyright can verify each
    # parameter's type narrowing.  ``domain`` is the only optional
    # one — passing ``None`` is explicit «no domain attribute», which
    # is exactly the default-scope behaviour we want for local dev.
    response.set_cookie(
        key=PREVIEW_ACCESS_COOKIE,
        value=token,
        max_age=settings.jwt_expiration_minutes * 60,
        httponly=True,
        # SameSite=lax so cross-subdomain GET navigations (operator
        # clicks preview link → browser follows) carry the cookie.
        # `strict` would drop the cookie on the first cross-site
        # nav and the preview would always return 401.
        samesite="lax",
        secure=settings.cookie_secure,  # True when served over HTTPS (T10.2)
        path="/",
        domain=settings.preview_cookie_domain or None,
    )


def _clear_preview_access_cookie(response: Response) -> None:
    """Clear the preview access-token cookie on logout."""
    response.delete_cookie(
        key=PREVIEW_ACCESS_COOKIE,
        path="/",
        domain=settings.preview_cookie_domain or None,
    )


async def _authenticated(request: Request, body: LoginRequest) -> Any:  # noqa: ANN401 — state AuthenticateUserResponse
    """state-service's answer for ``body``, asked only once the sign-in limits let it through.

    A refused password is counted against this e-mail from this address (OC-6.11); a disabled
    account is not — its password was right.
    """
    admit_sign_in(request, body.email)
    try:
        resp = await request.app.state.grpc_pool.state.authenticate_user(
            AuthenticateUserRequest(email=body.email, password=body.password)
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.exception("gRPC error during login")
        raise grpc_error_to_http_text(exc) from exc

    if not resp.authenticated:
        detail = resp.error_detail or "Invalid email or password"
        if "disabled" in detail.lower():
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
        count_failed_sign_in(request, body.email)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)
    return resp


@router.post("/login", response_model=AuthResponse)
async def login(request: Request, body: LoginRequest, response: Response) -> AuthResponse:
    """Authenticate with email and password.

    Returns access token in body + refresh token in httpOnly cookie.
    """
    grpc_pool = request.app.state.grpc_pool
    resp = await _authenticated(request, body)

    role = resp.user.role or "user"
    draft_mode = _extract_draft_mode(resp.user.settings_json)
    # Lands the user back in the company they last worked in, not wherever the
    # membership tiebreak happens to point this week.
    access_token = await access_token_for(grpc_pool, resp.user)
    refresh_token = await create_refresh_token(resp.user.id, resp.user.email)
    _set_refresh_cookie(response, refresh_token)
    _set_preview_access_cookie(response, access_token)

    return AuthResponse(
        access_token=access_token,
        user=UserInfo(
            id=resp.user.id, email=resp.user.email, name=resp.user.name,
            role=role, draft_mode=draft_mode,
        ),
    )


@router.post("/refresh", response_model=AuthResponse)
@limiter.limit(
    settings.refresh_rate_limit, key_func=refresh_rate_limit_key,
)
async def refresh(request: Request, response: Response) -> AuthResponse:
    """Rotate refresh token and issue new access + refresh tokens.

    Rate-limited per SESSION (ADR-028 backlog item "ADR-031"). On 2026-08-10 one
    browser tab holding an access token with no refresh cookie sent 29 881
    requests here in three minutes — ~166/s, all 401 — for hours, at ~48 % of a
    core. The client bug (a proactive refresh that rescheduled itself with zero
    delay after each failure) is fixed too, but this endpoint must not depend on
    every client being correct.

    Keyed on the refresh cookie rather than the source address: behind the UI's
    nginx every user shares one address, so a per-IP bound would have thrown 429
    at everybody because of one bad tab. See ``refresh_rate_limit_key``.

    Reads the refresh token from httpOnly cookie.
    On success: new access token in body, new refresh token in cookie.
    On reuse detection: revokes entire token family, returns 401.
    """
    raw_token = request.cookies.get(REFRESH_COOKIE)
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No refresh token provided",
        )

    result = await rotate_refresh_token(raw_token)
    if result is None:
        _clear_refresh_cookie(response)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked refresh token. Please login again.",
        )

    # Fetch user to get current role and settings
    grpc_pool = request.app.state.grpc_pool
    role = "user"
    name = result["email"].split("@")[0]
    draft_mode = False
    preferred_company = ""
    try:
        user_resp = await grpc_pool.state.get_user_by_email(
            GetUserByEmailRequest(email=result["email"])
        )
        if user_resp.found:
            # ADR-041 phase 4.2: a deactivated user must not be handed a fresh access
            # token. Access tokens are short-lived (jwt_expiration_minutes), so
            # enforcing is_active here locks a deactivated user out within one TTL
            # without the stateless JWT path paying a per-request state round-trip.
            # Kill the just-rotated family + cookie so the session is fully gone.
            if not user_resp.user.is_active:
                await revoke_refresh_token(result["new_token"])
                _clear_refresh_cookie(response)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Account is deactivated. Please contact an administrator.",
                )
            role = user_resp.user.role or "user"
            name = user_resp.user.name
            draft_mode = _extract_draft_mode(user_resp.user.settings_json)
            preferred_company = _extract_active_company(user_resp.user.settings_json)
    except HTTPException:
        # is_active rejection above — propagate, never fall through to defaults.
        raise
    except Exception:
        logger.warning("Failed to fetch user during refresh, using defaults")

    # Refresh must PRESERVE the active company. Re-resolving without the
    # preference silently relocated the user every access-token TTL, which made
    # `POST /companies/switch` outlive nothing and looked like the tenant
    # spontaneously reverting mid-session.
    company_id = await _resolve_active_company(
        grpc_pool, result["user_id"], role, preferred=preferred_company,
    )
    access_token = _create_access_token(
        result["user_id"], result["email"], role, draft_mode=draft_mode, company_id=company_id,
    )
    _set_refresh_cookie(response, result["new_token"])
    _set_preview_access_cookie(response, access_token)

    return AuthResponse(
        access_token=access_token,
        user=UserInfo(
            id=result["user_id"],
            email=result["email"],
            name=name,
            role=role,
            draft_mode=draft_mode,
        ),
    )


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    """Revoke refresh token and clear cookie."""
    raw_token = request.cookies.get(REFRESH_COOKIE)
    if raw_token:
        await revoke_refresh_token(raw_token)
    _clear_refresh_cookie(response)
    _clear_preview_access_cookie(response)
    return {"detail": "Logged out"}


# Headers the Caddy forward-auth handler sets to the original preview
# host ``<task_id>.<preview_domain>`` (``X-Forwarded-Host`` explicitly,
# ``Host`` as a fallback for direct calls / tests).  The leftmost DNS
# label is the task_id used to register the per-task Caddy route, so it
# round-trips to ``state.GetTask``.
_PREVIEW_HOST_HEADERS = ("x-forwarded-host", "host")


def _extract_task_id_from_host(request: Request) -> str:
    """Recover the task_id from the forwarded preview host (T10.3.followup-a).

    Returns the leftmost DNS label of the first present host header, or
    ``""`` when none is present / the label is empty.  Any ``:port``
    suffix is stripped first.
    """
    for header in _PREVIEW_HOST_HEADERS:
        value = request.headers.get(header)
        if value:
            label = value.split(":", 1)[0].split(".", 1)[0].strip()
            if label:
                return label
    return ""


@router.get("/preview-check")
async def preview_check(request: Request) -> Response:
    """Forward-auth endpoint for the Caddy preview-URL gate (T10.3 + followup-a).

    Caddy's forward-auth handler issues a ``GET`` here before proxying a
    preview-subdomain request to the dev-server.  Two gates, in order:

      1. **Authentication** — a valid ``ai_council_access`` cookie (set by
         /login + /refresh).  Missing / invalid / expired → ``401``.
      2. **Per-task ownership** (followup-a) — the caller must own the task
         whose preview they are accessing, or be an admin.  The task_id is
         the leftmost label of ``X-Forwarded-Host``
         (``<task_id>.<preview_domain>``); we load the task from
         state-service and compare ``task.user_id`` to the token ``sub``.
         Non-owner / unknown task / missing host → ``403``.

    **Fail-closed**: any uncertainty denies.  A missing task_id (gate
    misconfigured) → 403; a transient state-service failure → 503.  A
    security gate must not fall open on an infrastructure blip — Caddy
    treats every non-2xx as a denial and copies it to the client.

    The **admin** role short-circuits to 200 without a state round-trip so
    operators can inspect any preview.  ``vm_agent`` tokens carry the
    owning user in ``sub`` and therefore pass only for that user's own
    tasks.

    No request body, no JSON response — Caddy inspects only the status
    code per its forward-auth contract.
    """
    token = request.cookies.get(PREVIEW_ACCESS_COOKIE)
    if not token:
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        payload = jwt.decode(
            token, settings.jwt_secret, algorithms=[settings.jwt_algorithm],
        )
    except jwt.InvalidTokenError:
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)

    # Authenticated. Admin bypasses ownership (ops affordance).
    if payload.get("role") == "admin":
        return Response(status_code=status.HTTP_200_OK)

    user_id = payload.get("sub") or ""
    task_id = _extract_task_id_from_host(request)
    if not user_id or not task_id:
        # Cannot establish ownership → fail closed.
        logger.warning(
            "preview-check denied: cannot resolve %s",
            "token subject" if not user_id else "preview task host",
        )
        return Response(status_code=status.HTTP_403_FORBIDDEN)

    grpc_pool = request.app.state.grpc_pool
    try:
        task_resp = await grpc_pool.state.get_task(GetTaskRequest(task_id=task_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            # Don't disclose task existence to a non-owner — same 403.
            return Response(status_code=status.HTTP_403_FORBIDDEN)
        logger.warning(
            "preview-check: state-service error for task %s: %s", task_id, exc,
        )
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    except Exception:
        logger.exception(
            "preview-check: unexpected error loading task %s", task_id,
        )
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    if task_resp.task.user_id != user_id:
        return Response(status_code=status.HTTP_403_FORBIDDEN)
    return Response(status_code=status.HTTP_200_OK)


@router.get("/whoami", response_model=WhoAmIResponse)
async def whoami(request: Request) -> WhoAmIResponse:
    """Resolve the caller's identity straight from the validated request state.

    Single source of truth for "who is this bearer": ``AuthMiddleware`` has
    already validated the credential (``aic_`` key or ``vm_agent`` JWT) and
    stamped ``request.state`` with the user/company. No DB round-trip. The MCP
    server calls this with the forwarded caller credential to attribute
    telemetry events per-user (works uniformly for both token types).
    """
    return WhoAmIResponse(
        user_id=getattr(request.state, "user_id", "") or "",
        user_email=getattr(request.state, "user_email", "") or "",
        company_id=getattr(request.state, "company_id", "") or "",
        jwt_type=getattr(request.state, "jwt_type", "") or "",
    )


@router.get("/me", response_model=UserInfo)
async def get_current_user(request: Request) -> UserInfo:
    """Get current authenticated user info."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.get_user_by_email(
            GetUserByEmailRequest(email=request.state.user_email)
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.exception("gRPC error fetching user")
        raise grpc_error_to_http_text(exc) from exc

    if not resp.found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return UserInfo(
        id=resp.user.id,
        email=resp.user.email,
        name=resp.user.name,
        role=resp.user.role or "user",
        draft_mode=_extract_draft_mode(resp.user.settings_json),
    )


@router.get("/me/permissions", response_model=MePermissionsResponse)
async def get_my_permissions(request: Request) -> MePermissionsResponse:
    """Return the caller's effective permissions in their active company.

    ADR-041 phase 5.1 — the UI loads this once (TanStack Query) and gates the
    sidebar / buttons / settings client-side. A single call replaces N per-route
    probes (the proto note: ``owner_project_ids`` is state-service data the UI
    combines on its side). Platform admins short-circuit (the flag is enough);
    a fail-closed authz outage yields an empty grant list (UI shows nothing
    extra), never a 5xx that would blank the whole app.

    A frozen caller — removed from the company, or the company suspended — gets the same empty
    set, the manager flag cleared and ``access_enabled`` False, because the server's own check
    (``permission_cache.check``) refuses them before any bypass. Reporting their grants would
    draw pages whose every call is then refused.
    """
    user_id = getattr(request.state, "user_id", "") or ""
    company_id = getattr(request.state, "company_id", "") or ""
    is_admin = getattr(request.state, "user_role", "user") == "admin"
    if is_admin:
        return MePermissionsResponse(
            user_id=user_id, company_id=company_id, is_platform_admin=True,
            is_company_manager=False, access_enabled=True, permissions=[],
        )
    eff = await permission_cache.get_effective(
        request.app.state.grpc_pool, user_id, company_id,
    )
    if eff is None or not eff.access_enabled:
        # authz unreachable + cache cold, or a frozen member → fail-closed, the owner included.
        return MePermissionsResponse(
            user_id=user_id, company_id=company_id, is_platform_admin=False,
            is_company_manager=False, access_enabled=False, permissions=[],
        )
    return MePermissionsResponse(
        user_id=user_id,
        company_id=company_id,
        is_platform_admin=False,
        is_company_manager=eff.is_company_manager,
        access_enabled=True,
        permissions=[
            EffectivePermissionItem(
                resource_type=g.resource_type,
                scope_id=g.scope_id,
                feature=g.feature,
                action=g.action,
                allow=g.effect == 1,
            )
            for g in eff.grants
        ],
    )


@router.get("/setup", response_model=SetupStatusResponse)
async def check_setup(request: Request) -> SetupStatusResponse:
    """Check if initial setup (first user creation) is needed."""
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.has_any_users(HasAnyUsersRequest())
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.exception("gRPC error checking setup status")
        raise grpc_error_to_http_text(exc) from exc

    return SetupStatusResponse(needs_setup=not resp.has_users)
