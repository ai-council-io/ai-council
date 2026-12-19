from __future__ import annotations

import asyncio
import atexit
import contextlib
import logging
import os
from collections.abc import AsyncIterator
from typing import TypedDict

from ai_council_shared.mcp_config import MCP_MAX_REQUEST_BODY_BYTES
from mcp.server.mcpserver import MCPServer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from mcp_server.incoming import RequestCaptureMiddleware
from mcp_server.tool_view import CouncilMCPServer, ListChangedCapability

logger = logging.getLogger(__name__)

# mcp 2.x moved the transport settings off the constructor and onto `run()`
# (`host` / `port` / `streamable_http_path` are no longer accepted here — passing
# them raises TypeError at import time). Kept together in one place below.
_HOST = "0.0.0.0"  # noqa: S104 — container-internal; published selectively by compose
_PORT = 8080
_HTTP_PATH = "/mcp"


class HttpRunOptions(TypedDict):
    host: str
    port: int
    streamable_http_path: str
    max_request_body_size: int


def http_run_options() -> HttpRunOptions:
    """What `main()` hands `mcp.run` for the HTTP transport — the body limit is the one a bridge measures against."""
    return HttpRunOptions(host=_HOST, port=_PORT, streamable_http_path=_HTTP_PATH,
                          max_request_body_size=MCP_MAX_REQUEST_BODY_BYTES)

# RequestCaptureMiddleware is what makes `incoming_request()` work at all under
# mcp 2.x: the SDK no longer keeps the request in an ambient ContextVar, so the
# Authorization-forwarding and telemetry session-id paths both depend on this
# being installed. See mcp_server.incoming.
@contextlib.asynccontextmanager
async def _telemetry_lifespan(_server: MCPServer) -> AsyncIterator[None]:
    """Drain telemetry on graceful shutdown, on the loop that owns the queue.

    ``atexit`` alone could not do this, for two independent reasons (audit
    AF-190, measured 2026-08-26):

    * **It does not run on SIGTERM**, which is what ``docker stop`` sends. Probe
      with controls: uvicorn + SIGTERM -> the handler did NOT run; uvicorn +
      SIGINT -> it did (so the probe can see a run); a bare process + SIGTERM ->
      did not. So every ordinary container restart discarded whatever the
      dispatcher was holding — including the ``ingest_gap`` ledger, whose whole
      job is to report that events were lost. A deploy is exactly when gaps
      accumulate, and a deploy is when this container gets recreated.
    * **It drains on the wrong loop.** ``atexit`` fires once the serving loop is
      gone, so ``asyncio.run(shutdown())`` builds a fresh one while the queue and
      the flush task belong to the loop MCPServer was serving on.

    ASGI lifespan has neither problem: uvicorn runs the shutdown half as part of
    its graceful stop, inside the serving loop.

    The ``atexit`` hook stays and is not redundant: **stdio transport has no ASGI
    lifespan at all**, so there it is the only drain. Running both costs nothing —
    ``telemetry.shutdown()`` clears its module-level runtime and returns
    immediately on a second call.

    STARTUP deliberately stays where it is (lazy, on the first tool call). Moving
    it here would change when identity resolution and gRPC channels happen, which
    is a separate decision from making shutdown reachable.
    """
    try:
        yield
    finally:
        from mcp_server.telemetry import shutdown as telemetry_shutdown

        try:
            await telemetry_shutdown()
        except Exception:
            logger.warning(
                "telemetry drain on lifespan shutdown failed (events may be lost)",
                exc_info=True,
            )


# CouncilMCPServer lists and serves each connection the tools of ITS view (ADR-192); the
# registry below is shared by every connection and is never narrowed after start-up.
# ListChangedCapability tells clients that a session's list can change.
mcp = CouncilMCPServer(
    "ai-council",
    middleware=[RequestCaptureMiddleware(), ListChangedCapability()],
    lifespan=_telemetry_lifespan,
)


