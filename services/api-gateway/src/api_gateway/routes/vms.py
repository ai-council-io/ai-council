"""Developer VMs REST endpoints (T3.3.b, ADR-025).

Thin proxy surface for ``Settings → Developer VMs``. Three routes:

* ``GET  /api/v1/vms`` — list VMs owned by the caller.
* ``POST /api/v1/vms`` — enroll a new VM + mint one-shot agent JWT.
* ``POST /api/v1/vms/{vm_id}/token`` — a fresh agent token for the same VM (RN-5.2).
* ``DELETE /api/v1/vms/{vm_id}`` — revoke the VM + cascade token revoke.
  Pass ``?purge=true`` to permanently delete an already-revoked VM
  (hard delete + token cascade) so it leaves the Settings list.

Business logic lives in state-service (T3.3.a servicer). api-gateway only
converts REST ↔ gRPC shapes, plumbs the authenticated user's id, and
signs the agent JWT after state-service has minted the ledger ``jti``.
The JWT signing is the ONLY thing that can't live in state-service —
it's the only place with ``settings.jwt_secret``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from ai_council_proto.ai_council.authz.v1 import ListCompaniesForUserRequest
from ai_council_proto.ai_council.orchestrator.v1 import (
    UpdateToolkitRequest as ProtoUpdateToolkitRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateDeveloperVmRequest,
    DeleteDeveloperVmRequest,
    IssueDeveloperVmTokenRequest,
    ListDeveloperVMsRequest,
    ListVmResourceSamplesRequest,
    RevokeDeveloperVmRequest,
    SetDeveloperVmCompaniesRequest,
    SetDeveloperVmHostRequest,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.config import settings
from api_gateway.dependencies import require_permission
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.origin import council_origin
from api_gateway.routes.auth import _create_vm_agent_token
from api_gateway.schemas.vms import (
    CreateVMRequest,
    CreateVMResponse,
    IssueVMTokenRequest,
    IssueVMTokenResponse,
    ListVMsResponse,
    SetVMCompaniesRequest,
    SetVMHostRequest,
    ToolkitUpdateResponse,
    VMResourceHistoryResponse,
    VMResponse,
)
from api_gateway.vm_access import FULL_ACCESS, VmAccess, access_for_caller, require_vm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/vms", tags=["vms"])

# ADR-041 phase 8.1: VMs are company-scoped and shared within a company by per-VM
# grants — parallel to projects. ``GET /vms`` carries no area gate: it is
# company-scoped and filtered by who may SEE each VM, exactly like ``GET /projects``.
# Per-VM reads and operations ask the same rule (``api_gateway.vm_access`` — see,
# use). Enrolling a NEW VM is the one ``settings:vms:edit`` area action. These REST
# routes are UI-only (agents talk to agent-gateway over gRPC), so gating them
# does not affect the agent runtime.
_edit = Depends(require_permission("settings", "vms", "edit"))

# A VM on the caller's screen that they may not change: name it, and say who can.
_MANAGE_DENIED = (
    "You can see VM '{name}' but not manage it: changing it needs its owner, a company "
    "manager, or Edit on this VM (Settings → Developer VMs → Access)."
)


def _placement_for(request: Request, body: CreateVMRequest) -> str:
    """The placement to enrol with; only a platform admin may claim the Council server.

    ``council_host`` names a machine as Council's own and hides its toolkit update (upgrading AI
    Council updates it), so a person enrolling their laptop cannot take the label.
    """
    if body.placement == "council_host" and getattr(request.state, "user_role", "") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Only a platform admin may enrol placement 'council_host' — the local agent "
                "the installation registers on the Council server itself."
            ),
        )
    return body.placement


def _require_user(request: Request) -> str:
    """Fetch ``request.state.user_id`` or raise 401.

    AuthMiddleware stamps ``user_id`` on every authenticated request.
    Missing value here means middleware was bypassed (test path) or the
    endpoint was incorrectly marked public — fail loud rather than let
    a VM be created without an owner.
    """
    user_id = getattr(request.state, "user_id", None)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user required",
        )
    return user_id


# T-VMU — short-TTL cache for the agent bundle manifest's "latest" so the
# polled VMs list doesn't hit the UI nginx on every request.  Benign races
# under concurrency (all writers store the same value).  Reset in tests.
_MANIFEST_TTL_SECONDS = 60.0
_manifest_cache: dict[str, Any] = {"bundle_id": "", "display_version": "", "fetched_at": 0.0}


async def _get_latest_bundle() -> tuple[str, str]:
    """Return ``(latest_bundle_id, latest_display_version)`` from the manifest.

    Server-side fetch of the UI-served ``/agent/manifest.json``, cached for
    ``_MANIFEST_TTL_SECONDS``.  On any failure returns the last known value
    (possibly empty) rather than raising — a momentarily-unreachable
    manifest must not 500 the VMs list; the UI just shows no badge.
    """
    now = time.monotonic()
    if _manifest_cache["bundle_id"] and (now - _manifest_cache["fetched_at"]) < _MANIFEST_TTL_SECONDS:
        return _manifest_cache["bundle_id"], _manifest_cache["display_version"]
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(settings.agent_manifest_url)
            resp.raise_for_status()
            manifest = resp.json()
        bundle_id = str(manifest.get("bundle_id", ""))
        display = str(manifest.get("display_version", "")) or bundle_id
        _manifest_cache.update(
            bundle_id=bundle_id, display_version=display, fetched_at=now,
        )
    except Exception:  # noqa: BLE001 — never fail the VMs list on a manifest blip
        logger.warning(
            "could not fetch agent manifest from %s", settings.agent_manifest_url,
        )
    return _manifest_cache["bundle_id"], _manifest_cache["display_version"]


def _metadata_of(vm: Any) -> dict[str, Any]:  # noqa: ANN401 — betterproto dataclass type
    """The VM's JSONB ``metadata`` as an object; a corrupt row reads as empty rather than a 500."""
    try:
        return json.loads(vm.metadata_json) if vm.metadata_json else {}
    except (json.JSONDecodeError, TypeError):
        # State-service is responsible for valid JSON.
        logger.warning("Malformed metadata_json for vm %s — rendering empty", vm.id)
        return {}


