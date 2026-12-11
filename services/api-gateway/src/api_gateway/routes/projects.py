from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from ai_council_proto.ai_council.authz.v1 import (
    AddCompanyMemberRequest,
    GetCompanyRequest,
    ListCompaniesForUserRequest,
    ListCompanyMembersRequest,
    PurgeProjectRolesRequest,
)
from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.graph.v1 import (
    SeedDefaultConventionsRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    PurgeProjectRequest as ProtoPurgeProject,
)
from ai_council_proto.ai_council.orchestrator.v1 import (
    StartAnalysisRequest as ProtoStartAnalysis,
)
from ai_council_proto.ai_council.state.v1 import (
    AddFriendlyProjectRequest as ProtoAddFriendlyProject,
)
from ai_council_proto.ai_council.state.v1 import (
    AddRepositoryRequest as ProtoAddRepository,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectRequest as ProtoCreateProject,
)
from ai_council_proto.ai_council.state.v1 import (
    DeleteProjectDeploymentSecretRequest as ProtoDeleteDeploymentSecret,
)
from ai_council_proto.ai_council.state.v1 import (
    GetMrSweepRequest as ProtoGetMrSweep,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest as ProtoGetProject,
)
from ai_council_proto.ai_council.state.v1 import (
    ListFriendlyProjectsRequest as ProtoListFriendlyProjects,
)
from ai_council_proto.ai_council.state.v1 import (
    ListProjectDeploymentSecretsRequest as ProtoListDeploymentSecrets,
)
from ai_council_proto.ai_council.state.v1 import (
    ListProjectsRequest as ProtoListProjects,
)
from ai_council_proto.ai_council.state.v1 import (
    ListRepositoriesRequest as ProtoListRepositories,
)
from ai_council_proto.ai_council.state.v1 import (
    MoveProjectToCompanyRequest as ProtoMoveProjectToCompany,
)
from ai_council_proto.ai_council.state.v1 import (
    MrSweepOutcome as ProtoMrSweepOutcome,
)
from ai_council_proto.ai_council.state.v1 import (
    MrSweepRepositoryState as ProtoMrSweepRepositoryState,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_proto.ai_council.state.v1 import (
    ReassignProjectOwnerRequest as ProtoReassignProjectOwner,
)
from ai_council_proto.ai_council.state.v1 import (
    RemoveFriendlyProjectRequest as ProtoRemoveFriendlyProject,
)
from ai_council_proto.ai_council.state.v1 import (
    RemoveRepositoryRequest as ProtoRemoveRepository,
)
from ai_council_proto.ai_council.state.v1 import (
    Repository as ProtoRepository,
)
from ai_council_proto.ai_council.state.v1 import (
    RepositorySpec as ProtoRepositorySpec,
)
from ai_council_proto.ai_council.state.v1 import (
    SetProjectMrWatchRequest as ProtoSetProjectMrWatch,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateProjectForgeIdentityRequest as ProtoUpdateForgeIdentity,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateProjectSettingsRequest as ProtoUpdateProjectSettings,
)
from ai_council_proto.ai_council.state.v1 import (
    UpdateRepositoryRequest as ProtoUpdateRepository,
)
from ai_council_proto.ai_council.state.v1 import (
    UpsertProjectDeploymentSecretRequest as ProtoUpsertDeploymentSecret,
)
from ai_council_shared.forge_providers import is_forge
from ai_council_shared.tenant_scope import (
    TenantScope,
    scope_every_company,
    scope_for_company,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.authz_cache import permission_cache
from api_gateway.dependencies import (
    admit_company_work,
    enforce_company_manager,
    enforce_permission,
    enforce_project_permission,
    is_project_visible,
    list_tenant_scope,
    may_list_across_companies,
    project_visible_from_grants,
    require_admin,
)
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import PRECONDITION_IS_412, grpc_error_to_http, grpc_error_to_http_text
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.schemas.projects import (
    CreateProjectRequest,
    DeleteProjectRequest,
    DeploymentSecretListResponse,
    DeploymentSecretUpsertRequest,
    DeploymentSecretView,
    ForgeLinkRequest,
    FriendlyProjectCreateRequest,
    FriendlyProjectListResponse,
    MoveProjectRequest,
    MrSweepResponse,
    ProjectListResponse,
    ProjectMrWatchResponse,
    ProjectPurgeAccepted,
    ProjectResponse,
    ReassignOwnerRequest,
    RepositoryCreateRequest,
    RepositoryListResponse,
    RepositoryResponse,
    RepositoryUpdateRequest,
    SetProjectMrWatchRequest,
    UpdateProjectSettingsRequest,
)
from api_gateway.wire_time import unix_moment

logger = logging.getLogger(__name__)


def _parse_settings(settings_json: str) -> dict[str, Any]:
    """Decode a project's ``settings_json`` into a dict (ADR-035).

    Defensive: a malformed/empty blob degrades to ``{}`` rather than 500ing
    the project read.
    """
    if not settings_json:
        return {}
    try:
        loaded = json.loads(settings_json)
    except ValueError:
        logger.warning("project settings_json is not valid JSON — returning {}")
        return {}
    return loaded if isinstance(loaded, dict) else {}

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


def _batch_at_iso(p: object) -> str | None:
    """Render a proto ``Project.last_batch_at`` Timestamp as ISO-8601.

    Returns ``None`` when never batched (``seconds == 0``), so the UI shows
    "not yet analysed" rather than the Unix epoch. The quality pages render the
    value as "Metrics as of <date> (<relative> ago)" (T11.4).
    """
    ts = getattr(p, "last_batch_at", None)
    seconds = getattr(ts, "seconds", 0) if ts is not None else 0
    if not seconds:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def _mr_watch_since_iso(p: object) -> str | None:
    """Render ``Project.mr_watch_enabled_at`` (unix seconds) as ISO-8601.

    A plain ``int64`` rather than a Timestamp on the wire, so ``0`` is the
    absence — nobody asked for this project's merge requests to be reviewed —
    and any other value is the instant somebody did. `None` here, not the epoch:
    1970 is a moment, and a sweep reading it as its watermark would consider
    every merge request ever opened.

    `getattr` for the same reason `last_batch_at` uses it: test doubles and
    older proto objects predating field 20 must convert rather than raise.
    """
    return unix_moment(getattr(p, "mr_watch_enabled_at", 0))


def _repository_to_response(r: ProtoRepository) -> dict[str, Any]:
    return {
        "id": r.id,
        "project_id": r.project_id,
        "name": r.name,
        "description": r.description or "",
        "provider": r.provider or "local",
        "canonical_url": r.canonical_url,
        "provider_repo_id": r.provider_repo_id or None,
        "default_branch": r.default_branch or None,
        "local_path": r.local_path or None,
        "last_polled_sha": r.last_polled_sha or None,
        "last_batch_sha": r.last_batch_sha or None,
        "current_branch": r.current_branch or None,
        # Commit-poll backoff (migration 063). Declared here as well as on the
        # schema because this hop has eaten five fields already: the settings
        # page is the ONLY surface naming why a repository went quiet, and a
        # mapper that forgot these would leave the operator with a repository
        # that stopped being polled and nothing anywhere saying so.
        "poll_consecutive_failures": r.poll_consecutive_failures or 0,
        "poll_next_at": (
            datetime.fromtimestamp(r.poll_next_at.seconds, UTC).isoformat()
            if getattr(r.poll_next_at, "seconds", 0)
            else None
        ),
        "poll_last_error": r.poll_last_error or None,
    }


def _project_to_response(p: ProtoProject) -> dict[str, Any]:
    """The ONE mapping of a state-service ``Project`` to ``ProjectResponse`` — every route that
    answers with a project, the listing and creation included, answers through it.

    Creation and the listing used to build their own dicts, and the schema filled every key
    they forgot with its default: ``create`` answered ``"repositories": []`` for a project that
    had one, so its caller added the repository a second time (Keycloak, 2026-09-23). A default
    reads as a fact about the project; the only way for every route to be whole is to have one
    mapper. Held by ``tests/unit/api_gateway/test_every_project_answer_is_the_whole_projection.py``.
    """
    return {
        "id": p.id,
        "name": p.name,
        "repository_url": p.path,
        "languages": list(p.languages),
        "description": p.description or None,
        "canonical_url": p.canonical_url,
        "provider": p.provider or "local",
        "provider_project_id": p.provider_project_id or None,
        "default_branch": p.default_branch or None,
        "current_branch": p.current_branch or None,
        "owner_id": p.owner_id or None,
        "company_id": p.company_id or None,
        "last_polled_sha": p.last_polled_sha or None,
        "last_batch_sha": p.last_batch_sha or None,
        "last_batch_at": _batch_at_iso(p),
        "settings": _parse_settings(p.settings_json),
        # ADR-046: 0..N repositories; tolerant getattr so test doubles and
        # older proto objects without the field still convert.
        "repositories": [
            _repository_to_response(r) for r in getattr(p, "repositories", ())
        ],
        "mr_watch_enabled_at": _mr_watch_since_iso(p),
        "purge": _purge_to_response(p),
        "last_clear": _last_clear_to_response(p),
    }


def _purge_to_response(p: ProtoProject) -> dict[str, Any] | None:
    """The purge under way (ADR-180), or ``None`` — state-service sends an empty ``kind`` for none."""
    purge = getattr(p, "purge", None)
    if purge is None or not purge.kind:
        return None
    return {
        "kind": purge.kind,
        "requested_at": (
            datetime.fromtimestamp(purge.requested_at, UTC).isoformat()
            if purge.requested_at else None
        ),
        "requested_by": purge.requested_by or None,
        "error": purge.error or None,
    }


def _last_clear_to_response(p: ProtoProject) -> dict[str, Any] | None:
    """The last finished clear (ADR-180), or ``None`` — ``finished_at`` 0 means never cleared."""
    last = getattr(p, "last_clear", None)
    if last is None or not last.finished_at:
        return None
    return {
        "finished_at": datetime.fromtimestamp(last.finished_at, UTC).isoformat(),
        "requested_by": last.requested_by or None,
        "nodes_deleted": last.nodes_deleted,
        "nodes_kept": last.nodes_kept,
        "nodes_kept_authored": last.nodes_kept_authored,
        "points_deleted": last.points_deleted,
    }


# Live HEAD reading moved to state-service ``GetProject`` / ``ListProjects``
# (it owns ``local_clone_path`` and the ``/projects`` mount).  Gateway
# stays a thin proxy per ``no-smart-api-gateway`` — the proto field
# ``Project.current_branch`` carries the value to consumers.


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project(
    request: Request,
    body: CreateProjectRequest,
) -> dict[str, Any]:
    """Create a new project for analysis.

    Thin-proxy: pydantic → ProtoCreateProject → state-service gRPC. Forge
    fields (``canonical_url`` / ``provider`` / ``provider_project_id``) are
    forwarded as-is; empty strings on the proto side map to "not set" in
    state-service's ``create_project`` (see T2.1 note in the servicer) so
    legacy local-flow callers get deterministic ``local://<id>`` synthesis
    server-side.
    """
    grpc_pool = request.app.state.grpc_pool
    # ADR-041: every project must have an owner (the creating user). Fail closed
    # when the caller carries no authenticated user_id rather than sending an
    # empty owner_id downstream (which state-service rejects anyway) — this is
    # the edge half of the "owner is mandatory" guarantee.
    owner_id = getattr(request.state, "user_id", "") or ""
    if not owner_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to create a project",
        )
    # ADR-041: isolate the new project to the creator's active company. Empty
    # company_id (e.g. an ``aic_`` token not yet company-bound, phase 7.2) leaves the
    # column NULL → admin-only visibility, never a cross-tenant leak.
    company_id = getattr(request.state, "company_id", "") or ""
    # ADR-041 phase 3.4.b: creating from a forge and creating from disk are gated
    # separately, so a role can be allowed one source but not the other. The
    # source is derived from the provider (a forge → forge, else disk).
    source = "forge" if is_forge(body.provider) else "disk"
    # The gateway extension may refuse the company new work (ADR-230), before the RBAC source gate.
    await admit_company_work(request)
    await enforce_permission(
        request, resource_type="project_create", feature=source, action="create",
    )
    try:
        resp = await grpc_pool.state.create_project(
            ProtoCreateProject(
                name=body.name,
                path=body.repository_url or "",
                languages=[],
                canonical_url=body.canonical_url or "",
                provider=body.provider or "",
                provider_project_id=body.provider_project_id or "",
                default_branch=body.default_branch or "",
                owner_id=owner_id,
                company_id=company_id,
                description=body.description or "",
            )
        )
        p = resp.project
        # ADR-048: seed the universal default conventions into the new project.
        # Best-effort — a seeding hiccup must never fail project creation;
        # graph-service looks every minute for a project that lacks its defaults
        # and seeds it (amendment 2026-10-15), so a call that never arrived —
        # graph-service restarting, its breaker open here — costs a minute.
        # The seed logic lives in graph-service (the convention owner); the
        # gateway only wires the call, keeping it a thin composition point and
        # avoiding a state→graph circular dependency.
        try:
            await grpc_pool.graph.seed_default_conventions(
                SeedDefaultConventionsRequest(project_id=p.id),
            )
        except Exception:
            logger.warning(
                "Default-convention seeding failed for project %s; "
                "graph-service seeds it on its next reconcile pass, within a minute",
                p.id, exc_info=True,
            )
        return _project_to_response(p)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        # state-service's extension may cap a company's projects at the create chokepoint
        # (ADR-230): RESOURCE_EXHAUSTED → 402 (capacity), FAILED_PRECONDITION → 403 (the company
        # may not create one).
        if exc.status == GRPCStatus.RESOURCE_EXHAUSTED:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=str(exc.message) or "Project limit reached",
            ) from exc
        if exc.status == GRPCStatus.FAILED_PRECONDITION:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc.message) or "This company may not create a project",
            ) from exc
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            # A repository already connected elsewhere (``canonical_url`` is
            # unique install-wide, ADR-046). Caller fault, and state-service
            # phrases it so the user can act — 409 with that text, not the
            # anonymous 500 this used to fall through to.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc.message)
                or "Repository already belongs to another project",
            ) from exc
        logger.exception("gRPC error creating project")
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception("Failed to create project")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