@mcp.custom_route("/health/live", methods=["GET"])
@mcp.custom_route("/health/ready", methods=["GET"])
@mcp.custom_route("/health/startup", methods=["GET"])
async def health_check(request: Request) -> JSONResponse:
    """Health check endpoint for Docker/K8s probes."""
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/metrics", methods=["GET"])
async def metrics(request: Request) -> Response:
    """Prometheus metrics endpoint."""
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ---------------------------------------------------------------------------
# Feature-flag helpers (read once at import time)
# ---------------------------------------------------------------------------

_TRUE_VALUES = {"1", "true", "yes", "on"}


def _flag_enabled(env_var: str, *, default: bool = True) -> bool:
    """Read a boolean feature flag from environment."""
    raw = os.getenv(env_var)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE_VALUES


ENFORCEMENT_TOOLS_ENABLED = _flag_enabled("AI_COUNCIL_ENFORCEMENT_TOOLS_ENABLED")
REFLECTION_TOOLS_ENABLED = _flag_enabled("AI_COUNCIL_REFLECTION_TOOLS_ENABLED")

# Import tool modules to register them (order matters for noqa)
import mcp_server.tools.analysis  # noqa: F401, E402
import mcp_server.tools.conventions_tool  # noqa: F401, E402
import mcp_server.tools.export  # noqa: F401, E402
import mcp_server.tools.impediments  # noqa: F401, E402
import mcp_server.tools.import_knowledge  # noqa: F401, E402
import mcp_server.tools.local_review  # noqa: F401, E402

if ENFORCEMENT_TOOLS_ENABLED:  # noqa: E402
    import mcp_server.tools.enforcement  # noqa: F401, E402
else:
    logger.info("enforcement tools disabled via AI_COUNCIL_ENFORCEMENT_TOOLS_ENABLED=false")

import mcp_server.tools.defects_tool  # noqa: F401, E402
import mcp_server.tools.deployment  # noqa: F401, E402
import mcp_server.tools.graph  # noqa: F401, E402
import mcp_server.tools.knowledge_files_tool  # noqa: F401, E402
import mcp_server.tools.knowledge_tool  # noqa: F401, E402
import mcp_server.tools.metrics  # noqa: F401, E402
import mcp_server.tools.problems  # noqa: F401, E402
import mcp_server.tools.projects  # noqa: F401, E402
import mcp_server.tools.requirements  # noqa: F401, E402
import mcp_server.tools.search  # noqa: F401, E402
import mcp_server.tools.stack  # noqa: F401, E402
import mcp_server.tools.task_workspace  # noqa: F401, E402
import mcp_server.tools.tickets  # noqa: F401, E402

if REFLECTION_TOOLS_ENABLED:  # noqa: E402
    import mcp_server.tools.reflection  # noqa: F401, E402
else:
    logger.info("reflection tools disabled via AI_COUNCIL_REFLECTION_TOOLS_ENABLED=false")

# The build's own tools join the registry here, before the profile and every start-up pass judge it
# (`mcp_server.extension`); the open build registers none.
from mcp_server.extension import build_extension  # noqa: E402

build_extension().register_tools(mcp)

# ---------------------------------------------------------------------------
# Profile-based tool filtering (must run BEFORE telemetry wrapping)
# ---------------------------------------------------------------------------

from mcp_server.profile import apply_profile, get_active_profile  # noqa: E402

ACTIVE_PROFILE = get_active_profile()
_profile_kept, _profile_removed = apply_profile(mcp, ACTIVE_PROFILE)