def _agent_token(owner_id: str, issued: Any) -> str:  # noqa: ANN401 — betterproto response
    """Sign the agent JWT around the ledger row state-service just wrote (``vm``, ``token_jti``,
    ``scopes``, ``expires_at``). ``sub`` is the VM's OWNER: the agent acts as its owner."""
    return _create_vm_agent_token(
        user_id=owner_id,
        vm_id=issued.vm.id,
        jti=issued.token_jti,
        scopes=list(issued.scopes),
        expires_at=datetime.fromtimestamp(issued.expires_at, tz=UTC),
    )


def _reach(vm: Any, access: VmAccess) -> dict[str, Any]:  # noqa: ANN401 — betterproto DeveloperVm
    """Who may do what with the VM: the caller, and the companies it is open to (RN-D21)."""
    return {
        # The VMs page draws a VM's buttons on the first, the New Task dialog offers it on the second.
        "may_manage": access.uses,
        "may_run_tasks": access.runs,
        "shared_company_ids": sorted(vm.shared_company_ids),
    }


def _proto_vm_to_dict(
    vm: Any,  # noqa: ANN401 — betterproto dataclass type
    *,
    access: VmAccess,
    latest_bundle_id: str = "",
    latest_display_version: str = "",
) -> dict[str, Any]:
    """Shape the betterproto DeveloperVm for the pydantic VMResponse.

    ``access`` has no default on purpose: every producer of a VM row decides what the caller may
    do with it, and one that forgot would otherwise tell the page "yes".
    """
    return {
        "id": vm.id,
        **_reach(vm, access),
        "user_id": vm.user_id,
        "name": vm.name,
        "enrollment_status": vm.enrollment_status,
        "first_connected_at": vm.first_connected_at,
        "last_seen_at": vm.last_seen_at,
        "revoked_at": vm.revoked_at,
        "metadata": _metadata_of(vm),
        "created_at": vm.created_at,
        # RN-5.2 — state-service always fills it; "" only from a server older than the field.
        "placement": vm.placement or "vm",
        # T10.4.c.0 — empty string sentinel for NULL preserved through
        # the API surface; UI renders empty as "(unset)" badge.
        "vm_host": vm.vm_host or "",
        # T-VMU — toolkit version tracking.  ``latest_*`` come from the
        # manifest (not the row); the UI lights "update available" when
        # installed_bundle_id != latest_bundle_id.
        "installed_bundle_id": vm.installed_bundle_id or "",
        "agent_version": vm.agent_version or "",
        "update_status": vm.update_status or "",
        "update_error": vm.update_error or "",
        "toolkit_updated_at": vm.updated_at,
        "requested_bundle_id": vm.requested_bundle_id or "",
        "latest_bundle_id": latest_bundle_id,
        "latest_display_version": latest_display_version,
        # Host resources, latest reading. ``resources_at == 0`` is the ONLY
        # thing that says the rest are meaningless — a VM whose agent predates
        # resource telemetry, or has not heartbeat since. The values cannot
        # carry it themselves: 0 % CPU on an idle box is a real measurement, so
        # the UI must branch on the timestamp and render "unknown", never 0 %.
        "cpu_pct": vm.cpu_pct,
        "mem_used_bytes": vm.mem_used_bytes,
        "mem_total_bytes": vm.mem_total_bytes,
        "disk_used_bytes": vm.disk_used_bytes,
        "disk_total_bytes": vm.disk_total_bytes,
        "resources_at": vm.resources_at,
    }