async def _companies_for_listing(
    request: Request,
    grpc_pool: GRPCClientPool,
    *,
    all_companies: bool,
) -> list[TenantScope] | None:
    """Tenant lenses a project listing should span (ADR-041, ADR-065).

    ``None`` means **refuse** — return an empty list rather than query without a
    lens. Before ADR-065 the refusal mattered even more than it does now: an
    empty ``company_id`` reached state-service as "no filter", i.e. every tenant.
    It is now refused on the far side too, so this is the first of two locks
    rather than the only one.

    Three cases:

    * Not asked to span (the UI's default) — the caller's ACTIVE company only.
      The dashboard shows one tenant at a time and the company switcher is how
      you move between them; that is unchanged.
    * Asked to span, platform admin — one cross-tenant pass. An admin already
      reads and writes any company's resources by id.
    * Asked to span, everyone else — **every company the caller is a member of**.
      This used to be ignored for non-admins, which was wrong in the ordinary
      case rather than the exotic one: a user belonging to two companies is
      normal, and "list what I can reach" answered with one company's worth.
      Each company is still gated by that company's own effective permissions
      downstream, so spanning widens what is *asked for*, never what is allowed.
    """
    if not all_companies:
        scope = list_tenant_scope(request)
        return None if scope is None else [scope]

    if may_list_across_companies(request):
        # The one place in the gateway that asks for a cross-tenant pass. It
        # stays at a call site guarded by both an explicit caller request and an
        # explicit admin check — never inside a helper where a future caller
        # could inherit it by accident.
        return [scope_every_company()]

    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        return None
    resp = await grpc_pool.authz.list_companies_for_user(
        ListCompaniesForUserRequest(user_id=user_id),
    )
    # Deduped, ACTIVE COMPANY FIRST. Order is not cosmetic here: consumers pick
    # the first match by name (the MCP resolver, the Claude Code hooks), and two
    # companies may each hold a project called ``api``. Whoever is asking is
    # working inside one of them, so that one answers first; without this the
    # winner would be whichever company authz happened to list first.
    seen: set[str] = set()
    companies: list[str] = []
    active = getattr(request.state, "company_id", "") or ""
    for membership in resp.memberships:
        company_id = getattr(getattr(membership, "company", None), "id", "") or ""
        if company_id and company_id not in seen:
            seen.add(company_id)
            companies.append(company_id)
    if active in seen:
        companies.remove(active)
        companies.insert(0, active)
    return [scope_for_company(c) for c in companies] or None