def _bootstrap_telemetry() -> None:
    """Build the telemetry runtime and wrap every tool with middleware.

    This runs **synchronously** before ``mcp.run()`` takes over the event
    loop. Background tasks (dispatcher + session detector) are **not**
    started here because MCPServer owns its own loop; instead the wrapper
    calls :func:`ensure_started` idempotently on the first tool invocation
    so background tasks end up bound to the same loop that services
    requests.

    Shutdown goes through the ASGI lifespan (``_telemetry_lifespan``) on the HTTP
    transports — the only path SIGTERM reaches and the only one that drains on the
    serving loop. The ``atexit`` hook below is the fallback for **stdio**, where
    there is no lifespan; both may run because the drain is idempotent. AF-190.
    """
    from mcp_server.telemetry import shutdown as telemetry_shutdown
    from mcp_server.telemetry.startup import build_runtime
    from mcp_server.telemetry.wrap import wrap_all_tools

    try:
        runtime = build_runtime()
    except Exception:
        logger.warning("telemetry runtime build failed — tools will run uninstrumented", exc_info=True)
        return

    try:
        wrap_all_tools(
            mcp,
            context_provider=runtime.context_provider,
            dispatcher=runtime.dispatcher,
            session_detector=runtime.session_detector,
        )
    except Exception:
        logger.warning("wrap_all_tools failed", exc_info=True)

    def _shutdown_hook() -> None:
        try:
            asyncio.run(telemetry_shutdown())
        except Exception:
            logger.warning("telemetry shutdown hook failed (events may be lost)", exc_info=True)

    atexit.register(_shutdown_hook)


def _init_mode_manager() -> None:
    """Register the switch_mode tool and initialize the ModeManager.

    Runs AFTER ``_bootstrap_telemetry()`` because switch_mode is registered here, after the
    telemetry sweep, and is wrapped on its own. The ModeManager holds only configuration — which
    profiles, contexts and modes exist; each connection's view is kept per connection and never
    changes the registry (ADR-192), so nothing here is snapshotted.

    Startup order:
      1. Register switch_mode tool (via import)
      2. Wrap ONLY switch_mode with telemetry (not all tools — they're already wrapped)
      3. Init ModeManager
    """
    # 1. Register switch_mode tool (imported to trigger @mcp.tool() decorator)
    import mcp_server.tools.switch_mode  # noqa: F401, PLC0415
    from mcp_server.mode_manager import init_mode_manager  # noqa: PLC0415
    from mcp_server.telemetry.startup import get_runtime  # noqa: PLC0415
    from mcp_server.telemetry.wrap import wrap_single_tool  # noqa: PLC0415

    # 2. Wrap ONLY switch_mode — other tools are already wrapped by _bootstrap_telemetry
    runtime = get_runtime()
    if runtime is not None and runtime.enabled:
        try:
            wrap_single_tool(
                mcp,
                "switch_mode",
                context_provider=runtime.context_provider,
                dispatcher=runtime.dispatcher,
                session_detector=runtime.session_detector,
            )
        except Exception:
            logger.warning("wrap switch_mode failed", exc_info=True)

    # 3. Init ModeManager — the configuration every connection's view is resolved against
    context_name = os.getenv("AI_COUNCIL_MCP_CONTEXT", "standalone").strip() or "standalone"
    init_mode_manager(profile_name=ACTIVE_PROFILE, context_name=context_name)


#: Routes for the hooks sit under the MCP endpoint's path: a hook knows that endpoint — the one the
#: install registered for the bridge — and nothing else, and the ui nginx passes `/mcp/hooks/` to
#: this server (`ui/nginx-server-common.conf`; held by
#: `tests/unit/test_mcp_server/test_every_hook_route_is_served_and_proxied.py`).
#: Addresses hooks of an earlier release still call, each served by the handler of the route that
#: replaced it (old address -> current one). The hooks of release-2026-10-31 ask
#: `<mcp_url>/reflection/completion-check` with the packaged `mcp_url` `http://localhost:8090`, and an
#: install updates its hooks only at its next session start (`council-hooks self-update`); without this the end
#: of every turn in between told the person "completion checkpoint not delivered". Remove an entry
#: once a release whose hooks no longer call it has been deployed and has had its installs' sessions
#: restarted. Held by tests/unit/test_mcp_server/test_a_hook_of_the_previous_release_still_gets_its_checkpoint.py.
LEGACY_HOOK_ROUTES: dict[str, str] = {
    "/reflection/completion-check": "/mcp/hooks/completion-check",
}