def _install_command(token: str, *, scheme: str, host: str) -> str:
    """Build the copy-paste bootstrap snippet the UI hands to the developer.

    The developer runs it on their VM once; it downloads the install
    script (T3.7) and passes the token + Council host/scheme through env.
    Kept server-side (not templated in the UI) so the script URL and the
    shell escaping stay a single backend concern.

    ``scheme``/``host`` come from ``council_origin`` — the origin
    the operator actually reached Council at, NOT a static setting that
    can drift to ``localhost``.  An empty ``host`` renders a
    ``<COUNCIL_HOST>`` placeholder the developer fills in by hand; an
    explicit marker beats emitting an unusable curl URL.

    The whole thing is wrapped in ``sudo bash -c "..."`` because the
    install script asserts ``EUID == 0`` (it writes /etc/netplan,
    /etc/systemd/system, and apt-installs Python).

    The inner ``$`` is backslash-escaped (rendered as ``\\$``) so the
    command substitution runs in the privileged INNER shell — the one
    carrying ``COUNCIL_HOST`` et al. — instead of the operator's paste
    shell.  Without the escape the outer shell expands ``$(curl …)``
    first, fetching the script with none of the env set and splicing its
    text into a double-quoted context that mangles its own quotes and
    heredocs.
    """
    if host:
        council_host = host
        council_scheme = scheme or "https"
        download_url = f"{council_scheme}://{host}/install-council-agent.sh"
    else:
        council_scheme = "https"
        council_host = "<COUNCIL_HOST>"
        download_url = "https://<COUNCIL_HOST>/install-council-agent.sh"
    inner = (
        f"AI_COUNCIL_API_TOKEN={token} "
        f"COUNCIL_HOST={council_host} "
        f"COUNCIL_SCHEME={council_scheme} "
        f'bash -c \\"\\$(curl -fsSL {download_url})\\"'
    )
    return f'sudo bash -c "{inner}"'


