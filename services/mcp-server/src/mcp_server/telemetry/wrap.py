"""Wire telemetry middleware into MCPServer-registered tools.

MCPServer stores registered tools in ``mcp._tool_manager._tools`` — a
``dict[str, Tool]`` where each ``Tool`` holds a ``fn`` attribute pointing
at the async callable. At startup, once all tool modules have been
imported, :func:`wrap_all_tools` replaces ``tool.fn`` with an instrumented
version built via :func:`ai_council_shared.telemetry.mcp_middleware.instrument_tool`.

The tool's pydantic-generated ``fn_metadata`` is derived once at registration
time from the original callable and is cached on the ``Tool``. MCPServer
validates arguments against that cached schema (``fn_metadata.validate_arguments``)
and then invokes ``tool.fn`` with the **validated kwargs** (``fn_metadata.call_fn``),
so our wrapper can accept ``**kwargs`` without altering the advertised schema.

We chose this wrap-at-startup approach over per-callsite decorators to keep
the 27 existing tool files completely untouched (``zero-code-change``
constraint from roadmap 0.C).
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from ai_council_shared.mcp_config import SESSION_SOURCE_HEADER
from ai_council_shared.telemetry.mcp_middleware import TelemetryContext, instrument_tool

from mcp_server.incoming import incoming_request
from mcp_server.project_scope import resolved_project
from mcp_server.telemetry.context import caller_marks

_AsyncToolFn = Callable[..., Awaitable[Any]]

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

    from mcp_server.telemetry.context import TelemetryContextProvider
    from mcp_server.telemetry.dispatcher import TelemetryDispatcher
    from mcp_server.telemetry.session import SessionBoundaryDetector


logger = logging.getLogger(__name__)

# Per-request override for the effective session_id. When the session
# boundary detector remaps a session_id (e.g. ``foo`` →
# ``foo-resumed-3`` after the original session was timed out and
# resumed), we set this contextvar so the per-tool-call telemetry
# event published downstream uses the same id that was emitted to
# ``agent_session``. Without this, ``agent_session.session_id`` and
# ``mcp_tool_call.session_id`` diverge and the live dashboard cannot
# join the two tables.
#
# TELEMETRY ONLY. The renamed id names a telemetry row and nothing else — no hook
# reports a branch under it. Tools once read it to ask the gateway which branch the
# caller's tree is on, and after every pause of half an hour the question was asked
# about a session that did not exist (production 2026-09-17: 18 of 32 such calls
# refused a knowledge write). Everything outside this package reads the caller from
# the request, `mcp_server.caller`; the AST gate in
# tests/unit/test_mcp_server/test_the_caller_is_read_from_its_own_headers.py keeps it so.
_SESSION_OVERRIDE: ContextVar[str | None] = ContextVar(
    "ai_council_session_override", default=None,
)

# Per-request caller identity, resolved once per tool call from the forwarded
# ``Authorization`` header (gateway ``/auth/whoami``) by
# :func:`_with_request_identity` and read by the synchronous context provider —
# which is invoked several times per call and cannot ``await``. Stashing the
# resolved ``(user_id, user_name, company_id)`` here lets every event (and the
# synthetic session-boundary event) carry the real caller.
_IDENTITY_OVERRIDE: ContextVar[tuple[str | None, str | None, str | None] | None] = ContextVar(
    "ai_council_identity_override", default=None,
)


def _make_context_provider(
    provider: TelemetryContextProvider,
) -> Callable[[], TelemetryContext]:
    """Build a context_provider callable that reads the current MCP request.

    On each tool invocation ``mcp_server.incoming.incoming_request()`` returns
    the Starlette ``Request``, which is passed to
    ``provider.extract_session_id()`` so the ``mcp-session-id`` header (sent by
    every streamable-http client) is used as the session ID instead of falling
    back to the anonymous per-process hash.

    It used to read ``mcp.server.lowlevel.server.request_ctx`` directly. mcp 2.x
    removed that ContextVar, so the request now arrives through
    ``RequestCaptureMiddleware`` — an SDK ``ServerMiddleware`` the server
    installs — into a ContextVar this project owns. If that middleware is ever
    dropped from ``MCPServer(...)``, session ids silently degrade to the
    per-process hash rather than failing, so keep the two together.

    If :data:`_SESSION_OVERRIDE` is set for the current asyncio task
    (typically by :func:`_with_session_hook` after the boundary
    detector remapped the id), that value wins over the header — both
    boundary RPCs and per-call events then share the same effective
    session_id.
    """
    def _provide() -> TelemetryContext:
        request = incoming_request()
        session_id = provider.extract_session_id(request)
        override = _SESSION_OVERRIDE.get()
        if override:
            session_id = override
        identity = _IDENTITY_OVERRIDE.get()
        # The project this call resolved, named or derived — read when the event is built, which
        # is after the tool ran and inside `with_project_scope`, so the answer is on hand.
        scope = resolved_project()
        session_source, run_kind = caller_marks(request)
        return provider.get_context(
            session_id=session_id, identity=identity,
            project_id=scope.project_id if scope is not None else "",
            session_source=session_source, run_kind=run_kind,
        )

    return _provide


def wrap_all_tools(
    mcp_instance: MCPServer,
    *,
    context_provider: TelemetryContextProvider,
    dispatcher: TelemetryDispatcher,
    session_detector: SessionBoundaryDetector | None = None,
) -> int:
    """Replace every registered tool's ``fn`` with an instrumented wrapper.

    Returns the number of tools wrapped. Unregistered tools (no matching
    fingerprint extractor) are logged at WARNING and skipped — failing loudly
    is the job of the PII gate unit test, not the runtime.
    """
    from mcp_server.telemetry.fingerprints import (  # noqa: PLC0415
        REGISTRY,
        result_extractor_for,
    )

    tool_manager = mcp_instance._tool_manager  # noqa: SLF001
    tools = tool_manager._tools  # noqa: SLF001

    context_fn = _make_context_provider(context_provider)

    wrapped = 0
    for name, tool in tools.items():
        try:
            extractor = REGISTRY.get(name)
        except KeyError:
            logger.warning(
                "no fingerprint extractor for tool '%s' — skipping instrumentation",
                name,
            )
            continue
        original_fn = tool.fn  # type: ignore[attr-defined]

        instrumented = instrument_tool(
            name,
            original_fn,
            extractor=extractor,
            context_provider=context_fn,
            dispatcher=dispatcher,
            # None for tools that have no result extractor yet: coverage grows one
            # tool at a time and absence must stay ordinary (AM-2.1.a).
            result_extractor=result_extractor_for(name),
        )
        # Optionally route events through session detector for START/END.
        if session_detector is not None:
            instrumented = _with_session_hook(instrumented, dispatcher, session_detector, context_fn)
        instrumented = _with_request_identity(instrumented, context_provider)
        instrumented = _with_lazy_start(instrumented)
        instrumented = _with_attribution_notice(instrumented, context_fn)

        tool.fn = instrumented  # type: ignore[attr-defined]
        wrapped += 1
    logger.info("telemetry middleware wrapped %d / %d tools", wrapped, len(tools))
    return wrapped


def _with_session_hook(
    instrumented_fn: _AsyncToolFn,
    dispatcher: TelemetryDispatcher,  # noqa: ARG001
    session_detector: SessionBoundaryDetector,
    context_fn: Callable[[], TelemetryContext],
) -> _AsyncToolFn:
    """Wrap an already-instrumented fn to drive session boundary detection.

    Before the tool is invoked, we build a minimal ``McpToolCallEvent`` that
    carries the resolved ``session_id`` / ``user_id`` / client info from the
    ``context_fn`` (which reads the MCP request ContextVar) and feed it to
    the session detector. The detector emits ``RecordSessionBoundary(kind=START)``
    on first sight of a session_id and updates ``last_activity_at`` on later
    calls. Boundary RPCs are low-volume and do not participate in the
    dispatcher's batch pipeline.
    """

    async def outer(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        token = None
        try:
            from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
                McpToolCallEvent,
            )

            ctx = context_fn()
            synthetic = McpToolCallEvent(
                session_id=ctx.session_id,
                user_id=ctx.user_id or "",
                company_id=ctx.company_id or "",
                client_name=ctx.client_name,
                client_version=ctx.client_version,
                tool_name="__boundary__",
            )
            effective_id = await session_detector.handle_event(
                synthetic, user_name=ctx.user_name,
            )
            # If the detector remapped the id (resume case), make sure
            # the per-call event downstream sees the same id we just
            # used for the boundary RPC. Without this the two telemetry
            # tables diverge and the live dashboard joins to nothing.
            if effective_id and effective_id != ctx.session_id:
                token = _SESSION_OVERRIDE.set(effective_id)
        except Exception:
            logger.debug("session detector hook failed", exc_info=True)
        try:
            return await instrumented_fn(**kwargs)
        finally:
            if token is not None:
                _SESSION_OVERRIDE.reset(token)

    return outer


def _with_request_identity(
    instrumented_fn: _AsyncToolFn,
    provider: TelemetryContextProvider,
) -> _AsyncToolFn:
    """Resolve the caller's identity once per call and stash it for the provider.

    Asks the gateway ``/auth/whoami`` with the forwarded bearer (cached), then
    puts ``(user_id, user_name, company_id)`` in :data:`_IDENTITY_OVERRIDE` so
    the synchronous ``context_fn`` — invoked several times per call by the
    middleware and the session hook — stamps every event with the real caller.
    Resolution failures degrade to anonymous and never break the tool call.

    Wrapped INSIDE ``_with_lazy_start`` and OUTSIDE ``_with_session_hook`` so the
    override is set before the synthetic boundary event is built.
    """

    async def outer(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        token = None
        try:
            identity = await provider.resolve_identity_cached()
            token = _IDENTITY_OVERRIDE.set(identity)
        except Exception:
            logger.debug("request identity resolution failed", exc_info=True)
        try:
            return await instrumented_fn(**kwargs)
        finally:
            if token is not None:
                _IDENTITY_OVERRIDE.reset(token)

    return outer


def _with_lazy_start(instrumented_fn: _AsyncToolFn) -> _AsyncToolFn:
    """Ensure the telemetry runtime's background tasks are running.

    MCPServer owns its own event loop; we cannot start asyncio tasks until
    we're inside a request handler. This wrapper calls
    :func:`mcp_server.telemetry.startup.ensure_started` once per invocation
    (idempotent) so the dispatcher's background task is bound to the loop
    that actually services tool calls.
    """
    async def outer(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        try:
            from mcp_server.telemetry.startup import ensure_started  # noqa: PLC0415

            await ensure_started()
        except Exception:
            logger.debug("ensure_started failed", exc_info=True)
        return await instrumented_fn(**kwargs)

    return outer


# ---------------------------------------------------------------------------
# Telling the agent its own calls are not being counted (AF-347)
# ---------------------------------------------------------------------------

#: Header the session bridge stamps on every request to say where the id came from —
#: ``hook``/``hook-unverified`` (the live marker) or ``none`` (a bridge is running and could
#: not name the session). Absent entirely means there is no bridge: the client talks to us
#: directly over HTTP and cannot name itself at all. Those are different defects with
#: different fixes, and the notice below must not offer one of them to the other.
#:
#: Imported rather than spelled out again. The bridge ships to machines with no repository
#: and therefore has to carry a literal; this is the side that CAN import, and
#: tests/unit/test_hooks/test_mcp_bridge.py holds the two spellings together.
_SESSION_SOURCE_HEADER = SESSION_SOURCE_HEADER

#: Deliberately short, because it is delivered on EVERY unattributed call. It has to be
#: self-sufficient: an agent may never see any other copy of it.
#:
#: The instruction it used to carry — "tell the user to set `X-AI-Council-Session-ID` on
#: whatever spawns the client" — was impossible, and it went out on every answer for weeks.
#: Header templates in an MCP registration are resolved BEFORE the client mints its session
#: id, so for an interactive client the value is empty and no template can change that
#: (measured 2026-09-08 against a recording server; a static header sent beside it arrived
#: intact). Agents read the advice, carried it to their users as an open work item, and it
#: could never be done. A standing instruction that arrives automatically and always says
#: the same thing is not an observation — the fix is that this one now varies with what the
#: request actually shows.
_NOTICE_NO_BRIDGE = (
    "\n\n<unattributed_client>Recorded UNATTRIBUTED (AF-347): this MCP client sends no "
    "session id, so nothing downstream can tell its calls from any other unnamed client's. "
    "A knowledge write still lands: since 2026-08-26 the branch is measured from the working "
    "tree and cannot be stated, and with no session it is answered by the PROJECT rather than "
    "by your own tree — the same answer while the project has one tree. This is NOT a header "
    "anyone can set by hand — an interactive client has no session id to expand at "
    "registration time. The fix is to re-run install-hooks.sh, which registers a local stdio "
    "bridge that carries the id, and then START A NEW SESSION: a running client keeps the "
    "registration it started with, so nothing you do inside this one will change it."
    "</unattributed_client>"
)

#: The bridge is there and could not name the session — so the marker its SessionStart hook
#: writes is missing, which is what to say instead of sending the reader to install a bridge
#: they already have.
_NOTICE_NO_MARKER = (
    "\n\n<unattributed_client>Recorded UNATTRIBUTED (AF-347): the ai-council session bridge "
    "is running, but no SessionStart marker exists for this client, so it cannot say which "
    "session is calling. That marker is written by the hook `council-hooks session-marker` — re-run "
    "install-hooks.sh so the SessionStart hooks are registered as well. The marker appears at "
    "the next SessionStart (a /clear, a resume, or a new session), not mid-turn."
    "</unattributed_client>"
)


def _attribution_notice() -> str:
    """Pick the notice the request's own evidence supports."""
    try:
        from mcp_server.incoming import incoming_request  # noqa: PLC0415

        request = incoming_request()
        if request is not None and (request.headers.get(_SESSION_SOURCE_HEADER) or "").strip():
            return _NOTICE_NO_MARKER
    except Exception:
        logger.debug("could not read the session-source header", exc_info=True)
    return _NOTICE_NO_BRIDGE