@mcp.custom_route("/reflection/completion-check", methods=["GET"])
@mcp.custom_route("/mcp/hooks/completion-check", methods=["GET"])
async def reflection_completion_check(request: Request) -> Response:
    """Render the completion checklist for the deterministic Stop hook (A1).

    Same data path and template as the ``think_about_whether_you_are_done``
    MCP tool, exposed over HTTP so the checkpoint is delivered by the hook
    harness instead of depending on the agent remembering to call a tool.

    Query params:
        project: project UUID or name (required)
        edited_files: comma-separated relative paths (optional)
        budget_chars: the characters the agent's turn-end channel carries whole (optional; a
            positive integer — absent renders the whole checklist)
    """
    from mcp_server.client import resolve_project  # noqa: PLC0415
    from mcp_server.incoming import override_authorization  # noqa: PLC0415
    from mcp_server.reflection_core import render_completion_check  # noqa: PLC0415

    auth = request.headers.get("authorization")
    if not auth:
        return PlainTextResponse("missing Authorization header", status_code=401)
    project = (request.query_params.get("project") or "").strip()
    if not project:
        return PlainTextResponse("missing required query param: project", status_code=400)
    edited_raw = request.query_params.get("edited_files") or ""
    edited_files = [f.strip() for f in edited_raw.split(",") if f.strip()]
    # The hook of the previous release: a flag that a rulebook went out, never which rules it carried,
    # so the checklist claims none of them arrived (`render_completion_check`). Absent means "not
    # delivered", which renders the full bodies. The current hook POSTs its window's record below.
    rules_delivered = (request.query_params.get("rules_delivered") or "") in {"1", "true"}
    budget_raw = request.query_params.get("budget_chars")
    budget = int(budget_raw) if budget_raw is not None and budget_raw.isdigit() else None
    if budget_raw is not None and not budget:
        return PlainTextResponse("budget_chars must be a positive integer", status_code=400)
    try:
        with override_authorization(auth):
            project_id = await resolve_project(project)
            text = await render_completion_check(
                project_id, edited_files or None,
                rules_already_delivered=rules_delivered, budget_chars=budget,
            )
    except Exception:
        logger.exception("completion-check render failed for project %s", project)
        return PlainTextResponse("completion-check unavailable", status_code=503)
    return PlainTextResponse(text)


@mcp.custom_route("/mcp/hooks/completion-check", methods=["POST"])
async def hook_completion_check(request: Request) -> Response:
    """Render the completion checklist for the Stop hook from what it knows: the uncommitted files
    and the record of the project rules its reader's window holds.

    Body (JSON): ``project`` (UUID or name), ``edited_files`` (list), ``window`` (fqn → version the
    window holds, or null when the hook keeps no record), ``rulebook_in_window`` (a rulebook went
    out, whether or not its record survived), ``budget_chars`` (optional: the characters the agent's
    turn-end channel carries whole). Answer: the checklist as text. The GET above is the previous
    release's hook, which sends a flag and no record.
    """
    from mcp_server.hook_delivery.route import answer_completion_check  # noqa: PLC0415

    return await answer_completion_check(request)


