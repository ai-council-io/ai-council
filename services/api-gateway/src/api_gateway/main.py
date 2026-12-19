from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import cast

import uvicorn
from ai_council_shared.extensions import load_extension
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import Depends, FastAPI, Request, status
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import ResponseValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from grpclib import GRPCError
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.exceptions import HTTPException as StarletteHTTPException

from api_gateway.config import settings
from api_gateway.dependencies import require_project_permission
from api_gateway.extension import GatewayExtension
from api_gateway.forge_access_log import gateway_log_config
from api_gateway.grpc_clients import GRPCClientPool, UpstreamUnavailableError
from api_gateway.grpc_errors import grpc_error_response
from api_gateway.middleware.auth import AuthMiddleware
from api_gateway.middleware.correlation import CorrelationIDMiddleware
from api_gateway.middleware.peer_wait import PeerWaitMiddleware
from api_gateway.middleware.rate_limit import limiter
from api_gateway.middleware.telemetry import TelemetryMiddleware
from api_gateway.response_fidelity import (
    declare_response_model_drops,
    observable_route_count,
)
from api_gateway.routes import (
    admin_companies,
    admin_roles,
    analysis,
    architecture,
    auth,
    branch_sweeps,
    code_search,
    companies,
    conventions,
    conversations,
    copy_selection,
    dashboard,
    defects,
    directories,
    drift,
    enforcement,
    entity_context,
    export,
    forge_admin,
    forge_credentials,
    forge_oauth,
    graph,
    health,
    health_score,
    hook_machines,
    import_knowledge,
    jobs,
    knowledge,
    knowledge_import_runs,
    knowledge_review,
    metrics,
    profile,
    project_data,
    projects,
    quality,
    query,
    reanalyze,
    requirements,
    search,
    session_memo,
    stack_guidance,
    stats,
    system_config,
    system_health,
    task_ws,
    tasks,
    technologies,
    telemetry,
    ticket_credentials,
    ticket_sources,
    tickets,
    tree,
    usages,
    users,
    vms,
)
from api_gateway.routes import (
    agent_impediment_reports as agent_impediment_reports_route,
)
from api_gateway.routes import (
    agent_impediments as agent_impediments_route,
)
from api_gateway.routes import (
    response_fidelity as response_fidelity_route,
)
from api_gateway.routes import review as review_route
from api_gateway.routes import review_activity as review_activity_route
from api_gateway.strict_query import reject_unknown_query_params
from api_gateway.uuid_guard import enforce_uuid_path_params

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage API Gateway lifecycle.

    Initializes the gRPC connection pool on startup
    and closes it on shutdown.
    """
    # Startup
    # The extension's peers join the pool here (ADR-230): `create_app` set it before startup.
    grpc_pool = GRPCClientPool(app.state.extension.grpc_services())
    app.state.grpc_pool = grpc_pool

    # authz permission-cache invalidation subscriber (ADR-041, phase 2.3.b).
    # Best-effort — if NATS is down the gateway still starts (cache → TTL).
    from api_gateway.authz_subscriber import start_authz_subscriber
    app.state.authz_nats = await start_authz_subscriber(settings.nats_url)

    # Fleet-wide agent-bundle drift (`vm_toolkit_health`). A background pass rather
    # than a per-request computation: the comparison already existed on the Settings
    # page, and that is exactly why nobody noticed a VM six days behind — it only
    # happened while a human was looking at it.
    from api_gateway import vm_toolkit_health
    app.state.vm_toolkit_task = asyncio.create_task(vm_toolkit_health.run_forever(app))

    logger.info("API Gateway started, gRPC pool initialized")
    yield
    # Shutdown
    task = getattr(app.state, "vm_toolkit_task", None)
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    if app.state.authz_nats is not None:
        await app.state.authz_nats.drain()
    await grpc_pool.close_all()
    from api_gateway.token_store import close_redis
    await close_redis()
    # Its own pool, so its own close: `branch_memo` connects lazily on the first
    # observation, and a process that served no edits never opens one at all.
    from api_gateway.branch_memo import close_redis as close_branch_memo_redis
    await close_branch_memo_redis()
    logger.info("API Gateway stopped, gRPC pool closed")


# App-level dependencies applied to EVERY route — HTTP and WebSocket alike
# (FastAPI runs global dependencies on WS upgrades too, so anything added here
# must inject HTTPConnection, not Request). Route-level unit tests must build
# their app with these same dependencies so they exercise the prod dependency
# chain — a bare FastAPI() hides handshake-breaking bugs in global deps.
GLOBAL_DEPENDENCIES = [
    Depends(reject_unknown_query_params),
    # Edge guard: a malformed UUID path param (e.g. a literal "undefined")
    # returns 404 (WS: close 4404) instead of reaching a UUID-typed query and
    # surfacing as a 500. Runs before per-route RBAC deps (app-level
    # dependencies execute first), so the bad id never hits downstream.
    Depends(enforce_uuid_path_params),
]


#: How much of an offending value is worth logging. Enough to recognise the
#: shape (``[]``, ``{}``, a short string); never a whole document.
_RESPONSE_VALIDATION_INPUT_CHARS = 120


async def _response_validation_handler(
    request: Request, exc: Exception,
) -> JSONResponse:
    """Name the field that failed to serialise, in the log AND in the response.

    A ``ResponseValidationError`` means the gateway cannot represent data it
    already fetched — a schema drifting away from what the store actually
    holds, not a client mistake. FastAPI's default turns it into a bare
    ``Internal Server Error``, and the field path survives only inside a
    traceback: on 2026-07-28 one stored convention with an empty condition
    list took down the whole list endpoint, and locating it meant reading
    container logs by hand. Both halves of that are fixed here — the log line
    carries route + field path, and the caller is told which field broke
    instead of being handed an anonymous 500.

    The offending VALUE is truncated in the log and never echoed to the
    caller: the response body it came from may hold another tenant's data.
    """
    errors = exc.errors() if isinstance(exc, ResponseValidationError) else []
    fields = [".".join(str(part) for part in err.get("loc", ())) for err in errors]
    logger.error(
        "Response validation failed for %s %s — %s",
        request.method,
        request.url.path,
        "; ".join(
            f"{field}: {err.get('msg', '')} (got {_truncate(err.get('input'))})"
            for field, err in zip(fields, errors, strict=False)
        )
        or "no field detail",
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": (
                "Response validation failed — the stored data does not match "
                "the API schema at: " + ", ".join(fields)
                if fields
                else "Response validation failed"
            ),
        },
    )


async def _upstream_unavailable_handler(
    request: Request, exc: Exception,
) -> JSONResponse:
    """503 for a call the circuit breaker refused, whichever route it came from.

    Not logged here: ``grpc_clients._breaker_open_error`` logs the refusal at the one
    place that knows both the service and the RPC. The body is the refusal's own text,
    the same one the hand-written catch sites put there, so a caller sees one shape.
    """
    return JSONResponse(status_code=503, content={"detail": str(exc)})


def _refusal_behind(exc: BaseException) -> UpstreamUnavailableError | None:
    """The typed refusal an exception was raised while handling, if any — through `__cause__`
    and `__context__`, which Python sets on every exception raised inside an `except` block."""
    seen: set[int] = set()
    link: BaseException | None = exc
    while link is not None and id(link) not in seen:
        if isinstance(link, UpstreamUnavailableError):
            return link
        seen.add(id(link))
        link = link.__cause__ or link.__context__
    return None


async def _http_exception_handler(request: Request, exc: Exception) -> Response:
    """FastAPI's own answer to an `HTTPException`, except an anonymous 500 raised while handling a
    refused call — that 500 is the refusal, and is answered as one (503, its own text).

    95 route catch sites (an AST walk of the gateway, 2026-10-08) wrap a pool call in a broad
    `except Exception` that answers 500. The application answers the typed refusal 503 for every
    route (`_upstream_unavailable_handler`), but a broad catch reaches it first: during a 33-second
    vector-service restart `/knowledge-similar` answered "500 Search failed", and the UI repeats a
    read on 503, not on 500 (ADR-124). One reading here covers every such site, including the next.

    Only 500: a route that chose another status while the refusal was in flight meant that status.
    """
    http_error = cast("StarletteHTTPException", exc)  # registered for this type, and only for it
    if http_error.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR:
        refusal = _refusal_behind(http_error)
        if refusal is not None:
            return await _upstream_unavailable_handler(request, refusal)
    return await http_exception_handler(request, http_error)


def _truncate(value: object) -> str:
    text = repr(value)
    if len(text) <= _RESPONSE_VALIDATION_INPUT_CHARS:
        return text
    return text[:_RESPONSE_VALIDATION_INPUT_CHARS] + "…"


def _include_project_feature_routers(app: FastAPI) -> None:
    """Project-feature routers gated whole on one permission, in registration order.

    Gated on the RBAC permission model + cross-company isolation (ADR-041, phase 3.2):
    ``require_project_permission`` resolves the project, hides cross-company projects as 404,
    applies the owner bypass and the per-feature grant. knowledge/conventions *write* endpoints
    are refined to the ``edit`` action in phase 3.2.b.
    """
    _proj = require_project_permission
    app.include_router(graph.router, dependencies=[Depends(_proj("graph", "view"))])
    app.include_router(stats.router, dependencies=[Depends(_proj("quality", "view"))])
    app.include_router(dashboard.router)
    app.include_router(tree.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(search.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(jobs.router, dependencies=[Depends(_proj("quality", "view"))])
    app.include_router(branch_sweeps.router)
    app.include_router(quality.router, dependencies=[Depends(_proj("quality", "view"))])
    app.include_router(metrics.router, dependencies=[Depends(_proj("quality", "view"))])
    app.include_router(health_score.router, dependencies=[Depends(_proj("quality", "view"))])
    app.include_router(architecture.router, dependencies=[Depends(_proj("compliance", "view"))])
    app.include_router(entity_context.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(usages.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(code_search.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(drift.router, dependencies=[Depends(_proj("compliance", "view"))])
    app.include_router(import_knowledge.router, dependencies=[Depends(_proj("knowledge", "edit"))])
    app.include_router(technologies.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(stack_guidance.router, dependencies=[Depends(_proj("code", "view"))])
    app.include_router(defects.router, dependencies=[Depends(_proj("knowledge", "view"))])


def _include_admin_pages(app: FastAPI) -> None:
    """The routers under ``/api/v1/admin`` behind the administrator's pages, in registration order."""
    # Admin role / permission-matrix management (gated per-route on platform
    # admin OR Company Manager of the target company; ADR-041 phase 6.1).
    app.include_router(admin_roles.router)
    app.include_router(system_health.router)
    app.include_router(hook_machines.admin_router)
    app.include_router(project_data.router)
    app.include_router(response_fidelity_route.router)
    app.include_router(agent_impediments_route.router)