def _with_attribution_notice(
    instrumented_fn: _AsyncToolFn,
    context_fn: Callable[[], TelemetryContext],
) -> _AsyncToolFn:
    """Say, in the tool result, that this client's calls are not being counted.

    **Why the tool result and not a hook.** Every other channel that reaches an agent —
    the Stop checkpoint, the rulebook delivery, the context hook — is driven by the
    harness, which knows the session id and therefore cannot observe the defect: from the
    hook's side everything looks named. The MCP request is the ONE place where the
    client's own (missing) identity is visible, and the tool result is the only thing the
    client reads back from it. Measured 2026-08-26: 1975 of 4228 calls over three days
    were unattributed, including every interactive call one session made, while its hooks
    reported that session's id correctly on every turn.

    **Why it cannot false-positive.** An unattributed call IS the evidence; nothing is
    inferred and no correlation is attempted. That is why this sits here rather than in a
    hook, which would have to guess from "no rows for my session id yet" — true of every
    session at its start.

    **Why there is no rate limit, though the first version had one.** Unattributed clients
    are indistinguishable from one another — that is the defect itself — so any limit has
    to be keyed on the PROCESS, and a process-wide marker suppresses OTHER sessions. The
    first version stated that limitation inside the notice, which is exactly backwards:
    only the session that RECEIVED the notice could read the caveat, while the suppressed
    one got silence and no way to tell it from "attribution is fine". Silence is the
    misreading this whole item exists to prevent, so the mechanism producing it was
    removed rather than documented. The notice is short enough to repeat. Found by a peer
    review, not by the author.

    Placed OUTSIDE ``instrument_tool`` on purpose, so the notice's characters are not
    counted into the call's own ``result_fingerprint`` — a measurement of the answer must
    not include a message about the measurement.
    """

    async def outer(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        unattributed = False
        try:
            unattributed = not context_fn().session_id
        except Exception:
            logger.debug("attribution check failed", exc_info=True)

        result = await instrumented_fn(**kwargs)

        if not unattributed or not isinstance(result, str):
            return result
        # Three tools render strict JSON (mcp_server.tools.analysis) and a caller may parse
        # it. Appending prose there turns a working answer into a parse error, which is a
        # worse outcome than an unread notice.
        if result.lstrip().startswith(("{", "[")):
            return result
        return result + _attribution_notice()

    return outer


def wrap_single_tool(
    mcp_instance: MCPServer,
    tool_name: str,
    *,
    context_provider: TelemetryContextProvider,
    dispatcher: TelemetryDispatcher,
    session_detector: SessionBoundaryDetector | None = None,
) -> bool:
    """Wrap a single tool with telemetry middleware.

    Use this to instrument a tool that was registered after the initial
    ``wrap_all_tools()`` call (e.g. ``switch_mode``). Returns ``True`` if
    the tool was successfully wrapped, ``False`` if it was skipped.
    """
    from mcp_server.telemetry.fingerprints import REGISTRY  # noqa: PLC0415

    tool_manager = mcp_instance._tool_manager  # noqa: SLF001
    tool = tool_manager._tools.get(tool_name)  # noqa: SLF001
    if tool is None:
        logger.warning("wrap_single_tool: tool '%s' not found in ToolManager", tool_name)
        return False

    try:
        extractor = REGISTRY.get(tool_name)
    except KeyError:
        logger.warning("no fingerprint extractor for tool '%s' — skipping", tool_name)
        return False

    context_fn = _make_context_provider(context_provider)

    original_fn = tool.fn  # type: ignore[attr-defined]
    instrumented = instrument_tool(
        tool_name,
        original_fn,
        extractor=extractor,
        context_provider=context_fn,
        dispatcher=dispatcher,
    )
    if session_detector is not None:
        instrumented = _with_session_hook(instrumented, dispatcher, session_detector, context_fn)
    instrumented = _with_request_identity(instrumented, context_provider)
    instrumented = _with_lazy_start(instrumented)
    instrumented = _with_attribution_notice(instrumented, context_fn)

    tool.fn = instrumented  # type: ignore[attr-defined]
    logger.info("telemetry middleware wrapped tool '%s'", tool_name)
    return True


__all__ = ["_make_context_provider", "wrap_all_tools", "wrap_single_tool"]
