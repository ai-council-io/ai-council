from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Mapping

import jwt
from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
    GetTaskRequest,
    ValidateApiKeyRequest,
    VmAgentTokenState,
)
from ai_council_shared.auth import (
    blind_reading_claim,
    job_claim,
    read_only_claim,
    reads_branch_claim,
    task_claim,
)
from ai_council_shared.blind_reading import reading_blind
from ai_council_shared.forge_providers import FORGE_PROVIDERS
from ai_council_shared.task_status import task_is_finished
from fastapi import Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import ASGIApp

from api_gateway.config import settings
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.grpc_retry import retry_idempotent_grpc

logger = logging.getLogger(__name__)

# Endpoints that do not require authentication
PUBLIC_PATHS: set[str] = {
    "/health/live",
    "/health/ready",
    "/health/startup",
    "/metrics",
    "/docs",
    "/openapi.json",
    "/redoc",
    "/api/v1/auth/login",
    "/api/v1/auth/refresh",
    "/api/v1/auth/logout",
    "/api/v1/auth/setup",
    # OAuth callbacks — these are reached by the browser following a 302
    # from the forge and the request carries no Authorization header. The
    # flow is bound to a user via the `state` query param, which
    # forge-service correlates against an oauth_state row created at /start
    # time (which IS authenticated). One per forge in the shared list, so a
    # forge added there is reachable here without anyone editing this set.
    *(f"/api/v1/auth/forge/{forge}/callback" for forge in FORGE_PROVIDERS),
    # Caddy forward-auth subrequest for the preview-URL gate (T10.3).
    # It carries the ``ai_council_access`` cookie, NOT an Authorization
    # header, so it must bypass the Bearer-token middleware — the
    # endpoint does its own cookie validation + per-task ownership check.
    # Without this entry the middleware 401s the subrequest before the
    # handler runs and the gate never authorises anyone.
    "/api/v1/auth/preview-check",
}

# Public read-only view of a link-shared conversation snapshot (migration
# 025). ONLY the ``GET`` on a single token segment is open — it renders
# from stored text with no project/ownership involved, so an anonymous
# viewer can open a shared link. ``POST /api/v1/shared/{token}/import``
# does NOT match (it has a trailing ``/import`` segment) and stays
# authenticated: minting an editable fork requires a registered user.
_PUBLIC_SHARED_VIEW_RE = re.compile(r"^/api/v1/shared/[^/]+$")

#: Methods a read-only token may use anywhere (ADR-195, KC-2.4).
_READING_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: POST routes that only READ, the one exemption a read-only token gets from the method rule.
#: Each takes its question as a body because the question is a list (paths, a target and its
#: options), and each answers it without writing: conventions and knowledge for paths, a brief,
#: similar implementations. A route is added here only after reading it for writes.
#:
#: Which way this list fails: a reading POST missing from it refuses the knowledge reviewer a
#: tool (403), which its run records as a tool defect (R-KR-12) — loud. A WRITING POST added
#: to it would open that one write; the permission rule (`dependencies`, every action but
#: ``view`` refused) still holds wherever that route asks for a write permission.
READ_ONLY_POST_PATHS: frozenset[str] = frozenset({
    "/api/v1/brief-me-on",
    "/api/v1/check-conventions",
    "/api/v1/find-similar",
})


def _refused_to_a_reader(request: Request) -> Response | None:
    """403 for a read-only token asking anything but a read, or ``None`` to let it through.

    By METHOD rather than by route, so a write route that checks no permission at all — a
    telemetry ingest, a hook endpoint, a route written next month — is refused as well: the
    rule does not depend on every route remembering to ask (ADR-195, KC-2.4, R-KR-40).
    """
    if getattr(request.state, "read_only", False) is not True:
        return None
    if request.method in _READING_METHODS or (
        request.method == "POST" and request.url.path in READ_ONLY_POST_PATHS
    ):
        return None
    logger.warning(
        "refusing %s %s to a read-only token (job=%r): it may read and change nothing",
        request.method, request.url.path, getattr(request.state, "job", ""),
    )
    return Response(
        content=json.dumps({"detail": (
            f"This token reads only: {request.method} {request.url.path} is not a read, and "
            f"the holder — the knowledge reviewer — may change nothing in Council"
        )}),
        status_code=403,
        media_type="application/json",
    )


