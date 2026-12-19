"""OAuth REST endpoints (T1.5.f, ADR-024) — thin proxy to forge-service.

Browser flow:
1. UI → ``GET /api/v1/auth/forge/{provider}/start?next=...`` →
   this endpoint proxies to :meth:`ForgeService.StartOAuthFlow` and
   302-redirects the browser to the provider's authorize URL.
2. Provider → ``GET /api/v1/auth/forge/{provider}/callback`` with
   ``code`` (GitLab) or ``installation_id`` (GitHub) + ``state`` →
   this endpoint proxies to :meth:`ForgeService.CompleteOAuthFlow`
   and 302-redirects into the UI at the ``next_url`` the flow handler
   remembered.
3. UI → ``POST /api/v1/auth/forge/{provider}/disconnect`` (with
   ``installation_id`` for GitHub) →
   this endpoint proxies to :meth:`ForgeService.DisconnectForge` and
   returns ``{"was_connected": bool}``.

No business logic lives here — per ``no-smart-api-gateway`` convention.
Every response shape is decided at the forge-service boundary.
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.forge.v1 import (
    CompleteOAuthFlowRequest,
    DisconnectForgeRequest,
    ForgeParticipant,
    ForgeRepo,
    GetBranchesRequest,
    GetProvidersStatusRequest,
    GetPushCredentialRequest,
    ListOpenMRsRequest,
    ListReposRequest,
    ListUserForgesRequest,
    ResolveRepoRequest,
    StartOAuthFlowRequest,
)
from ai_council_shared.forge_errors import ForgeFailure
from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS, ConnectStyle, forge_provider
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.config import settings
from api_gateway.dependencies import require_permission
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.grpc_errors import PRECONDITION_IS_412, grpc_error_to_http_text
from api_gateway.routes.forge_connection import connection_dto
from api_gateway.routes.forge_redirect import forge_redirect_uri
from api_gateway.strict_query import allow_unknown_query_params

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth/forge", tags=["forge-oauth"])

# ADR-041 phase 3.4.a: managing a user's forge connections is the ``settings:forges``
# area — reads require ``view``, connect/disconnect/credential-mint require
# ``edit``. The OAuth ``/{provider}/callback`` is intentionally NOT gated: it is
# a public, browser-followed 302 from the provider (see middleware PUBLIC_PATHS),
# authenticated by the ``state`` nonce, not a JWT. Platform admins bypass.
_view = Depends(require_permission("settings", "forges", "view"))
_edit = Depends(require_permission("settings", "forges", "edit"))

# The shared forge list itself (ADR-213), not a copy of it.
_KNOWN_PROVIDERS: frozenset[str] = FORGE_PROVIDER_KEYS

# Path within the UI to land on after a successful forge connect when
# the flow handler returned no explicit ``next_url``. Connect is the
# only entry point for forge OAuth today, so the canonical landing is
# the Git Forges settings page itself (user sees the freshly-added
# connection there). When ``next_url`` persistence is implemented (the
# /start endpoint already accepts a ``next`` query param), the flow
# handler will fill it in and override this default.
_DEFAULT_UI_PATH = "/settings/forges"


def _ui_redirect(path: str) -> str:
    """Absolutize a UI-relative path with the configured ``ui_base_url``.

    Absolute paths (``http(s)://...``) pass through unchanged. An empty
    ``ui_base_url`` (same-origin deploy) yields a relative redirect that works
    when api-gateway and the UI share an origin behind a reverse proxy.
    """
    if path.startswith(("http://", "https://")):
        return path
    ui_base = settings.ui_base_url.rstrip("/")
    return f"{ui_base}{path}" if ui_base else path


def _callback_error_redirect(code: str) -> RedirectResponse:
    """302 the browser to a human UI screen instead of dumping raw JSON.

    ``code`` is a short OPAQUE token the Settings → Git Forges page keys on to
    render a friendly message. It never distinguishes "unknown state" from
    "already-consumed state" — both surface as ``state_invalid`` — so a
    fabricated / replayed callback learns nothing about server-side state.
    """
    return RedirectResponse(
        url=_ui_redirect(f"{_DEFAULT_UI_PATH}?forge_error={code}"),
        status_code=302,
        headers={"Referrer-Policy": "no-referrer"},
    )


def _require_provider(provider: str) -> None:
    """Reject unknown providers at the HTTP seam."""
    if provider not in _KNOWN_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported provider '{provider}'. "
                   f"Expected one of {sorted(_KNOWN_PROVIDERS)}.",
        )


_REAUTH_MARKER = "forge_reauth_required"


def _parse_reauth(message: str | None) -> dict[str, str] | None:
    """Parse the ``forge_reauth_required:<provider>:<msg>`` marker, if present.

    forge-service stamps this onto a FAILED_PRECONDITION when a user's forge
    token can no longer be refreshed (dead/absent refresh token). Returns a
    structured detail the UI keys on to show a "reconnect" CTA, or ``None``
    when the error isn't a re-auth condition.
    """
    if not message or not message.startswith(f"{_REAUTH_MARKER}:"):
        return None
    parts = message.split(":", 2)
    provider = parts[1] if len(parts) > 1 else ""
    detail_msg = parts[2] if len(parts) > 2 else "Reconnect your forge account."
    return {
        "error_code": _REAUTH_MARKER,
        "provider": provider,
        "message": detail_msg,
    }


def _translate_grpc_error(exc: GRPCError) -> HTTPException:
    """A forge-service refusal, answered through the gateway's one table (ADR-122).

    One decision is this route's own: a ``forge_reauth_required`` marker is a 409 with a
    structured body, so the UI can render a targeted "reconnect" CTA rather than a generic
    error string. ``FAILED_PRECONDITION`` otherwise means the provider is not configured —
    412, which Settings → Git Forges reads as "configure it first". Every other status is
    the table's; this used to send the ones it did not name to 500.
    """
    reason = ForgeFailure.from_message(exc.message)
    if reason is ForgeFailure.REAUTH:
        return HTTPException(status_code=409, detail=reason.guidance)
    if reason is not None:
        exc = GRPCError(exc.status, reason.guidance)
    reauth = _parse_reauth(exc.message)
    if reauth is not None:
        # 409 Conflict — the request can't proceed until the user reconnects.
        return HTTPException(status_code=409, detail=reauth)
    return grpc_error_to_http_text(
        exc, fallback="forge-service error", overrides=PRECONDITION_IS_412,
    )


# --------------------------------------------------------------------------- #
# Provider configuration status (T1.11.d)                                     #
# --------------------------------------------------------------------------- #


@router.get("/providers/status", dependencies=[_view])
async def get_providers_status(request: Request) -> dict[str, list[dict[str, object]]]:
    """Whether each forge provider has its OAuth App credentials set.

    Cheap probe — no upstream forge HTTP.  Drives the "Provider not yet
    configured — contact your Council admin" banner on Settings → Git
    Forges so users don't get a raw 412 mid-redirect when they click
    Connect against an unconfigured provider.

    Available to any authenticated user — the response carries no
    secrets: a boolean, and ``callback_url``, the address this deployment
    expects the forge to send people back to. An admin registers it on the
    forge's side — a GitHub App needs it as both its Callback URL and its
    Setup URL, and GitHub never reports an installation made without the
    latter (measured 2026-09-28) — so the settings page shows it, taken
    from the one place Council derives it (``forge_redirect_uri``).
    """
    pool = request.app.state.grpc_pool
    try:
        # GitLab OAuth-app config is per-user, so ``configured`` is decided
        # against the caller's own credentials (GitHub stays deployment-level
        # and ignores user_id).
        resp = await pool.forge.get_providers_status(
            GetProvidersStatusRequest(user_id=request.state.user_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return {
        "providers": [
            {
                "provider": p.provider,
                "configured": bool(p.configured),
                "callback_url": forge_redirect_uri(p.provider),
            }
            for p in resp.providers
        ],
    }


# --------------------------------------------------------------------------- #
# Start                                                                       #
# --------------------------------------------------------------------------- #


@router.get("/{provider}/start", dependencies=[_edit])
async def start_oauth_flow(
    request: Request,
    provider: str,
    next: str = Query("", description="UI path to land on after callback"),  # noqa: A002
) -> dict[str, str]:
    """Begin an OAuth connection.

    Returns the provider authorize URL as JSON so the UI can perform
    ``window.location.href = authorize_url`` itself. We CANNOT 302 here
    because the UI must call this endpoint with its JWT in the
    Authorization header (this endpoint persists an oauth_state row
    bound to the caller's user_id), and a 302 followed by the browser
    would either swallow the redirect (if axios disables follow) or
    drop the Authorization header on the second hop. JSON-then-navigate
    is the standard SPA-friendly OAuth start pattern.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.start_o_auth_flow(
            StartOAuthFlowRequest(
                user_id=request.state.user_id,
                provider=provider,
                next_url=next,
                # Single source of truth for the deployment's public origin.
                # The callback passes the identical value (OAuth requires the
                # authorize/token redirect_uri to match).
                redirect_uri=forge_redirect_uri(provider),
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    return {"authorize_url": resp.authorize_url}


# --------------------------------------------------------------------------- #
# Callback                                                                    #
# --------------------------------------------------------------------------- #


def _missing_callback_param(provider: str, state: str, code: str, installation_id: str) -> str:
    """The parameter a forge's redirect should have carried and did not; ``""`` when complete.

    What the forge sends back depends on how it is connected: an OAuth code, or the id of the
    App installation the person just made.
    """
    if not state:
        return "state"
    style = forge_provider(provider).connect_style
    if style is ConnectStyle.OAUTH_CODE and not code:
        return "code"
    if style is ConnectStyle.APP_INSTALLATION and not installation_id:
        return "installation_id"
    return ""


def _callback_reason(exc: GRPCError) -> ForgeFailure:
    fallback = ForgeFailure.UNAVAILABLE if exc.status == GRPCStatus.UNAVAILABLE else ForgeFailure.PROVIDER_ERROR
    return ForgeFailure.from_message(exc.message) or fallback


# The FORGE sets this query string, not us, and adds to it on its own schedule: GitHub App
# setup appends `setup_action`, and GitLab may echo parameters this route never declared. The
# unknown-parameter guard would answer a browser-followed redirect with a 400 — breaking the
# connect flow and contradicting this handler's own rule that every exit is a 302 into the UI.
@router.get("/{provider}/callback", dependencies=[Depends(allow_unknown_query_params)])
async def oauth_callback(
    request: Request,
    provider: str,
    state: str = Query("", description="CSRF state nonce echoed by provider"),
    code: str = Query("", description="OAuth authorization code (a forge connected with the person's own application)"),
    installation_id: str = Query(
        "", description="GitHub App installation_id from /setup",
    ),
) -> RedirectResponse:
    """Exchange provider callback for stored encrypted tokens; redirect to UI.

    This endpoint is browser-followed, so EVERY exit is a 302 into the UI —
    never raw JSON. Failures land on Settings → Git Forges with an opaque
    ``forge_error`` code the page renders as a friendly message. Only an
    unknown provider (a hand-crafted URL that never occurs in a real provider
    redirect) still 400s.
    """
    _require_provider(provider)
    missing = _missing_callback_param(provider, state, code, installation_id)
    if missing:
        logger.warning("forge OAuth callback missing %s (provider=%s)", missing, provider)
        return _callback_error_redirect("missing_params")

    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.complete_o_auth_flow(
            CompleteOAuthFlowRequest(
                provider=provider,
                state=state,
                code=code,
                installation_id=installation_id,
                # Identical to the value passed at /start — GitLab requires
                # the token-exchange redirect_uri to match the authorize one.
                redirect_uri=forge_redirect_uri(provider),
            ),
        )
    except GRPCError as exc:
        reason = _callback_reason(exc)
        logger.warning(
            "Forge OAuth callback failed provider=%s reason=%s grpc_status=%s", provider, reason, exc.status.name,
        )
        return _callback_error_redirect(reason.value)
    except UpstreamUnavailableError:
        logger.warning("Forge OAuth callback could not reach forge-service provider=%s", provider)
        return _callback_error_redirect(ForgeFailure.UNAVAILABLE.value)

    # Success. Forge-side callback hits api-gateway directly (e.g.
    # localhost:8000), but the UI lives on a different origin (e.g.
    # localhost:80 / nginx proxy). A relative redirect would land on
    # api-gateway root and 401 the browser, so absolutize against
    # ``ui_base_url`` when configured (see ``_ui_redirect``).
    next_path = resp.next_url or _DEFAULT_UI_PATH
    return RedirectResponse(
        url=_ui_redirect(next_path), status_code=302, headers={"Referrer-Policy": "no-referrer"},
    )


# --------------------------------------------------------------------------- #
# Disconnect                                                                  #
# --------------------------------------------------------------------------- #


def _repo_dto(repo: ForgeRepo) -> dict[str, object]:
    """One repository for the picker — the listing and the resolve answer share it.

    ``writable`` is forwarded as the forge said it: ``None`` (the payload carried no
    answer) stays ``null`` rather than becoming ``false``, which would claim a
    read-only repository nobody measured.
    """
    return {
        "provider_repo_id": repo.provider_repo_id,
        "full_name": repo.full_name,
        "canonical_url": repo.canonical_url,
        "default_branch": repo.default_branch,
        "private": repo.private,
        "description": repo.description,
        "writable": repo.writable,
    }


@router.get("/{provider}/repos", dependencies=[_view])
async def list_forge_repos(
    request: Request,
    provider: str,
    installation_id: str = Query(
        "", description="GitHub: the App installation whose repositories to list",
    ),
) -> dict[str, list[dict[str, object]]]:
    """List repos the user (GitLab) or App installation (GitHub) can see (T1.7.a).

    Drives the ``New Project → From Forge`` repo picker.  Thin proxy —
    provider-side pagination / scoping all lives in forge-service.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.list_repos(
            ListReposRequest(
                user_id=request.state.user_id,
                provider=provider,
                installation_id=installation_id,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    return {"repos": [_repo_dto(repo) for repo in resp.repos]}


@router.get("/{provider}/repos/resolve", dependencies=[_view])
async def resolve_forge_repo(
    request: Request,
    provider: str,
    url: str = Query(
        ...,
        min_length=1,
        description="A link to any page of the repository, its clone URL, or owner/repo",
    ),
) -> dict[str, dict[str, object]]:
    """One repository named by a pasted link (ADR-172) — thin proxy.

    The listing is one installation's repositories; a public repository nobody can
    install our App on (keycloak/keycloak) is reached only this way. Parsing the link,
    checking its host and reading the repository all happen in forge-service; its
    refusals keep their words (400 not a repository link, 404 not visible, 412 no
    connection).
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.resolve_repo(
            ResolveRepoRequest(
                user_id=request.state.user_id,
                provider=provider,
                repo_url=url,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc
    return {"repo": _repo_dto(resp.repo)}


@router.post("/{provider}/push-credential", dependencies=[_edit])
async def mint_push_credential(
    request: Request,
    provider: str,
    provider_repo_id: str = Query(
        "",
        description="Forge repo id, in the forge's own form (owner/name on GitHub)",
    ),
) -> dict[str, object]:
    """Mint a short-lived ``git push`` credential for one repo (T1.10).

    Called by the VM-side council-agent right before ``git push``: the
    agent inlines the returned ``{username, token}`` into the git
    credential helper (``oauth2`` / ``x-access-token`` per provider —
    see ADR-024 §4) and drops the cache immediately after.

    Auth note: the endpoint currently accepts any authenticated session.
    T3.1 tightens this to JWTs with ``type=vm_agent`` once the claim
    extension lands.  Until then session cookies can mint push
    credentials directly, which is acceptable for single-user dev
    deployments but unsuitable for multi-user production.
    """
    _require_provider(provider)
    if not provider_repo_id:
        raise HTTPException(
            status_code=400,
            detail="provider_repo_id is required",
        )
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.get_push_credential(
            GetPushCredentialRequest(
                user_id=request.state.user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    credential = resp.credential
    return {
        "username": credential.username,
        "token": credential.token,
        "expires_at": credential.expires_at.seconds,
    }


@router.get("/{provider}/repos/{provider_repo_id:path}/branches", dependencies=[_view])
async def list_forge_branches(
    request: Request,
    provider: str,
    provider_repo_id: str,
) -> dict[str, list[dict[str, object]]]:
    """List branches for a single repo (T1.7.a).

    Drives the ``New Project → From Forge`` default-branch auto-detect
    and, later, the branch dropdown on task creation.  ``provider_repo_id``
    is declared as ``path`` so GitHub's ``owner/name`` form (which
    contains a slash) survives FastAPI routing.
    """
    _require_provider(provider)
    if not provider_repo_id:
        raise HTTPException(status_code=400, detail="provider_repo_id is required")
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.get_branches(
            GetBranchesRequest(
                user_id=request.state.user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    return {
        "branches": [
            {
                "name": branch.name,
                "head_sha": branch.head_sha,
                "protected": branch.protected,
            }
            for branch in resp.branches
        ],
    }


#: How many open merge requests one repository may contribute to one answer.
#: Mirrors `_OPEN_MR_LIMIT` in the orchestrator's MR-review sweep, and for the
#: same reason: a bound the caller cannot raise into an unbounded page walk.
_OPEN_MR_LIMIT = 100


@router.get(
    "/{provider}/repos/{provider_repo_id:path}/open-merge-requests",
    dependencies=[_view],
)
async def list_open_merge_requests(
    request: Request,
    provider: str,
    provider_repo_id: str,
) -> dict[str, object]:
    """Which merge requests are open in one repository, and on what branch.

    ## Who needs this, and why it is not stored anywhere

    The review screen shows findings for a LINE — project, repository, branch —
    and publishing one into a merge request needs the MR's own address. Nothing
    in Council holds the branch-to-MR link: the review watermark is keyed by
    merge request and exists only once a review was dispatched, so it cannot
    answer for a line nobody has reviewed. The forge is the only place that
    knows, and a cached copy would be stale exactly when a merge request has
    just been opened — the moment the answer matters most.

    ## Under the CALLER's identity, deliberately

    Same as every other route on this router, and the same as publishing: a
    person who cannot see the merge request in the forge must not learn from us
    that it exists. `_view` rather than the publish grant, because reading which
    merge requests are open is not publishing into one.

    ## The filtering is the caller's

    No branch parameter. `ListOpenMRs` has none, so a `?branch=` here would be a
    filter this gateway applied itself — business logic in a thin proxy, and one
    that would answer "no merge request for this branch" identically to "the
    forge could not be asked". The screen matches on `line`, where it can tell
    those apart from the surrounding state.

    ## `line`, not `source_branch`, names the code (ADR-181)

    A merge request opened from a fork names a branch of ANOTHER repository as its
    source; forge-service answers with the Council line its head is kept on
    (`pull/53258`), and whether it came from a fork and from which repository, for
    the screen to say so. `capped` says the answer filled the page: more may be
    open than are listed, and any of them is still reviewable by its line.
    """
    _require_provider(provider)
    if not provider_repo_id:
        raise HTTPException(status_code=400, detail="provider_repo_id is required")
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.list_open_m_rs(
            ListOpenMRsRequest(
                user_id=request.state.user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
                limit=_OPEN_MR_LIMIT,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    return {
        "merge_requests": [
            {
                # The forge's own id, which is what publishing addresses. `number`
                # is display: a provider may reassign it, and the pair
                # (repository, provider id) is what survives a transfer.
                "provider_mr_id": mr.provider_mr_id,
                "number": mr.number,
                "title": mr.title,
                "source_branch": mr.source_branch,
                "target_branch": mr.target_branch,
                "web_url": mr.web_url,
                # The branch tip, NOT `merge_commit_sha` — that one appears only
                # after a merge and is empty for exactly this open population.
                "head_sha": mr.head_sha,
                # The line the merge request is reviewed on, and where its head
                # came from (ADR-181) — forge-service's answer, carried as it is.
                "line": mr.line,
                "source_is_fork": mr.source_is_fork,
                "source_repository": mr.source_repository,
                # `source_clone_url` deliberately does not cross: only the orchestrator's mirror
                # fetches from a fork (ADR-213), and the page names a fork by `source_repository`.
                # Who opened it and who is asked to review it — what the review page triages
                # by. `null` where the forge named nobody: an empty author can only be a
                # producer that did not say, and unreported reviewers are not "no reviewer".
                "author": _participant(mr.author) if mr.author.username else None,
                "reviewers": (
                    [_participant(r) for r in mr.reviewers] if mr.reviewers_reported else None
                ),
            }
            for mr in resp.mrs
        ],
        "capped": len(resp.mrs) >= _OPEN_MR_LIMIT,
    }


def _participant(participant: ForgeParticipant) -> dict[str, str]:
    return {"username": participant.username, "name": participant.name}


@router.get("/connections", dependencies=[_view])
async def list_forge_connections(request: Request) -> dict[str, list[dict[str, object]]]:
    """List the user's active forge connections (T1.6).

    Drives the ``Settings → Git Forges`` page.  Shape matches the
    forge-service ``ForgeUserConnection`` proto 1:1 with the
    ``connected_at`` Timestamp flattened to an int (epoch seconds) for
    easy rendering in the UI.
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.list_user_forges(
            ListUserForgesRequest(user_id=request.state.user_id),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    return {"connections": [connection_dto(conn) for conn in resp.connections]}


@router.get("/{provider}/connection-health", dependencies=[_view])
async def forge_connection_health(
    request: Request,
    provider: str,
) -> dict[str, str]:
    """Live liveness of the user's forge token (not just "a row exists").

    The ``/connections`` list says a connection EXISTS; it doesn't say the
    token still works. This probes the user's credential with a real
    authenticated call (``ListRepos`` — cheap, provider-only) so Settings →
    Git Forges can show an honest state:

      * ``ok``             — the token refreshed/served fine.
      * ``reauth_required``— dead/absent refresh token; user must reconnect.
      * ``unreachable``    — forge/transport error (instance down, network).

    Never raises on the forge outcome — every case maps to a ``status`` so the
    UI renders a definite badge rather than a spinner-that-errors.
    """
    _require_provider(provider)
    pool = request.app.state.grpc_pool
    try:
        await pool.forge.list_repos(
            ListReposRequest(user_id=request.state.user_id, provider=provider),
        )
    except GRPCError as exc:
        reason = ForgeFailure.from_message(exc.message)
        if reason is ForgeFailure.REAUTH or _parse_reauth(exc.message) is not None:
            return {"status": "reauth_required", "provider": provider}
        logger.info("Forge connection health failed provider=%s grpc_status=%s", provider, exc.status.name)
        result = {"status": "unreachable", "provider": provider}
        if reason is not None:
            result["message"] = reason.guidance
        return result
    except UpstreamUnavailableError:
        logger.warning("Forge connection health could not reach forge-service provider=%s", provider)
        return {"status": "unreachable", "provider": provider, "message": ForgeFailure.UNAVAILABLE.guidance}
    return {"status": "ok", "provider": provider}


@router.post("/{provider}/disconnect", dependencies=[_edit])
async def disconnect_forge(
    request: Request,
    provider: str,
    installation_id: str = Query(
        "", description="GitHub: installation_id of the App to disconnect",
    ),
) -> dict[str, bool]:
    """Revoke the user's connection to the forge.

    GitLab disconnect keys on user_id (user-scoped tokens).  GitHub
    disconnect keys on installation_id (a user may have several App
    installations — personal account + orgs — each disconnected
    independently).  The request body is empty by design; everything
    the servicer needs is in query params + auth.
    """
    _require_provider(provider)
    spec = forge_provider(provider)
    if spec.connect_style is ConnectStyle.APP_INSTALLATION and not installation_id:
        raise HTTPException(
            status_code=400,
            detail=f"installation_id is required to disconnect a {spec.display_name} App",
        )

    pool = request.app.state.grpc_pool
    try:
        resp = await pool.forge.disconnect_forge(
            DisconnectForgeRequest(
                user_id=request.state.user_id,
                provider=provider,
                installation_id=installation_id,
            ),
        )
    except GRPCError as exc:
        raise _translate_grpc_error(exc) from exc

    return {"was_connected": resp.was_connected}