@router.get("", response_model=ListVMsResponse)
async def list_vms(request: Request) -> dict[str, Any]:
    """List the VMs the caller may see, newest first (ADR-041 phase 8.1).

    VMs are company-scoped, shared by per-VM grants and opened to companies (RN-D21); a row
    is listed when the caller may SEE it, with whether they may USE it (``may_manage``) and
    RUN a task on it (``may_run_tasks``) — the one rule in ``api_gateway.vm_access``, asked
    by the per-VM routes and task creation too. Idempotent read — wrapped with bounded transport
    retry so a state-service restart blip is absorbed instead of surfacing a 503.
    """
    user_id = _require_user(request)
    is_admin = getattr(request.state, "user_role", "user") == "admin"
    company_id = getattr(request.state, "company_id", "") or ""
    grpc_pool = request.app.state.grpc_pool
    # Fail-closed: a non-admin without an active company gets an empty list
    # rather than a company-less ("all") query.
    if not is_admin and not company_id:
        return {"vms": []}
    try:
        # Fetch the company VM list and the manifest "latest" concurrently — the
        # manifest is pure decoration (the current-vs-latest badge) and must
        # never serially gate this polled response on a manifest HTTP GET.
        # ``_get_latest_bundle`` never raises, so only the gRPC list can.
        resp, (latest_bundle_id, latest_display) = await asyncio.gather(
            retry_idempotent_grpc(
                lambda: grpc_pool.state.list_developer_v_ms(
                    ListDeveloperVMsRequest(company_id=company_id, user_id=user_id),
                ),
            ),
            _get_latest_bundle(),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception("Failed to list developer VMs")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    # A frozen caller (suspended member or company) is refused every VM, their own included.
    access_of = await access_for_caller(request)
    visible = [(v, access) for v in resp.vms if (access := access_of(v)).sees]
    return {
        "vms": [
            _proto_vm_to_dict(
                v,
                latest_bundle_id=latest_bundle_id,
                latest_display_version=latest_display,
                # What the caller may do with it: manage it, run tasks on it (``_reach``).
                access=access,
            )
            for v, access in visible
        ],
    }


@router.post(
    "",
    response_model=CreateVMResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_edit],
)
async def create_vm(
    request: Request, body: CreateVMRequest,
) -> dict[str, Any]:
    """Enroll a VM and return the one-shot agent token.

    Flow: call ``CreateDeveloperVM`` on state-service (writes both ledger
    rows atomically, returns ``token_jti``), then sign the JWT locally
    using the returned jti, then hand the token + install command to
    the UI. Token is never persisted on api-gateway side — the ledger
    row alone is enough for future revocation.
    """
    user_id = _require_user(request)
    placement = _placement_for(request, body)
    grpc_pool = request.app.state.grpc_pool
    expires_epoch = int((datetime.now(UTC) + timedelta(days=body.expires_days)).timestamp())

    # Mutation — deliberately NOT retried. Idempotency would require a
    # client-supplied key; safer to surface the failure than to risk a
    # double enrollment.
    try:
        resp = await grpc_pool.state.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id=user_id,
                name=body.name,
                scopes=list(body.scopes),
                expires_at=expires_epoch,
                # ADR-041 phase 7.2 — enrol the VM into the operator's active company
                # so the vm_agent token it issues is tenant-scoped.
                company_id=getattr(request.state, "company_id", "") or "",
                placement=placement,
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception("Failed to create developer VM")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc

    token = _agent_token(user_id, resp)
    # Resolve the host the operator reached Council at so the bootstrap
    # snippet points back at the same domain (request-derived, with the
    # ``ui_base_url`` fallback). See api_gateway.origin.
    scheme, host = council_origin(request, settings)
    return {
        # The caller just enrolled it: it is theirs.
        "vm": _proto_vm_to_dict(resp.vm, access=FULL_ACCESS),
        "token": token,
        "expires_at": resp.expires_at,
        "install_command": _install_command(token, scheme=scheme, host=host),
    }