def _ledger_refusal(resp: GetDeveloperVmResponse) -> str:
    """Why the ledger does not let this ``vm_agent`` token in, or "".

    The VM must be live (ADR-041 phase 4.1), and so must the very token: since RN-5.2 a VM's token can
    be replaced while the VM lives, so a VM-level check alone would let the replaced one in.
    """
    if resp.vm.revoked_at or resp.vm.enrollment_status == "revoked":
        return "VM agent token has been revoked"
    if resp.token_state != VmAgentTokenState.LIVE:
        return "VM agent token is no longer valid: the VM was given a newer token"
    return ""


def _unauthorized(detail: str) -> Response:
    """Return a 401 JSON response.

    HTTPException cannot be raised inside BaseHTTPMiddleware.dispatch()
    because Starlette does not route it through FastAPI exception handlers.
    We return a plain Response instead.
    """
    return Response(
        content=json.dumps({"detail": detail}),
        status_code=401,
        media_type="application/json",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _service_unavailable(detail: str) -> Response:
    """Return a 503 JSON response with ``Retry-After``.

    Used when token validation cannot complete because state-service is
    unreachable or the breaker is open. Distinct from 401 so the UI
    keeps the active session instead of bouncing the user to /login on
    what is really a transient infrastructure blip.
    """
    return Response(
        content=json.dumps({"detail": detail}),
        status_code=503,
        media_type="application/json",
        headers={"Retry-After": "5"},
    )


class AuthMiddleware(BaseHTTPMiddleware):
    """Middleware for JWT and API token authentication.

    Supports two token types:
    - JWT access tokens (start with 'eyJ') — short-lived, used by browser UI
    - API tokens (start with 'aic_') — long-lived, used by MCP server and hooks

    Extracts the token from the Authorization header,
    validates it, and stores user data in request.state.
    """

    def __init__(self, app: ASGIApp, *, public_paths: Iterable[str] = ()) -> None:
        super().__init__(app)
        # PUBLIC_PATHS and the paths the gateway extension serves before sign-in (ADR-230).
        self._public_paths = frozenset(PUBLIC_PATHS) | frozenset(public_paths)

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        # Skip public endpoints
        if request.url.path in self._public_paths:
            return await call_next(request)

        # Public read-only view of a shared conversation snapshot (GET only).
        if request.method == "GET" and _PUBLIC_SHARED_VIEW_RE.fullmatch(
            request.url.path,
        ):
            return await call_next(request)

        # Readiness gate (applies to every authed request). If the app is not
        # fully wired yet — the startup / restart window before the gRPC pool is
        # connected — serving the request would 401 (the stateless JWT path
        # can't reach state-service for nothing, but routes downstream
        # AttributeError on a None pool → 500) or otherwise fail in a way the UI
        # reads as "logged out". Return a retryable 503 instead so the UI's
        # 502/503 retry rides out the blip rather than bouncing the user to
        # /login. (The API-token path keeps its own equivalent guard for the
        # case where the pool exists but the breaker is open.)
        if getattr(request.app.state, "grpc_pool", None) is None:
            return _service_unavailable("Auth backend warming up; retry shortly.")

        # Extract token
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            return _unauthorized("Missing Authorization header")

        if not auth_header.startswith("Bearer "):
            return _unauthorized("Invalid token format. Use: Bearer <token>")

        token = auth_header[7:]  # Strip "Bearer " prefix

        # Route to API token or JWT validation
        if token.startswith("aic_"):
            return await self._validate_api_token(request, call_next, token)
        return await self._validate_jwt(request, call_next, token)

    async def _validate_api_token(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
        token: str,
    ) -> Response:
        """Validate an API token via gRPC call to state-service.

        Failure-mode mapping:

        * Missing pool / breaker open / connection refused / upstream
          fault after retry → **503** with ``Retry-After``. The token
          itself is not in question; mislabelling these as 401 would
          log the user out on a transient state-service blip.
        * gRPC ``UNAUTHENTICATED`` from state-service (gateway's own
          credentials rejected) → **401**. Currently unreachable in
          practice because state-service does not gate its callers,
          but kept explicit so the contract holds if that changes.
        * ``valid=False`` in the response → **401** (bad user token).
        """
        grpc_pool = getattr(request.app.state, "grpc_pool", None)
        if grpc_pool is None:
            # api-gateway not fully wired — infrastructure problem,
            # not a credentials problem.
            return _service_unavailable("Auth backend not initialised")

        # Auth runs on EVERY authenticated request — a single state
        # restart blip would otherwise cascade into a login storm. The
        # retry helper only kicks in on transport / upstream-fault
        # errors; UNAUTHENTICATED still surfaces immediately so bad
        # tokens are never masked as transient.
        try:
            resp = await retry_idempotent_grpc(
                lambda: grpc_pool.state.validate_api_key(
                    ValidateApiKeyRequest(raw_key=token),
                ),
            )
        except RuntimeError as exc:
            # ``grpc_clients._HealingStubProxy`` reports a peer that cannot take the
            # call — breaker open, or unreachable — as ``UpstreamUnavailableError``
            # (ADR-032, ADR-094). Typed rather than matched by message prefix: the
            # unreachable form reads "Service state could not be reached …", and a
            # prefix match sent it to the "unexpected" branch below with a traceback.
            if isinstance(exc, UpstreamUnavailableError):
                logger.warning("API token validation deferred: %s", exc)
                return _service_unavailable(
                    "Auth backend temporarily unavailable; retry shortly.",
                )
            logger.exception("Unexpected RuntimeError during token validation")
            return _service_unavailable("Auth backend error")
        except GRPCError as exc:
            if exc.status == GRPCStatus.UNAUTHENTICATED:
                return _unauthorized(exc.message or "Auth backend rejected request")
            logger.exception("API token validation failed: gRPC %s", exc.status)
            return _service_unavailable(
                "Auth backend unreachable; retry shortly.",
            )
        except Exception:
            # Connection errors that exhausted retry, or any unexpected
            # exception. Fail-safe with 503: better to ask the client
            # to retry than to mislabel a backend outage as bad creds.
            logger.exception("API token validation failed (unexpected)")
            return _service_unavailable(
                "Auth backend unreachable; retry shortly.",
            )

        if not resp.valid:
            return _unauthorized(resp.error_detail or "Invalid API token")

        request.state.user_id = resp.user.id
        request.state.user_email = resp.user.email
        request.state.user_role = resp.user.role or "user"
        request.state.user_roles = [resp.user.role] if resp.user.role else []
        # Extract draft_mode from user settings
        try:
            user_settings = json.loads(resp.user.settings_json or "{}")
            request.state.user_draft_mode = bool(user_settings.get("draft_mode", False))
        except (json.JSONDecodeError, TypeError, AttributeError):
            request.state.user_draft_mode = False
        # API tokens are equivalent to a long-lived session — stamp the
        # discriminator so downstream gates can branch uniformly without
        # checking whether the caller came in via JWT or API key.
        request.state.jwt_type = "session"
        request.state.vm_id = ""
        # ADR-041 phase 4.3: ``aic_`` API tokens are bound to a company at mint time.
        # Stamp the validated key's company so downstream tenant-scoping treats
        # the token like a session in that company. Empty for legacy keys minted
        # before binding (→ no tenant context; admin bypass still applies).
        request.state.company_id = getattr(resp, "company_id", "") or ""
        # An ``aic_`` key belongs to a person with a checkout — the hooks and the
        # MCP client both authenticate with one. Stamped explicitly rather than
        # left unset so no route has to guess what a missing attribute means, and
        # so this path can never inherit the exemption by accident.
        request.state.treeless = False
        # A person's key, never a job's — same reason as above.
        request.state.job = ""
        # Nor ever the knowledge reviewer's narrowing (ADR-195): those two are claims only an
        # in-stack minter writes, and a key carries no claims at all.
        request.state.read_only = False
        request.state.reads_branch = ""
        request.state.blind_reading = False

        return await call_next(request)

    async def _reject_stateful_token(
        self, request: Request, payload: Mapping[str, object], jwt_type: str, vm_id: str,
    ) -> tuple[Response | None, str]:
        """``(rejection, vm_company_id)`` for the two token kinds whose validity lives in state.

        * ``vm_agent`` — :meth:`_reject_if_vm_revoked`; the second half is the VM's company.
        * a session token naming a task (RN-3.1, RN-D20) — :meth:`_reject_if_task_finished`.
        * any other session token — nothing to ask: ``(None, "")`` with no round trip.
        """
        if jwt_type == "vm_agent":
            return await self._reject_if_vm_revoked(request, vm_id, str(payload.get("jti") or ""))
        task_id = task_claim(payload)
        if task_id:
            return await self._reject_if_task_finished(request, task_id), ""
        return None, ""

    async def _reject_if_task_finished(self, request: Request, task_id: str) -> Response | None:
        """Refuse a task token whose task is gone or finished (RN-3.1, RN-D20).

        The token is minted for one claude process that serves every turn of a task, so its
        clock is a backstop and the task's state is what ends it. An outage reads as 503 — the
        holder retries — never as a revoked credential.
        """
        grpc_pool = getattr(request.app.state, "grpc_pool", None)
        if grpc_pool is None:
            return _service_unavailable("Auth backend not initialised")
        try:
            resp = await retry_idempotent_grpc(lambda: grpc_pool.state.get_task(GetTaskRequest(task_id=task_id)))
        except GRPCError as exc:
            if exc.status == GRPCStatus.NOT_FOUND:
                return _unauthorized(f"the task this token acts for ({task_id}) no longer exists")
            logger.warning("task token check failed: gRPC %s", exc.status, exc_info=True)
            return _service_unavailable("Auth backend unreachable; retry shortly.")
        except Exception:
            logger.warning("task token check failed for task %s", task_id, exc_info=True)
            return _service_unavailable("Auth backend unreachable; retry shortly.")
        if task_is_finished(resp.task.status):
            return _unauthorized(
                f"the task this token acts for ({task_id}) is {resp.task.status}: "
                "a task token works only while its task is open",
            )
        return None

    async def _reject_if_vm_revoked(
        self, request: Request, vm_id: str, token_jti: str,
    ) -> tuple[Response | None, str]:
        """Validate a ``vm_agent`` token's VM and the token itself, and resolve the VM's company.

        Returns ``(rejection, company_id)``:

        * ``(Response, "")`` when ``vm_id`` is missing or revoked — the caller
          returns the rejection. ADR-041 phase 4.1 closed the gap where a revoked
          ``vm_agent`` token kept working until ``exp``; state-service being
          unreachable maps to 503 (``Retry-After``) like the ``aic_`` path.
          The ledger must also hold THIS token as live (``_ledger_refusal``).
        * ``(None, company_id)`` when the VM is live — the caller proceeds and
          stamps ``request.state.company_id`` from the **VM ledger** (ADR-041
          phase 7.2), the authoritative tenant for the agent (the JWT carries no
          ``company_id`` claim). Empty for legacy VMs predating tenancy.
        """
        grpc_pool = getattr(request.app.state, "grpc_pool", None)
        if grpc_pool is None:
            return _service_unavailable("Auth backend not initialised"), ""
        try:
            resp = await retry_idempotent_grpc(
                lambda: grpc_pool.state.get_developer_vm(
                    GetDeveloperVmRequest(vm_id=vm_id, token_jti=token_jti),
                ),
            )
        except GRPCError as exc:
            if exc.status == GRPCStatus.NOT_FOUND:
                return _unauthorized("VM not found or revoked"), ""
            logger.exception("vm_agent revocation check failed: gRPC %s", exc.status)
            return _service_unavailable("Auth backend unreachable; retry shortly."), ""
        except RuntimeError as exc:
            if isinstance(exc, UpstreamUnavailableError):
                logger.warning("vm_agent revocation check deferred: %s", exc)
                return _service_unavailable(
                    "Auth backend temporarily unavailable; retry shortly.",
                ), ""
            logger.exception("Unexpected RuntimeError during vm_agent revocation check")
            return _service_unavailable("Auth backend error"), ""
        except Exception:
            logger.exception("vm_agent revocation check failed (unexpected)")
            return _service_unavailable("Auth backend unreachable; retry shortly."), ""

        if refusal := _ledger_refusal(resp):
            return _unauthorized(refusal), ""
        return None, getattr(resp.vm, "company_id", "") or ""

    async def _validate_jwt(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
        token: str,
    ) -> Response:
        """Validate a JWT access token.

        T3.1 (ADR-025) adds ``type`` + ``vm_id`` claims so routes can gate
        on the caller flavour (e.g. future agent-only endpoints reject
        ``type != 'vm_agent'``). Missing ``type`` defaults to ``session``
        for backwards compat with tokens minted before the upgrade — a
        ``vm_agent`` claim requires ``vm_id`` or the token is rejected
        outright (mirrors claude-bridge's ``validate_jwt``).
        """
        try:
            payload = jwt.decode(
                token,
                settings.jwt_secret,
                algorithms=[settings.jwt_algorithm],
            )
        except jwt.ExpiredSignatureError:
            return _unauthorized("Token has expired")
        except jwt.InvalidTokenError as exc:
            return _unauthorized(f"Invalid token: {exc}")

        jwt_type = payload.get("type", "session")
        if jwt_type not in ("session", "vm_agent"):
            return _unauthorized(f"Unknown token type: {jwt_type!r}")
        vm_id = payload.get("vm_id", "") or ""
        if jwt_type == "vm_agent" and not vm_id:
            return _unauthorized("vm_agent token missing 'vm_id' claim")

        # A token a signature alone cannot vouch for is checked against state on every request
        # (`_reject_stateful_token`): a ``vm_agent`` token's VM and ledger row (ADR-041 phase 4.1,
        # which also yield the VM's company, phase 7.2), a task token's task (RN-3.1). Every other
        # session JWT stays stateless.
        rejected, vm_company_id = await self._reject_stateful_token(request, payload, jwt_type, vm_id)
        if rejected is not None:
            return rejected

        request.state.user_id = payload.get("sub")
        request.state.user_email = payload.get("email")
        role = payload.get("role", "user")
        request.state.user_role = role
        request.state.user_roles = payload.get("roles", [role])
        request.state.user_draft_mode = bool(payload.get("draft_mode", False))
        # ADR-041: active company. A session token carries it as a claim (set at
        # login / company-switch); a ``vm_agent`` token has no such claim, so its
        # company is the VM's tenant resolved from the ledger above (phase 7.2) — the
        # agent therefore acts inside its VM's company and the gateway's Phase-3
        # gates isolate it from other tenants.
        if jwt_type == "vm_agent":
            request.state.company_id = vm_company_id
        else:
            request.state.company_id = payload.get("company_id", "") or ""
        # Route gates introduced in later P3 tasks read these two to
        # authorise agent-only operations.
        request.state.jwt_type = jwt_type
        request.state.vm_id = vm_id
        # Whether this caller runs WITHOUT a working tree — an ADR-055 host-runner
        # job, minted in-stack. Only a holder of the signing secret can assert it,
        # which is the whole reason it rides in the token rather than in a header:
        # the two things it decides (a knowledge write may proceed unanchored; a
        # branch this caller names is not an observation) must not be reachable by
        # a caller's own word. Absent → False, so every existing token is a caller
        # WITH a tree.
        request.state.treeless = payload.get("treeless", False) is True
        # Which in-stack job this token was minted for, or "". A name for the signature of
        # what the caller writes — an impediment report — and nothing a gate reads.
        request.state.job = job_claim(payload)
        # The knowledge reviewer's pair (ADR-195, KC-2.4): the holder reads and changes
        # nothing, and reads as the line it judges. Both read by the shared decoders, so this
        # middleware and `validate_jwt` cannot disagree about a spelling.
        request.state.read_only = read_only_claim(payload)
        request.state.reads_branch = reads_branch_claim(payload)
        # The reviewer of a known-answer run (ADR-195, R-KR-20) is not shown what the base says
        # about supersession: the whole request is served blind, and every gRPC call it makes
        # carries the posture onward (`ai_council_shared.blind_reading`).
        request.state.blind_reading = blind_reading_claim(payload)
        refused = _refused_to_a_reader(request)
        if refused is not None:
            return refused

        with reading_blind(request.state.blind_reading):
            return await call_next(request)