#: Rows per page when paging state-service's listing.
_LIST_PAGE_SIZE = 200


async def _every_project(
    grpc_pool: GRPCClientPool, scope: Any, *, include_deleting: bool,  # noqa: ANN401 — TenantScope
) -> list[ProtoProject]:
    """Every project of one company lens, page after page.

    The listing used to read the first page of 50 and stop, so a company's 51st project was in
    no listing — the dashboard, the MCP ``list_projects`` tool and the hooks' project
    resolution all read this route. Pages until the listing's ``total`` or an empty page.
    """
    projects: list[ProtoProject] = []
    page = 1
    while True:
        resp = await retry_idempotent_grpc(
            lambda page=page: grpc_pool.state.list_projects(
                ProtoListProjects(
                    pagination=Pagination(page=page, page_size=_LIST_PAGE_SIZE),
                    scope=scope,
                    include_deleting=include_deleting,
                ),
            ),
        )
        projects.extend(resp.projects)
        total = resp.pagination.total if resp.pagination else 0
        if not resp.projects or len(projects) >= total:
            return projects
        page += 1


@router.get("", response_model=ProjectListResponse)
async def list_projects(
    request: Request,
    all_companies: bool = False,  # noqa: FBT001, FBT002 — query parameter
    include_deleting: bool = False,  # noqa: FBT001, FBT002 — query parameter
) -> dict[str, Any]:
    """List projects the caller can see.

    Default is the caller's ACTIVE company: the UI never sets ``all_companies``,
    so the dashboard stays scoped to one tenant at a time and the company
    switcher remains how you move between them.

    ``all_companies`` asks for everything the caller can reach — every tenant
    for a platform admin, every company they are a **member of** for anyone
    else. It used to be an admin-only flag, silently ignored for everybody else;
    belonging to more than one company is ordinary, not exotic, and such a user
    got one company's worth of answer to "show me what I can reach". Per-company
    permission gating below is unchanged, so this widens what is asked for, never
    what is allowed.

    ``include_deleting`` also returns projects whose deletion is under way (ADR-180): the UI's
    project list asks for them so a project is seen going away; every other caller — tools,
    hooks — stops seeing a project the moment its deletion is asked for.

    Idempotent read — wrapped with bounded transport retry so the UI
    dashboard's polling does not surface a 503 for a single
    state-service restart blip.
    """
    grpc_pool = request.app.state.grpc_pool
    # ADR-041 tenant isolation: see ``_companies_for_listing``.
    is_admin = getattr(request.state, "user_role", "user") == "admin"
    user_id = getattr(request.state, "user_id", "") or ""
    try:
        scopes = await _companies_for_listing(
            request, grpc_pool, all_companies=all_companies,
        )
        if not scopes:
            return {"projects": [], "total": 0}

        visible = []
        seen_ids: set[str] = set()
        for company_scope in scopes:
            listed = await _every_project(
                grpc_pool, company_scope, include_deleting=include_deleting,
            )
            # ADR-041 phase 6.2 visibility gate: a regular member sees only the
            # projects they are attached to via a role (project-scoped or Full
            # Access); platform admins and Company Managers see all, and owners
            # see their own. Mirrors the per-item filter used by list_vms.
            #
            # Evaluated PER COMPANY, not once: the caller's grants differ between
            # the companies they belong to, and reusing one company's effective
            # permissions for another is how a cross-tenant listing leaks.
            company_projects = listed
            if not is_admin:
                # A non-admin never gets the cross-tenant lens above, so every
                # scope here names a company and ``company_id`` is set.
                eff = await permission_cache.get_effective(
                    grpc_pool, user_id, company_scope.company_id,
                )
                if eff is None or not eff.access_enabled:
                    continue
                if not eff.is_company_manager:
                    company_projects = [
                        p
                        for p in company_projects
                        if (p.owner_id and p.owner_id == user_id)
                        or project_visible_from_grants(eff.grants, p.id)
                    ]
            for project in company_projects:
                if project.id in seen_ids:
                    continue
                seen_ids.add(project.id)
                visible.append(project)
        projects = [_project_to_response(p) for p in visible]
        # Total reflects what the caller may actually see (post-filter), not the
        # tenant's raw project count.
        return {"projects": projects, "total": len(projects)}
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to list projects")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(request: Request, project_id: str) -> dict[str, Any]:
    """Get a project by ID.

    Idempotent read — wrapped with bounded transport retry so the UI
    project-detail polling does not 503 on a single state-service
    restart blip.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.get_project(ProtoGetProject(id=project_id)),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # ADR-041 phase 6.2 visibility gate: the single-get is scoped exactly like
    # GET /projects. A project is resolvable only by a platform admin, a
    # Company Manager, its owner, a Full Access holder, or a member with a role
    # tied to it; everyone else gets 404 (existence-hiding), so no caller can
    # resolve a project outside their reach — the claude-bridge resolves the
    # project through this endpoint, so this also gates chat access.
    project = resp.project
    if not await is_project_visible(request, project):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project not found: {project_id}",
        )
    return _project_to_response(project)


@router.patch("/{project_id}/settings", response_model=ProjectResponse)
async def update_project_settings(
    request: Request,
    project_id: str,
    body: UpdateProjectSettingsRequest,
) -> dict[str, Any]:
    """Merge a patch into a project's settings (ADR-035, T8.2.d.2.a + .a.sec).

    Thin proxy: the patch is merged at the top level of keys server-side
    (sibling sections preserved). Returns the full updated project.

    Config-gated (T8.2.d.2.a.sec): the project owner, an admin, or a role
    granting ``project_feature:settings:edit``. This is load-bearing because
    ``settings.precommit`` commands are executed on a task VM (T8.2.d.2.d) —
    without the gate a stranger could inject a command that runs on the owner's
    VM in a multi-tenant deployment. Legacy rows with no ``owner_id`` have no
    owner bypass, so they need the grant or admin.
    """
    await _load_project_config_gated(request, project_id, "edit project settings")
    grpc_pool = request.app.state.grpc_pool

    try:
        resp = await grpc_pool.state.update_project_settings(
            ProtoUpdateProjectSettings(
                project_id=project_id,
                settings_json=json.dumps(body.settings),
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "invalid settings",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    return _project_to_response(resp.project)


@router.put("/{project_id}/mr-watch", response_model=ProjectMrWatchResponse)
async def set_project_mr_watch(
    request: Request,
    project_id: str,
    body: SetProjectMrWatchRequest,
) -> dict[str, Any]:
    """Start or stop reviewing this project's merge requests (Step 6).

    Thin proxy over ``state-service.SetProjectMrWatch``. The MOMENT is stamped
    by state-service and read back here rather than assumed: the sweep's window
    is defined by the server's clock, so a gateway that echoed the caller's
    would report a window nobody uses.

    Gated on ``project_feature:review:edit`` — configuring code review on this
    project (ADR-120). It used to ride on ``settings:edit``, which left the review
    grant with nothing to govern; migration 0010 gave ``review:edit`` to exactly the
    roles that held ``settings:edit``, so nobody lost the switch. It is load-bearing:
    turning it on spends model time on the owner's account at every new head of every
    watched merge request, which is why a view of the findings (``review:view``) is not
    enough. It publishes nothing — a run never writes into a merge request on its own
    (design B7); publishing is a separate act under ``review:publish``.

    ``enabled`` in the answer is DERIVED from the stamp, never echoed from the
    request — the two cannot then disagree about a write that partly landed.
    """
    await enforce_project_permission(
        request,
        project_id,
        feature="review",
        action="edit",
        denial_detail=(
            "Watching this project's merge requests needs the Code Review · Edit "
            "permission"
        ),
    )
    grpc_pool = request.app.state.grpc_pool

    try:
        resp = await grpc_pool.state.set_project_mr_watch(
            ProtoSetProjectMrWatch(project_id=project_id, enabled=body.enabled),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc.message) or "invalid merge-request watch request",
            ) from exc
        # state-service answers a missing row with `updated=false` rather than
        # NOT_FOUND (see its handler). The branch stays anyway: without it a
        # servicer that starts raising it would land in the 500 below, telling
        # the caller our server broke when the truth is their project id.
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc.message) or f"Project not found: {project_id}",
            ) from exc
        logger.exception("SetProjectMrWatch failed for project %s", project_id)
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    if not resp.updated:
        # The gate above resolved this project moments ago, so reaching here
        # means it was deleted in between. A 200 would tell the caller watching
        # is on for a project that no longer exists.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project not found: {project_id}",
        )

    stamped = int(resp.enabled_at or 0)
    return {
        "enabled": stamped > 0,
        "enabled_at": (
            datetime.fromtimestamp(stamped, tz=UTC).isoformat() if stamped > 0 else None
        ),
    }


def _member_name(enum_cls: type[Enum], value: object) -> str:
    """An enum field as its lower-cased member NAME, read off the generated enum.

    `==` on the value, never identity: betterproto leaves an ASSIGNED enum field as a raw
    int and a DEFAULTED one as the member (AF-228). The member list is not restated here,
    so a value added to the proto reaches the browser without this function being opened.
    """
    for member in enum_cls:
        if member.value == int(value):  # type: ignore[call-overload]
            return str(member.name).lower()
    return "unspecified"


@router.get("/{project_id}/mr-watch/sweep", response_model=MrSweepResponse)
async def get_project_mr_sweep(request: Request, project_id: str) -> dict[str, Any]:
    """What the merge-request sweep saw on its last look at this project (ADR-147).

    Thin proxy over ``state-service.GetMrSweep``. The only reshaping is the one the wire
    forces: unix seconds become ISO-8601 or None, enums become their lower-cased names,
    and ``open_merge_requests`` is None for a repository that was not read — proto3 has
    no absent integer, and a 0 there would read as "the forge said none are open".

    Gated on ``project_feature:review:view``: it shows which merge requests were reviewed
    and why others were not, which is what reading the project's review is.
    """
    await enforce_project_permission(
        request,
        project_id,
        feature="review",
        action="view",
        denial_detail="Reading this project's merge-request review needs Code Review · View",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.get_mr_sweep(ProtoGetMrSweep(project_id=project_id)),
        )
    except GRPCError as exc:
        logger.warning("GetMrSweep failed for project %s", project_id, exc_info=True)
        raise grpc_error_to_http_text(
            exc, fallback="the merge-request sweep's last look could not be read",
        ) from exc

    return {
        "swept": bool(resp.swept),
        "swept_at": unix_moment(resp.swept_at),
        "interval_seconds": int(resp.interval_seconds) or None,
        "failure": resp.failure or "",
        "repositories": [
            {
                "repo_id": r.repo_id,
                "state": _member_name(ProtoMrSweepRepositoryState, r.state),
                "cause": r.cause or "",
                "open_merge_requests": (
                    int(r.open_merge_requests)
                    if int(r.state) == ProtoMrSweepRepositoryState.READ.value
                    else None
                ),
                "capped": bool(r.capped),
                "observed_at": unix_moment(r.observed_at),
            }
            for r in resp.repositories
        ],
        "merge_requests": [
            {
                "repo_id": m.repo_id,
                "provider_mr_id": m.provider_mr_id,
                "number": int(m.number),
                "title": m.title or "",
                "source_branch": m.source_branch or "",
                "head_sha": m.head_sha or "",
                "web_url": m.web_url or "",
                "opened_at": unix_moment(m.opened_at),
                "outcome": _member_name(ProtoMrSweepOutcome, m.outcome),
                "cause": m.cause or "",
                "observed_at": unix_moment(m.observed_at),
                "reviewed_head_sha": m.reviewed_head_sha or "",
                "review_run_id": m.review_run_id or "",
                "review_dispatched_at": unix_moment(m.review_dispatched_at),
            }
            for m in resp.merge_requests
        ],
    }


@router.post("/{project_id}/forge-link", response_model=ProjectResponse)
async def link_project_to_forge(
    request: Request,
    project_id: str,
    body: ForgeLinkRequest,
) -> dict[str, Any]:
    """Link a ``provider=local`` project to an existing forge repository (Tier 2).

    Thin proxy over ``state-service.UpdateProjectForgeIdentity`` — persists the
    forge identity so the push/MR gate (which rejects ``provider='local'``) is
    unblocked. The repo identity comes from the forge repo picker, fed by
    ``GET /auth/forge/{provider}/repos``.

    Ownership-gated (owner-or-admin), mirroring ``update_project_settings``.
    A ``canonical_url`` already claimed by another project surfaces as 409.
    """
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    grpc_pool = request.app.state.grpc_pool

    # Ownership gate: load the project, then require owner-or-admin.
    try:
        owner_resp = await grpc_pool.state.get_project(ProtoGetProject(id=project_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    is_admin = getattr(request.state, "user_role", "user") == "admin"
    if owner_resp.project.owner_id != user_id and not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the project owner or an admin may link a forge",
        )

    # Stamp ownership at the binding point: a forge-linked project needs an
    # owner so its per-user OAuth token can be minted for clone/poll (ADR-024
    # §3). If the row has no owner yet (e.g. an admin linking a legacy
    # local-import row), claim it for the linking user — empty string leaves
    # an existing owner untouched, so we never reassign someone else's project.
    owner_to_set = user_id if not owner_resp.project.owner_id else ""

    # ADR-046: linking a forge repo materialises a repository row. Idempotent
    # re-link of the same URL to the same project is tolerated (the row
    # already exists); a URL claimed by ANOTHER project stays a 409.
    try:
        await grpc_pool.state.add_repository(
            ProtoAddRepository(
                project_id=project_id,
                spec=ProtoRepositorySpec(
                    provider=body.provider,
                    canonical_url=body.canonical_url,
                    provider_repo_id=body.provider_repo_id,
                    default_branch=body.default_branch or "",
                ),
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            listing = await grpc_pool.state.list_repositories(
                ProtoListRepositories(project_id=project_id),
            )
            if body.canonical_url not in {
                r.canonical_url for r in listing.repositories
            }:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=str(exc.message) or (
                        "This repository is already linked to another project "
                        f"({body.canonical_url})"
                    ),
                ) from exc
        else:
            raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc

    try:
        resp = await grpc_pool.state.update_project_forge_identity(
            ProtoUpdateForgeIdentity(
                project_id=project_id,
                provider=body.provider,
                canonical_url=body.canonical_url,
                provider_project_id=body.provider_repo_id,
                default_branch=body.default_branch or "",
                owner_id=owner_to_set,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc.message) or (
                    "This repository is already linked to another project "
                    f"({body.canonical_url})"
                ),
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "invalid forge identity",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    return _project_to_response(resp.project)


# --------------------------------------------------------------------------- #
# Repositories (ADR-046): a project contains 0..N repositories.               #
# --------------------------------------------------------------------------- #


async def _load_project_config_gated(
    request: Request, project_id: str, action: str, *, hide_denial: bool = False,
) -> ProtoProject:
    """Load a project and authorize changing its configuration.

    The single gate for every project-config mutation: repositories, friendly
    projects, forge link, settings blob, document sources, knowledge
    export/import, clear-data. Delegates to the platform's own lattice
    (``enforce_project_permission``), so the bypass order is the documented one
    — platform admin, active membership, company manager, project owner, then
    the ``project_feature:settings:edit`` grant. That grant is what lets a
    company delegate project configuration without transferring ownership.

    401 without a user, 404 when the project is missing or belongs to another
    company, 403 (or 404 with ``hide_denial``) when the caller lacks the right.
    """
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return await enforce_project_permission(
        request,
        project_id,
        feature="settings",
        action="edit",
        hide_denial=hide_denial,
        denial_detail=(
            f"Only the project owner, an admin, or a role granting project "
            f"settings may {action}"
        ),
    )


async def _trigger_analysis_best_effort(request: Request, project_id: str) -> bool:
    """Kick a full re-analysis after a repository set change (ADR-046).

    Adding/removing a repository changes the project root composition, so the
    graph/vectors must be rebuilt (the full-root run also purges the removed
    repo's data). Best-effort by design: the repo mutation itself already
    committed; an orchestrator blip should not roll it back. Returns whether
    the analysis was accepted so the response can surface it.
    """
    grpc_pool = request.app.state.grpc_pool
    user_id = getattr(request.state, "user_id", "") or ""
    try:
        await grpc_pool.orchestrator.start_analysis(
            ProtoStartAnalysis(project_id=project_id, user_id=user_id),
        )
    except Exception:  # noqa: BLE001 — best-effort trigger, mutation already durable
        logger.exception(
            "Failed to auto-start analysis after repository change for %s",
            project_id,
        )
        return False
    return True


@router.post(
    "/{project_id}/repositories",
    response_model=RepositoryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_repository(
    request: Request,
    project_id: str,
    body: RepositoryCreateRequest,
) -> dict[str, Any]:
    """Add a repository to a project (ADR-046). Thin proxy to ``AddRepository``.

    Owner-or-admin gated. A repository already claimed by any project
    surfaces as 409. On success a full re-analysis is auto-triggered
    (best-effort) so the new repo lands in the graph without manual action.
    """
    await _load_project_config_gated(request, project_id, "add a repository")
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.add_repository(
            ProtoAddRepository(
                project_id=project_id,
                spec=ProtoRepositorySpec(
                    name=body.name or "",
                    description=body.description or "",
                    provider=body.provider,
                    canonical_url=body.canonical_url or "",
                    provider_repo_id=body.provider_repo_id or "",
                    default_branch=body.default_branch or "",
                    local_path=body.local_path or "",
                ),
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            # state-service names the holding project when the caller may see
            # it; prefer that over the generic phrasing below.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(exc.message) or (
                    "This repository already belongs to a project "
                    f"({body.canonical_url or body.local_path})"
                ),
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "invalid repository spec",
            ) from exc
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        logger.exception("gRPC error adding repository to %s", project_id)
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    await _trigger_analysis_best_effort(request, project_id)
    return _repository_to_response(resp.repository)


@router.get(
    "/{project_id}/repositories",
    response_model=RepositoryListResponse,
)
async def list_repositories(request: Request, project_id: str) -> dict[str, Any]:
    """List a project's repositories. Visibility-gated like ``GET /projects/{id}``."""
    grpc_pool = request.app.state.grpc_pool
    try:
        project_resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.get_project(ProtoGetProject(id=project_id)),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    if not await is_project_visible(request, project_resp.project):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project not found: {project_id}",
        )
    try:
        resp = await grpc_pool.state.list_repositories(
            ProtoListRepositories(project_id=project_id),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    return {
        "repositories": [_repository_to_response(r) for r in resp.repositories],
    }


@router.patch(
    "/{project_id}/repositories/{repository_id}",
    response_model=RepositoryResponse,
)
async def update_repository(
    request: Request,
    project_id: str,
    repository_id: str,
    body: RepositoryUpdateRequest,
) -> dict[str, Any]:
    """Update mutable repository fields (description, default_branch)."""
    await _load_project_config_gated(request, project_id, "edit a repository")
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.update_repository(
            ProtoUpdateRepository(
                repository_id=repository_id,
                description=body.description,
                default_branch=body.default_branch,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Repository not found: {repository_id}",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    # Defence-in-depth: the path names the project the caller was gated on —
    # a repository belonging to a different project is "not found" here.
    if resp.repository.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository not found: {repository_id}",
        )
    return _repository_to_response(resp.repository)


@router.delete(
    "/{project_id}/repositories/{repository_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_repository(
    request: Request,
    project_id: str,
    repository_id: str,
) -> None:
    """Remove a repository from a project (ADR-046).

    Owner-or-admin gated. Graph/vector data of the removed repo is reclaimed
    by the auto-triggered full re-analysis (purge from the full project root);
    the clone subdirectory is deleted by ``prepare_project_root`` on that run.
    """
    await _load_project_config_gated(request, project_id, "remove a repository")
    grpc_pool = request.app.state.grpc_pool
    # Belonging check first: the path names the project the caller was gated
    # on; a repository id from another project must 404, not delete.
    try:
        listing = await grpc_pool.state.list_repositories(
            ProtoListRepositories(project_id=project_id),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    if repository_id not in {r.id for r in listing.repositories}:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository not found: {repository_id}",
        )
    try:
        resp = await grpc_pool.state.remove_repository(
            ProtoRemoveRepository(repository_id=repository_id),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    if not resp.removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository not found: {repository_id}",
        )
    await _trigger_analysis_best_effort(request, project_id)


# --------------------------------------------------------------------------- #
# Friendly projects: a symmetric link letting a project's chat agent read a   #
# friend's code and knowledge base.                                           #
# --------------------------------------------------------------------------- #


@router.get("/{project_id}/friends", response_model=FriendlyProjectListResponse)
async def list_friendly_projects(request: Request, project_id: str) -> dict[str, Any]:
    """List a project's friends, filtered to those the caller may see.

    Two gates, not one: the parent project is visibility-gated like
    ``GET /projects/{id}`` (404 hides its existence), and every friend is
    filtered through the same check — otherwise a caller could learn the name
    and id of a project they have no grant for by befriending it from one they
    own.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        project_resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.get_project(ProtoGetProject(id=project_id)),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    if not await is_project_visible(request, project_resp.project):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project not found: {project_id}",
        )
    try:
        resp = await grpc_pool.state.list_friendly_projects(
            ProtoListFriendlyProjects(project_id=project_id),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    friends = [
        {"id": p.id, "name": p.name}
        for p in resp.projects
        if await is_project_visible(request, p)
    ]
    return {"friends": friends}


@router.post("/{project_id}/friends", status_code=status.HTTP_201_CREATED)
async def add_friendly_project(
    request: Request,
    project_id: str,
    body: FriendlyProjectCreateRequest,
) -> dict[str, Any]:
    """Befriend another project. Symmetric — both projects gain the link.

    Because the write lands on BOTH projects, the caller must be owner (or
    admin) of both: owning one project must not let you attach it to someone
    else's and pull their code into your agent's context.
    """
    action = "manage friendly projects"
    await _load_project_config_gated(request, project_id, action)
    await _load_project_config_gated(request, body.friend_project_id, action)
    grpc_pool = request.app.state.grpc_pool
    try:
        await grpc_pool.state.add_friendly_project(
            ProtoAddFriendlyProject(
                project_id=project_id,
                friend_project_id=body.friend_project_id,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.ALREADY_EXISTS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="These projects are already friends",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "invalid friendly project request",
            ) from exc
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {body.friend_project_id}",
            ) from exc
        logger.exception("gRPC error befriending %s from %s", body.friend_project_id, project_id)
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    return {"project_id": project_id, "friend_project_id": body.friend_project_id}


@router.delete(
    "/{project_id}/friends/{friend_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def remove_friendly_project(
    request: Request, project_id: str, friend_id: str,
) -> None:
    """Unlink two friendly projects. Owner-or-admin of both, like the POST."""
    action = "manage friendly projects"
    await _load_project_config_gated(request, project_id, action)
    await _load_project_config_gated(request, friend_id, action)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.remove_friendly_project(
            ProtoRemoveFriendlyProject(
                project_id=project_id, friend_project_id=friend_id,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "invalid friendly project request",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    if not resp.removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Projects are not friends: {project_id} and {friend_id}",
        )


async def _purge(
    request: Request, project_id: str, kind: str, user_id: str,
) -> dict[str, Any]:
    """Ask the orchestrator to delete or clear the project; answers 202 (ADR-180).

    Thin: the orchestrator marks the project and runs the work in the background — stopping its
    writers, archiving its knowledge (a deletion), purging its graph and vectors in bounded
    batches, its files and roles, and its row last. This route used to run all of that inline
    and gave up at the first timeout: on 2026-09-28 it deleted 45 000 of 123 204 nodes, then the
    row, and answered 204.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.orchestrator.purge_project(
            ProtoPurgeProject(project_id=project_id, kind=kind, requested_by=user_id),
        )
    except GRPCError as exc:
        # NOT_FOUND → 404, a different purge still running (FAILED_PRECONDITION) → 409, both
        # with the server's own sentence.
        raise grpc_error_to_http_text(exc) from exc
    return {"kind": kind, "workflow_id": resp.workflow_id, "started": resp.started}


@router.post(
    "/{project_id}/clear-data",
    response_model=ProjectPurgeAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def clear_project_data(
    request: Request, project_id: str,
) -> dict[str, Any]:
    """Clear what the analysis built for a project, in the background (ADR-180).

    Knowledge, conventions, review verdicts, repositories and branch data stay: a clear takes
    only the nodes the analysis marked as its own and the vectors the analysis fills. Nodes an
    analysis wrote before it marked them stay until the next full analysis marks them.

    Ownership-gated: only the project owner or an admin may clear. This
    endpoint shipped with NO authorization — any authenticated caller who
    knew a project UUID could destroy another tenant's analysis. Deliberately
    owner-or-admin rather than admin-only (``delete_project``): clearing is a
    routine step the owner takes before a full re-analysis. Legacy rows with
    no ``owner_id`` are admin-only (the safe default).
    """
    project = await _load_project_config_gated(
        request, project_id, "clear project data",
    )
    user_id = getattr(request.state, "user_id", "") or ""
    accepted = await _purge(request, project_id, "clear", user_id)
    # Audit at WARNING: the api-gateway root logger runs at WARNING under
    # uvicorn, so an INFO line would be dropped — and a destructive request
    # with no audit trail is worse than a slightly-loud one.
    logger.warning(
        "Project clear requested: id=%s name=%s by_user=%s workflow=%s started=%s",
        project_id, project.name, user_id or "-", accepted["workflow_id"], accepted["started"],
    )
    return accepted


@router.delete(
    "/{project_id}",
    response_model=ProjectPurgeAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
async def delete_project(
    request: Request,
    project_id: str,
    payload: DeleteProjectRequest,
) -> dict[str, Any]:
    """Delete a project and everything it owns, in the background (ADR-180).

    Defense-in-depth before anything starts:

    1. ``Depends(require_admin)`` rejects non-admin callers with HTTP 403.
    2. ``payload.confirm_name`` MUST equal the project's ``name`` in
       state-service — mismatch returns HTTP 400 before the deletion is asked
       for (defends against curl-mistype and admin mis-clicks).
    3. Audit ``logger.warning`` records who asked for what.

    Then the orchestrator marks the project — it leaves every listing at once — archives its
    knowledge and conventions, and deletes its data step by step, the row last. The answer is
    202: the project says how its deletion is going, and 404 once it is gone.
    """
    grpc_pool = request.app.state.grpc_pool
    user_id = getattr(request.state, "user_id", "") or ""

    # 1. Pre-fetch the project. NOT_FOUND → 404 (idempotency: a finished deletion).
    try:
        get_resp = await grpc_pool.state.get_project(ProtoGetProject(id=project_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        logger.exception("gRPC error fetching project %s before delete", project_id)
        raise grpc_error_to_http_text(exc) from exc
    project_name = get_resp.project.name

    # 2. Type-to-confirm — caller must echo the exact project name.
    if payload.confirm_name != project_name:
        logger.warning(
            "delete_project: confirm_name mismatch for %s (by_user=%s)",
            project_id, user_id or "-",
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "confirm_name does not match the project name; "
                "type-to-confirm guard rejected"
            ),
        )

    accepted = await _purge(request, project_id, "delete", user_id)
    # WARNING, not INFO: a destructive admin action deserves attention, and the
    # api-gateway root logger drops INFO under uvicorn.
    logger.warning(
        "Project deletion requested: id=%s name=%s by_user=%s workflow=%s started=%s",
        project_id, project_name, user_id or "-", accepted["workflow_id"], accepted["started"],
    )
    return accepted


@router.post(
    "/{project_id}/owner",
    response_model=ProjectResponse,
    dependencies=[Depends(require_admin)],
)
async def reassign_project_owner(
    request: Request,
    project_id: str,
    body: ReassignOwnerRequest,
) -> dict[str, Any]:
    """Reassign a project onto a new owner (M6). Platform-admin only.

    The owner drives background sweeps — analysis and commit-poll clone run
    under the owner's per-user forge credentials. When an owner is deactivated
    or deleted their projects go ownerless and silently stop updating; an admin
    uses this to hand the project to an active user.

    Thin-proxy: validation (new owner exists + active, project exists) lives in
    state-service's ``ReassignProjectOwner``. gRPC status → HTTP: NOT_FOUND→404
    (unknown project), INVALID_ARGUMENT→400 (unknown/inactive owner or empty
    ids), UNAVAILABLE→503.
    """
    grpc_pool = request.app.state.grpc_pool
    user_id = getattr(request.state, "user_id", "") or "unknown"
    try:
        resp = await grpc_pool.state.reassign_project_owner(
            ProtoReassignProjectOwner(
                project_id=project_id,
                new_owner_id=body.new_owner_id,
            ),
        )
    except RuntimeError as exc:
        # gRPC channel acquisition failure — surface as 503.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "Invalid reassignment request",
            ) from exc
        if exc.status == GRPCStatus.UNAVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="state-service unavailable",
            ) from exc
        logger.exception("gRPC error reassigning owner of project %s", project_id)
        raise grpc_error_to_http_text(exc) from exc
    # Audit at WARNING: the api-gateway root logger runs at WARNING under
    # uvicorn, so an INFO ownership-change audit would be silently dropped.
    logger.warning(
        "Project owner reassigned: id=%s new_owner=%s by_user=%s",
        project_id, body.new_owner_id, user_id,
    )
    return _project_to_response(resp.project)


@router.post("/{project_id}/move", response_model=ProjectResponse)
async def move_project(
    request: Request,
    project_id: str,
    body: MoveProjectRequest,
) -> dict[str, Any]:
    """Move a project to another company/tenant (ADR-041).

    A destructive, cross-tenant relabel: after the move the project lists under
    the target company and disappears from the source everywhere (dashboard,
    MCP ``list_projects`` / ``resolve_project``, hooks), because listing and the
    visibility gate key off ``Project.company_id``. Three orchestrated effects:

    1. The owner must end up an active member of the target company (owner-bypass
       visibility needs it). If the chosen owner is not a member, the caller must
       either pick a target-company member as ``new_owner_id`` or set
       ``add_owner_to_target`` — otherwise 400, never a bare 500.
    2. state-service flips ``company_id`` (and optionally the owner) atomically.
    3. authz-service drops the SOURCE company's project-scoped roles — otherwise
       old-company members keep a grant to a project that left their tenant
       (ADR-045). New-company access is set up fresh via the "+ Role" flow.

    Authorization: platform admin, or a Company Manager of BOTH the source and
    target companies — a manager may only move between companies they manage.
    """
    grpc_pool = request.app.state.grpc_pool
    user_id = getattr(request.state, "user_id", "") or "unknown"

    # 1. Load the project → source company, name, current owner. Existence-hiding
    #    is not stronger than the forge-link precedent (load then authorize).
    try:
        get_resp = await grpc_pool.state.get_project(ProtoGetProject(id=project_id))
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        logger.exception("gRPC error fetching project %s before move", project_id)
        raise grpc_error_to_http_text(exc) from exc

    project = get_resp.project
    source_company_id = getattr(project, "company_id", "") or ""
    project_name = project.name
    current_owner_id = getattr(project, "owner_id", "") or ""
    target_company_id = body.target_company_id

    if target_company_id == source_company_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The project is already in that company",
        )

    # 2. Authorize: admin, or Company Manager of BOTH source and target. A
    #    manager of only one side is denied — this is what stops a source-company
    #    manager pushing a project into a company they do not control. A legacy
    #    company-less project (source_company_id == "") is admin-only: no manager
    #    matches the empty company. Read from the permission cache, so a SUSPENDED
    #    manager is no manager: the membership list this used to read carried the
    #    flag without the membership's status.
    await enforce_company_manager(request, source_company_id)
    await enforce_company_manager(request, target_company_id)

    # 3. The target company must exist.
    try:
        await grpc_pool.authz.get_company(GetCompanyRequest(id=target_company_id))
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Target company not found: {target_company_id}",
            ) from exc
        logger.exception("gRPC error resolving target company %s", target_company_id)
        raise grpc_error_to_http_text(exc) from exc

    # 4. Resolve the owner-after-move and ensure they are an active member of the
    #    target company (owner-bypass visibility needs it, and owner_id must stay
    #    a real, active user).
    final_owner_id = body.new_owner_id or current_owner_id
    if not final_owner_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "The project has no owner; supply new_owner_id (a member of the "
                "target company) to move it"
            ),
        )
    try:
        members_resp = await grpc_pool.authz.list_company_members(
            ListCompanyMembersRequest(company_id=target_company_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
        ) from exc
    owner_is_member = any(
        m.user_id == final_owner_id and m.status == "active"
        for m in members_resp.members
    )
    if not owner_is_member:
        if not body.add_owner_to_target:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"The chosen owner ({final_owner_id}) is not a member of the "
                    f"target company. Pick a target-company member as the new "
                    f"owner, or enable 'add owner to target company'."
                ),
            )
        try:
            await grpc_pool.authz.add_company_member(
                AddCompanyMemberRequest(
                    company_id=target_company_id,
                    user_id=final_owner_id,
                    actor_user_id=user_id,
                ),
            )
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
            ) from exc
        except GRPCError as exc:
            if exc.status == GRPCStatus.NOT_FOUND:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Target company not found: {target_company_id}",
                ) from exc
            if exc.status == GRPCStatus.RESOURCE_EXHAUSTED:
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail=str(exc.message) or "User limit reached",
                ) from exc
            logger.exception(
                "gRPC error adding owner %s to target company %s",
                final_owner_id, target_company_id,
            )
            raise grpc_error_to_http_text(exc) from exc

    # 5. Flip the company (and owner) in state-service — the authoritative move.
    try:
        resp = await grpc_pool.state.move_project_to_company(
            ProtoMoveProjectToCompany(
                project_id=project_id,
                new_company_id=target_company_id,
                new_owner_id=body.new_owner_id or "",
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project not found: {project_id}",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "Invalid move request",
            ) from exc
        logger.exception("gRPC error moving project %s", project_id)
        raise grpc_error_to_http_text(exc) from exc

    # 6. Drop the source company's project-scoped roles (ADR-045). Best-effort:
    #    the move already committed, and stale source roles are inert under the
    #    company-first visibility gate — a purge miss is cruft, not a leak — so it
    #    must not fail the move. Log the cause loudly for operator follow-up.
    if source_company_id:
        try:
            await grpc_pool.authz.purge_project_roles(
                PurgeProjectRolesRequest(
                    company_id=source_company_id,
                    project_id=project_id,
                    actor_user_id=user_id,
                ),
            )
        except Exception:
            logger.warning(
                "Failed to purge source-company project roles after moving "
                "project %s from company %s — stale roles remain, purge manually",
                project_id, source_company_id, exc_info=True,
            )

    # 7. Audit at WARNING (see delete/clear-data reasoning: INFO is dropped
    #    under uvicorn's WARNING root logger, and a missing audit on a
    #    cross-tenant move is worse than a slightly-loud one).
    logger.warning(
        "Project moved: id=%s name=%s from_company=%s to_company=%s "
        "new_owner=%s by_user=%s",
        project_id, project_name, source_company_id or "-", target_company_id,
        final_owner_id, user_id,
    )
    return _project_to_response(resp.project)


def _deployment_grpc_error(exc: GRPCError, project_id: str) -> HTTPException:
    """Map a state-service failure onto the status the caller can act on.

    NOT_FOUND is the project, named here; INVALID_ARGUMENT is the caller's payload (an
    unknown ``kind``, a value where ``value_unchanged`` was set). Every other status is
    the gateway's one table (ADR-122) with the server's sentence — FAILED_PRECONDITION
    (encryption keys not configured) is 412 like every settings route, where it used to
    be an opaque 500 alongside PERMISSION_DENIED.
    """
    if exc.status == GRPCStatus.NOT_FOUND:
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project not found: {project_id}",
        )
    if exc.status == GRPCStatus.INVALID_ARGUMENT:
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message or "invalid deployment secret",
        )
    logger.warning(
        "deployment-secret RPC failed for project %s", project_id, exc_info=exc,
    )
    return grpc_error_to_http_text(exc, overrides=PRECONDITION_IS_412)