@mcp.custom_route("/mcp/hooks/project-rules", methods=["POST"])
async def hook_project_rules(request: Request) -> Response:
    """Render the project's rulebook, or one turn of its rotation, for a hook channel (HK-1.2).

    Body (JSON): ``project`` (UUID or name), ``channel`` (``rules_per_prompt`` or
    ``rulebook_at_start``: whose of the person's limits governs) and ``budget_chars`` (its ceiling),
    ``spent_chars`` (what the session was handed so far, by the hook's count), ``limits_max_age_s``
    (optional: how fresh a read of the person's limits it needs), ``cursor`` (absent: not a
    rotation; "": its top), ``window`` and ``held`` (fqn → version the reader's window holds since
    its rulebook, and what its prompts brought before it). Answer (JSON): ``text``, ``versions``
    (rows to record once the text reached the reader; null: record nothing), ``next_cursor``
    (null: leave it), ``session_spent``, ``person_has_limits`` and ``person_limit_chars`` (the cap
    the person's limits set here; null: none). The person's limits are read here, with the
    caller's token (`hook_delivery/person_limits.py`). Refusals keep the refuser's status:
    `mcp_server.hook_delivery.route`.
    """
    from mcp_server.hook_delivery.route import answer_project_rules  # noqa: PLC0415

    return await answer_project_rules(request)


@mcp.custom_route("/mcp/hooks/file-context", methods=["POST"])
async def hook_file_context(request: Request) -> Response:
    """Render what the Read and edit hook delivers about one file (HK-1.2).

    Query string: the hook's `context-for-path` query (``path``, ``branch``, ``session_id``, ``held``
    and the rest), forwarded to the gateway as written, with the person's redelivery window put in.
    Body (JSON): ``project`` (UUID or name), ``budget_chars`` / ``inline_chars`` (the channel's
    ceilings), ``spent_chars`` and ``limits_max_age_s`` (as for the rules), ``window`` (rule key →
    seconds since delivered, fqns shown) and ``place``. Answer (JSON): ``text``, ``convention_keys``,
    ``knowledge_shown``, ``receipt`` and ``report`` — what the hook records once the text reached the
    reader — then ``session_spent`` and ``person_has_limits``. Refusals keep the refuser's status:
    `mcp_server.hook_delivery.route`.
    """
    from mcp_server.hook_delivery.route import answer_file_context  # noqa: PLC0415

    return await answer_file_context(request)


@mcp.custom_route("/mcp/hooks/project", methods=["GET"])
async def hook_project(request: Request) -> Response:
    """Name the project a hook's directory belongs to, among those the caller can see (HK-1.2).

    Query params: ``name`` (the directory's name, or the project the stand names) and ``remote``
    (the digest of the checkout's ``origin``; empty for none). Answer (JSON): ``project_id``,
    ``repository`` (the prefix the hook puts before its paths, "" for none) and ``matched_by``;
    When no visible project matches, 404 with ``code: no_visible_project_match``.
    The rules: `mcp_server.hook_delivery.project_lookup`.
    """
    from mcp_server.hook_delivery.route import answer_project_lookup  # noqa: PLC0415

    return await answer_project_lookup(request)


@mcp.custom_route("/config", methods=["GET"])
async def mcp_config(request: Request) -> JSONResponse:
    """Return the tool view a NEW session gets, and the live sessions that chose another.

    Modes belong to sessions (ADR-192), so there is no server-wide mode to report: the top-level
    fields describe the default view, and ``sessions_with_own_view`` lists every open connection
    that switched, by a session label MCP Live can find — never by user or company, because this
    route is not tenant-scoped.
    """
    from mcp_server.mode_manager import get_mode_manager  # noqa: PLC0415

    registered = sorted(mcp.registered_tool_names())
    manager = get_mode_manager()
    if manager is None:
        return JSONResponse({
            "profile": ACTIVE_PROFILE,
            "context": "standalone",
            "modes_scope": "session",
            "active_tools": registered,
            "total_registered": len(registered),
            "active_tool_count": len(registered),
            "sessions_with_own_view": [],
        })
    return JSONResponse(manager.config_snapshot(registered))


def _bootstrap_project_scope() -> None:
    """Scope each call's resolved project and announce a derived one (`mcp_server.project_scope`).

    Runs after ``_bootstrap_telemetry()`` so the telemetry event is built INSIDE the scope and can
    stamp the project, and before ``_init_mode_manager()`` so the ModeManager snapshots the wrapped
    fns.
    """
    try:
        from mcp_server.project_scope import wrap_all_tools_with_project_scope

        wrapped = wrap_all_tools_with_project_scope(mcp)
        logger.info("project scope wrapped %d tools", wrapped)
    except Exception:
        logger.warning("project scope wrap failed — derived projects go unannounced", exc_info=True)