def _add_middleware(app: FastAPI, extension: GatewayExtension) -> None:
    """The middleware, innermost first: Starlette runs the last added outermost."""
    # How long the caller waits for a restarting gRPC peer (ai_council_shared.peer_wait)
    app.add_middleware(PeerWaitMiddleware)

    # Telemetry (request logging, OpenTelemetry)
    app.add_middleware(TelemetryMiddleware)

    # Correlation ID
    app.add_middleware(CorrelationIDMiddleware)

    # Authentication (JWT + API token dual-mode)
    app.add_middleware(AuthMiddleware, public_paths=extension.public_paths())

    # The extension's middleware runs before authentication and inside CORS (ADR-230).
    app.state.extension = extension
    extension.install(app)

    # CORS — added LAST so it is OUTERMOST: CORS headers are then applied to
    # EVERY response, including the short-circuits from auth and the extension (a
    # browser otherwise sees an opaque CORS error instead of the real status),
    # and preflight OPTIONS are answered before those gates.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def create_app(extension: GatewayExtension | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    ``extension`` is what a paid build adds (ADR-230); left out, the one the build ships, which is
    the open gateway when it ships none.
    """
    if extension is None:
        extension = load_extension("api_gateway", GatewayExtension)
    app = FastAPI(
        title="AI Council API",
        description="API for analyzing architecture of code projects",
        version="0.1.0",
        lifespan=lifespan,
        dependencies=GLOBAL_DEPENDENCIES,
    )

    _add_middleware(app, extension)

    # Rate limiting
    app.state.limiter = limiter
    # slowapi's handler is typed for its own ``Request[State]`` flavour;
    # FastAPI's ``add_exception_handler`` accepts the broader Starlette
    # contract so the variance is benign at runtime.
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # pyright: ignore[reportArgumentType]

    # A response the gateway cannot serialise names the offending field
    # instead of collapsing into an anonymous 500 (see the handler).
    app.add_exception_handler(ResponseValidationError, _response_validation_handler)

    # A call the breaker refused is a 503 on every route, including the ones with no
    # hand-written catch for it (see UpstreamUnavailableError).
    app.add_exception_handler(UpstreamUnavailableError, _upstream_unavailable_handler)
    # ...and a route that caught the refusal itself and answered an anonymous 500 is read back
    # as the refusal it swallowed (see the handler).
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)

    # A gRPC status no route turned into a response — a bare re-raise, a route with no
    # catch — is answered by the same table the routes use, with the server's sentence
    # (ADR-122). Without it FastAPI answered text/plain 500 whatever the status was.
    app.add_exception_handler(GRPCError, grpc_error_response)

    # --- Routes ---
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(companies.router)
    _include_admin_pages(app)
    # The reporting half is NOT admin-gated — see its module docstring: the
    # agents that most need to complain are the least likely to hold an admin
    # token, so gating it would filter out the reports it exists to collect.
    app.include_router(agent_impediment_reports_route.router)
    app.include_router(admin_companies.router)
    app.include_router(projects.router)
    app.include_router(ticket_sources.router)
    app.include_router(analysis.router)
    app.include_router(query.router)
    _include_project_feature_routers(app)
    # Review (ADR-088) gates PER ROUTE inside its own module, like conventions and
    # knowledge below. It was single-action and gated here until `RunReview`
    # existed; a `view` gate at this site would now make a run require view AND
    # run, so a role granted exactly `review:run` could not start one.
    app.include_router(review_route.router)
    # What is going on with a line's review (ADR-184) — gated per route for the same reason.
    app.include_router(review_activity_route.router)
    # conventions / knowledge mix reads and writes in one router, so they gate
    # per-route inside their own module (view on reads, edit on writes; phase 3.2.b)
    # rather than at the router level — keeping the two actions independent.
    app.include_router(conventions.router)
    app.include_router(session_memo.router)
    app.include_router(knowledge.router)
    app.include_router(knowledge_review.router)
    app.include_router(requirements.router)
    # Read-only ticket projection (ADR-056), gated on the dedicated
    # ``project_feature:tickets`` view grant (authz catalog).
    app.include_router(tickets.router, dependencies=[Depends(require_project_permission("tickets", "view"))])
    # Self-gated in the handler: a copy spans two projects and a set of kinds (view on source,
    # view/edit on target per kind); a run's poll asks for the grant that starts its kind (ADR-215).
    app.include_router(copy_selection.router)
    app.include_router(knowledge_import_runs.router)
    app.include_router(reanalyze.router, dependencies=[Depends(require_project_permission("quality", "edit"))])
    # Not project-feature gated here: export (own owner-check), and the non-
    # /projects routers below.
    app.include_router(export.router)
    app.include_router(directories.router)
    app.include_router(conversations.router)
    app.include_router(enforcement.router)
    app.include_router(telemetry.router)
    app.include_router(forge_oauth.router)
    app.include_router(forge_credentials.router)
    app.include_router(ticket_credentials.router)
    app.include_router(users.router)
    app.include_router(system_config.router)
    app.include_router(forge_admin.router)
    app.include_router(profile.router)
    app.include_router(hook_machines.router)
    app.include_router(vms.router)
    app.include_router(tasks.router)
    # P6.5, T6.10.f — workspace chat WebSocket.  Registered after
    # tasks.router so /api/v1/ws/tasks/{id} sits next to the REST
    # task endpoints in the auto-generated OpenAPI tree.
    app.include_router(task_ws.router)
    app.routes.append(metrics_route())

    # Every route is registered by now, so this is the only moment the full set is
    # knowable without a list somebody maintains (audit AF-117). A `response_model`
    # narrower than what its handler returns removes the extra keys silently; this
    # makes every removal say so in the log, and changes no response.
    # Kept on app.state, not just logged: the admin panel needs the WATCHED count
    # as the frame for the OBSERVED one. Without it a reader cannot tell a clean
    # report from a process that has served nothing yet, which is the whole
    # distinction the fidelity route exists to make.
    app.state.response_fidelity_routes = declare_response_model_drops(app)
    # Watched is NOT the same as observable: the wrapper can only compare keys on a
    # handler that returns a dict, so a route returning a pydantic model is wrapped
    # and mute forever. Measured 2026-09-01: 127 watched, 67 observable. The panel
    # needs both or its coverage denominator counts rows that cannot answer.
    app.state.response_fidelity_observable = observable_route_count(app)
    logger.info(
        "response fidelity declared on %d routes (%d can report; the rest return models)",
        app.state.response_fidelity_routes,
        app.state.response_fidelity_observable,
    )

    instrument_fastapi(app)
    return app


# Application instance for uvicorn
app = create_app()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # Here and not beside ``app = create_app()`` above: that line runs on every import, and every
    # test that imports this module would install an exporter aimed at a collector that is not
    # there. ``python -m api_gateway.main`` is how the container starts.
    setup_tracing(settings)
    # Pass the app OBJECT (not the "module:app" import string) so launching
    # via ``python -m api_gateway.main`` doesn't import the module twice and
    # build the app twice.
    uvicorn.run(
        app,
        # ``python:S8392`` / ruff ``S104`` flag the wildcard bind. Deliberate,
        # and it is the ONLY correct value here: this block IS the container
        # entry point (``CMD ["python", "-m", "api_gateway.main"]``), so the
        # process listens inside its own network namespace and 127.0.0.1 would
        # make the gateway unreachable from every other container and from the
        # published port. What is exposed to the outside is decided by compose's
        # ``ports:``, not here. Same reasoning, same marker, as agent-gateway's
        # health server and mcp-server's ``_HOST``.
        host="0.0.0.0",  # noqa: S104 — container-internal; published selectively by compose
        port=settings.http_port,
        reload=False,
        log_config=gateway_log_config(),
        # WS protocol-level keepalive is DISABLED on purpose: Safari over LAN
        # does not reliably answer protocol PONGs, so an enabled keepalive
        # tears the socket down on ``ws_ping_timeout`` every ~15-20s. The
        # application-level keepalive (``_app_heartbeat`` in task_ws.py emits a
        # JSON ``{"type": "ping"}`` every 10s) keeps connections alive instead.
        #
        # CRITICAL: ``None`` is the ONLY value that disables keepalive. Do NOT
        # use 0 — the websockets keepalive guard is ``if self.ping_interval is
        # None: return`` (websockets/legacy/protocol.py), so 0 leaves keepalive
        # ENABLED and the loop degenerates to ``while True: await
        # asyncio.sleep(0); await self.ping()`` — thousands of PING frames/sec
        # per connection, pegging the event loop at ~100% CPU (incident
        # 2026-06-17, was set via the old Dockerfile ``--ws-ping-interval 0``).
        ws_ping_interval=None,
        ws_ping_timeout=None,
    )