# --------------------------------------------------------------------------- #
# Deployment section — the files and variables a project needs to RUN.         #
#                                                                             #
# Gated exactly like ``settings``: these values are written into a task stand  #
# and read by commands that execute on the owner's VM, so the same authority   #
# that guards ``settings.precommit`` guards them.                              #
#                                                                             #
# The MANIFEST is not here — it is prose, not a secret, and rides in           #
# ``settings.deployment_manifest`` through the existing PATCH.                 #
# --------------------------------------------------------------------------- #


@router.get(
    "/{project_id}/deployment/secrets",
    response_model=DeploymentSecretListResponse,
)
async def list_deployment_secrets(
    request: Request, project_id: str,
) -> dict[str, Any]:
    """List the project's deployment secrets — metadata only, never values.

    Backed by a state-service RPC that structurally cannot return plaintext;
    the value-bearing read is a different RPC that only the stand-provisioning
    activity calls.
    """
    await _load_project_config_gated(request, project_id, "view deployment secrets")
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_project_deployment_secrets(
            ProtoListDeploymentSecrets(project_id=project_id),
        )
    except GRPCError as exc:
        raise _deployment_grpc_error(exc, project_id) from exc
    except Exception as exc:
        logger.exception("list_project_deployment_secrets failed for %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "secrets": [
            {
                "kind": s.kind,
                "name": s.name,
                "target_path": s.target_path,
                "description": s.description,
            }
            for s in resp.secrets
        ],
    }