@router.post(
    "/{vm_id}/token",
    response_model=IssueVMTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def issue_vm_token(
    request: Request, vm_id: str, body: IssueVMTokenRequest,
) -> dict[str, Any]:
    """A fresh agent token for an existing VM, returned once (RN-5.2).

    The VM keeps its id — the tasks bound to it stay bound — and state-service retires its
    earlier live tokens in the same transaction. The installation renews the local agent's token
    this way on an upgrade. Access: the caller must be able to USE the VM; the token is signed
    for the VM's OWNER, because the agent acts as its owner whoever renewed it.
    """
    _require_user(request)
    vm = await require_vm(request, vm_id, to="use", refusal=_MANAGE_DENIED)
    expires_epoch = int((datetime.now(UTC) + timedelta(days=body.expires_days)).timestamp())
    # A mutation, deliberately NOT retried: each call retires the token the previous one issued.
    try:
        resp = await request.app.state.grpc_pool.state.issue_developer_vm_token(
            IssueDeveloperVmTokenRequest(vm_id=vm_id, user_id=vm.user_id, expires_at=expires_epoch),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return {
        "vm": _proto_vm_to_dict(resp.vm, access=FULL_ACCESS),
        "token": _agent_token(vm.user_id, resp),
        "expires_at": resp.expires_at,
        "tokens_retired": resp.tokens_retired,
    }


@router.put("/{vm_id}/host", response_model=VMResponse)
async def set_vm_host(
    request: Request, vm_id: str, body: SetVMHostRequest,
) -> dict[str, Any]:
    """Update the operator-managed network address for ``vm_id``
    (T10.4.followup-b.1).

    Empty ``vm_host`` clears the column.  The state-service servicer
    rejects scheme prefixes (``http://`` / ``ssh://`` / etc.) — Caddy
    composes ``<vm_host>:<port>`` and any scheme would break the
    upstream string.  Surfaces validation failures as 400, missing
    VM as 404.

    Access (``api_gateway.vm_access``): the caller must be able to USE the VM —
    owner / Company Manager / platform admin / a ``vm:<vm_id>:edit`` grant. A VM
    they cannot see is hidden as 404; one they only see is refused with 403.

    Audit (T10.4.followup-c): ``actor_id`` is threaded from the
    session so state-service emits an ``audit_log`` row with
    ``entity_type='developer_vm'`` + before/after vm_host payloads.
    Agent-gateway's heartbeat forwarder leaves ``actor_id=""`` so
    the per-tick self-reports do NOT flood the audit log.
    """
    user_id = _require_user(request)
    await require_vm(request, vm_id, to="use", refusal=_MANAGE_DENIED)
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.set_developer_vm_host(
            SetDeveloperVmHostRequest(
                vm_id=vm_id, vm_host=body.vm_host, actor_id=user_id,
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to set vm_host for vm %s", vm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    # `require_vm(to="use")` passed before the write.
    return _proto_vm_to_dict(resp.vm, access=FULL_ACCESS)


_OPEN_TO_FOREIGN = (
    "You can open VM '{name}' only to companies you belong to; a platform admin can open it to "
    "{companies}."
)


@router.put("/{vm_id}/companies", response_model=VMResponse)
async def set_vm_companies(
    request: Request, vm_id: str, body: SetVMCompaniesRequest,
) -> dict[str, Any]:
    """Open the VM to these companies: their members run tasks on it (RN-D21).

    Access: the caller must be able to USE the VM. A platform admin, who sees every company, sets
    the whole set. Anyone else sets it among the companies they belong to: the VM's other
    companies stay as they were, and naming one of those is refused in words. state-service writes
    the audit row with ``actor_id``.
    """
    user_id = _require_user(request)
    vm = await require_vm(request, vm_id, to="use", refusal=_MANAGE_DENIED)
    company_ids = await _companies_to_set(request, user_id, vm, body.company_ids)
    # A mutation, deliberately NOT retried; asking again with the same set changes nothing.
    try:
        resp = await request.app.state.grpc_pool.state.set_developer_vm_companies(
            SetDeveloperVmCompaniesRequest(vm_id=vm_id, company_ids=company_ids, actor_id=user_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    # `require_vm(to="use")` passed before the write.
    return _proto_vm_to_dict(resp.vm, access=FULL_ACCESS)


async def _companies_to_set(
    request: Request, user_id: str, vm: Any, asked: list[str],  # noqa: ANN401 — DeveloperVm
) -> list[str]:
    """The set to store: what a platform admin asked for; from anyone else, what they asked for
    among their own active memberships plus the VM's other companies as they were."""
    if getattr(request.state, "user_role", "user") == "admin":
        return sorted(set(asked))
    try:
        resp = await request.app.state.grpc_pool.authz.list_companies_for_user(
            ListCompaniesForUserRequest(user_id=user_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    mine = {m.company.id for m in resp.memberships if m.member_status != "suspended"}
    foreign = sorted(set(asked) - mine)
    if foreign:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_OPEN_TO_FOREIGN.format(name=vm.name, companies=", ".join(foreign)),
        )
    return sorted(set(asked) | (set(vm.shared_company_ids) - mine))


@router.get("/{vm_id}/resources/history", response_model=VMResourceHistoryResponse)
async def get_vm_resource_history(request: Request, vm_id: str) -> dict[str, Any]:
    """The VM's retained host readings — one hour, one sample a minute.

    No range parameters: the window IS the retention (state-service keeps an
    hour), so a caller cannot ask for a span that was never stored. That keeps
    "what the chart shows" and "what the database holds" the same sentence.

    An empty series is a normal answer, not an error — a VM whose agent predates
    resource telemetry has no history and never will until it is updated.

    Access (``api_gateway.vm_access``): whoever may SEE the VM — the same rule that
    lists it, so a row on the caller's screen never has a chart that 404s. Reading
    a machine's load is not administering it. A VM they cannot see is hidden as 404.
    """
    _require_user(request)
    await require_vm(request, vm_id, to="see")
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.state.list_vm_resource_samples(
            ListVmResourceSamplesRequest(vm_id=vm_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception("Failed to read resource history for vm %s", vm_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {
        "samples": [
            {
                "sampled_at": s.sampled_at,
                "cpu_pct": s.cpu_pct,
                "mem_used_bytes": s.mem_used_bytes,
                "mem_total_bytes": s.mem_total_bytes,
                "disk_used_bytes": s.disk_used_bytes,
                "disk_total_bytes": s.disk_total_bytes,
            }
            for s in resp.samples
        ],
    }


@router.post(
    "/{vm_id}/toolkit/update",
    response_model=ToolkitUpdateResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def update_vm_toolkit(request: Request, vm_id: str) -> dict[str, Any]:
    """Trigger a remote council-agent toolkit update for ``vm_id`` (T-VMU).

    Fire-and-forget: fires the orchestrator's ``UpdateToolkitWorkflow``
    toward the latest bundle (read from the manifest) and returns the
    workflow id immediately; the UI polls ``GET /vms`` for
    ``update_status``.  A second trigger while one is in flight collides
    on the deterministic workflow id → ``FAILED_PRECONDITION`` → 409.

    Access (``api_gateway.vm_access``): the caller must be able to USE the VM; one
    they cannot see is 404, one they only see is 403.
    """
    user_id = _require_user(request)
    await require_vm(request, vm_id, to="use", refusal=_MANAGE_DENIED)
    grpc_pool = request.app.state.grpc_pool

    target_bundle_id, _ = await _get_latest_bundle()
    if not target_bundle_id:
        # No manifest ⇒ we don't know what "latest" is; refuse rather than
        # dispatch an update with an empty target the workflow can't verify.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="latest toolkit version is currently unavailable; try again shortly",
        )

    try:
        resp = await grpc_pool.orchestrator.update_toolkit(
            ProtoUpdateToolkitRequest(
                vm_id=vm_id, actor_id=user_id, target_bundle_id=target_bundle_id,
            ),
        )
    except GRPCError as exc:
        if exc.status == GRPCStatus.FAILED_PRECONDITION:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=exc.message or "a toolkit update is already in progress",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception("Failed to start toolkit update for vm %s", vm_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
    return {"workflow_id": resp.workflow_id, "target_bundle_id": target_bundle_id}


@router.delete("/{vm_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_vm(
    request: Request, vm_id: str, purge: bool = False,
) -> None:
    """Revoke a VM, or permanently delete an already-revoked one.

    Two distinct lifecycle operations behind one verb:

    * ``purge=false`` (default) — *revoke*: soft state flip
      (``enrollment_status='revoked'``) plus the cascade onto live
      tokens. The row stays for audit; the agent loses access on its
      next RPC.
    * ``purge=true`` — *delete*: hard-remove an already-revoked row so
      it leaves the Settings list. Refused with 409 if the VM has not
      been revoked first (the agent must lose access before the record
      is purged); 404 if missing/not-owned. The act is recorded in the
      audit log before the row is dropped.

    Both are mutations and deliberately NOT retried — see ``create_vm``.
    """
    user_id = _require_user(request)
    grpc_pool = request.app.state.grpc_pool
    # Only a caller who may USE the VM revokes or deletes it (``api_gateway.vm_access``).
    # The state revoke/delete RPCs filter by ``user_id``; since the gateway has
    # already authorised, pass the VM's real owner so a granted non-owner's
    # operation isn't dropped as NOT_FOUND by that filter.
    vm = await require_vm(request, vm_id, to="use", refusal=_MANAGE_DENIED)
    owner_id = vm.user_id or user_id
    try:
        if purge:
            await grpc_pool.state.delete_developer_vm(
                DeleteDeveloperVmRequest(vm_id=vm_id, user_id=owner_id),
            )
        else:
            await grpc_pool.state.revoke_developer_vm(
                RevokeDeveloperVmRequest(vm_id=vm_id, user_id=owner_id),
            )
    except GRPCError as exc:
        if purge and exc.status == GRPCStatus.FAILED_PRECONDITION:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=exc.message or "VM must be revoked before it can be deleted",
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    except Exception as exc:
        logger.exception(
            "Failed to %s developer VM %s",
            "delete" if purge else "revoke", vm_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


# Public alias used by VMResponse schema — exposed so tests can reuse
# the exact same dict shape without re-duplicating the transform.
__all__ = ["router", "VMResponse"]