def _bootstrap_enforcement() -> None:
    """Wrap every tool with the permission-error mapper (ADR-041 phase 7.1).

    Runs after ``_bootstrap_telemetry()`` so the enforcement wrapper is the
    outermost layer (it rewrites gateway 403/404 raised through the telemetry
    wrapper) and before ``_init_mode_manager()`` so the ModeManager snapshots the
    enforcement-wrapped fns. The gateway remains the enforcement source of truth;
    this only makes denials legible to the agent.
    """
    try:
        from mcp_server.enforcement import wrap_all_tools_with_enforcement

        wrap_all_tools_with_enforcement(mcp)
    except Exception:
        logger.warning("enforcement wrap failed", exc_info=True)


def _bootstrap_strict_arguments() -> None:
    """Make an unknown argument NAME a refusal rather than a silent drop (AF-373).

    Runs LAST, after every other bootstrap, and ordering against them is irrelevant by
    construction: the wrappers replace ``Tool.fn`` and never touch ``fn_metadata``, which
    is what this tightens. Running last means the sweep covers whatever the earlier phases
    left registered, and the seal it installs on ``add_tool`` covers ``switch_mode``, which
    ``_init_mode_manager`` imports after the telemetry wrap.

    Fail-open, like its neighbours: a server that cannot tighten its schemas is worse than
    one that starts permissive, and the failure is logged rather than swallowed.
    """
    try:
        from mcp_server.strict_arguments import forbid_unknown_arguments

        forbid_unknown_arguments(mcp)
    except Exception:
        logger.warning("strict-argument bootstrap failed", exc_info=True)


def _bootstrap_tool_contract() -> None:
    """Publish every tool's parameter documentation in its schema, where the client delivers it.

    Claude Code cuts a tool description at 2048 characters and delivers the input schema whole,
    while the docstrings keep their `Args:` block at the end — so on a long docstring the part cut
    off was the parameter documentation (``mcp_server.tool_contract``).

    Runs LAST, after ``_bootstrap_strict_arguments``: that pass regenerates each tool's schema
    from its argument model and would drop the documentation. The order is pinned by
    ``test_every_tool_contract_reaches_the_client.py``. Fail-open, like its neighbours: a server
    that cannot publish the documentation still serves, and the failure is logged.
    """
    try:
        from mcp_server.tool_contract import publish_tool_contracts

        publish_tool_contracts(mcp)
    except Exception:
        logger.warning("tool-contract bootstrap failed — parameter docs stay in descriptions", exc_info=True)


def _bootstrap_tracing() -> None:
    """Install this process's tracer provider, so the spans the MCP SDK opens have somewhere to go.

    The SDK opens a span for every MCP request by itself; ``mcp_server.tracing`` says what that
    covers and what it does not. Until a provider is installed those spans are no-ops.

    Fail-open, like its neighbours: a server that cannot trace must still serve, and the
    failure is logged rather than swallowed.
    """
    try:
        from ai_council_shared.telemetry import setup_tracing

        from mcp_server.tracing import McpServerSettings

        setup_tracing(McpServerSettings())
    except Exception:
        logger.warning("tracing bootstrap failed — MCP requests run untraced", exc_info=True)


def main() -> None:
    """Start the MCP server with streamable HTTP transport."""
    logging.basicConfig(level=logging.INFO)
    logger.info("Starting AI Council MCP server (streamable-http)")
    _bootstrap_telemetry()
    _bootstrap_project_scope()
    _bootstrap_enforcement()
    _bootstrap_tracing()
    _init_mode_manager()
    _bootstrap_strict_arguments()
    _bootstrap_tool_contract()
    mcp.run(transport="streamable-http", **http_run_options())


if __name__ == "__main__":
    main()