@router.put(
    "/{project_id}/deployment/secrets",
    response_model=DeploymentSecretView,
)
async def upsert_deployment_secret(
    request: Request,
    project_id: str,
    body: DeploymentSecretUpsertRequest,
) -> dict[str, Any]:
    """Create or update one deployment secret.

    404 when a metadata-only edit targets an item that is not there — silently
    creating a valueless secret would look like success and fail at run time.
    """
    await _load_project_config_gated(request, project_id, "edit deployment secrets")
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.upsert_project_deployment_secret(
            ProtoUpsertDeploymentSecret(
                project_id=project_id,
                kind=body.kind,
                name=body.name,
                target_path=body.target_path,
                description=body.description,
                value=body.value,
                value_unchanged=body.value_unchanged,
            ),
        )
    except GRPCError as exc:
        raise _deployment_grpc_error(exc, project_id) from exc
    except Exception as exc:
        logger.exception("upsert_project_deployment_secret failed for %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    if not resp.found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No deployment secret {body.kind}/{body.name} to update — "
                f"send a value to create it"
            ),
        )
    secret = resp.secret
    return {
        "kind": secret.kind,
        "name": secret.name,
        "target_path": secret.target_path,
        "description": secret.description,
    }


@router.delete(
    "/{project_id}/deployment/secrets/{kind}/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_deployment_secret(
    request: Request, project_id: str, kind: str, name: str,
) -> None:
    """Remove one deployment secret. Idempotent — a second delete is still 204."""
    await _load_project_config_gated(request, project_id, "edit deployment secrets")
    grpc_pool = request.app.state.grpc_pool
    try:
        await grpc_pool.state.delete_project_deployment_secret(
            ProtoDeleteDeploymentSecret(
                project_id=project_id, kind=kind, name=name,
            ),
        )
    except GRPCError as exc:
        raise _deployment_grpc_error(exc, project_id) from exc
    except Exception as exc:
        logger.exception("delete_project_deployment_secret failed for %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
