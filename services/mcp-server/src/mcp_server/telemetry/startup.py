"""Telemetry subsystem lifecycle for mcp-server.

Wires together the dispatcher, session detector, context provider, and
fingerprint registry into a single :class:`TelemetryRuntime` that
``mcp_server.server`` can start and stop.

Configuration is read from environment variables **once** at startup:

- ``AI_COUNCIL_TELEMETRY_ENABLED`` — default ``"true"``. Any of ``"false"``,
  ``"0"``, ``"no"`` (case-insensitive) disables telemetry entirely (no
  dispatcher task, enqueue becomes a no-op, but metrics + tool registry
  remain available so the PII gate test still runs).
- ``AI_COUNCIL_TELEMETRY_ADDRESS`` — default ``"telemetry-service:50058"``.
- ``AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S`` — default ``1800``: a telemetry session ends after
  this much silence, and a later call opens ``<id>-resumed-N``. ``0`` is allowed.
- ``AI_COUNCIL_MCP_SESSION_SCAN_INTERVAL_S`` — default ``60``: how often idle sessions are
  looked for. Must be positive — zero would turn the scanner into a busy loop.

  Both exist so an e2e leg can make the rename happen in seconds on a live stack; the defaults
  are the constants they replace, so an install that sets nothing behaves exactly as before.

User identity is NOT resolved here. It is resolved per request from the
forwarded caller credential via the gateway ``/auth/whoami`` (see
``TelemetryContextProvider.resolve_identity_cached``) — the MCP server holds no
token of its own.

Lifecycle decision: FastMCP's ``run(transport="streamable-http")`` owns
the event loop and does not expose a lifespan hook in the current pinned
version (``mcp>=1.26``). We therefore take a **lazy-start** approach — the
dispatcher's background task is started on first use inside the middleware
(via :func:`ensure_started`). Shutdown is best-effort: registered as an
``atexit`` handler, which schedules a final drain on the running loop.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from ai_council_shared.grpc_client import close_channel_safely

from mcp_server.telemetry.context import TelemetryContextProvider
from mcp_server.telemetry.dispatcher import TelemetryDispatcher
from mcp_server.telemetry.fingerprints import REGISTRY
from mcp_server.telemetry.session import SessionBoundaryDetector

if TYPE_CHECKING:
    from ai_council_shared.telemetry.mcp_middleware import ToolRegistry
    from grpclib.client import Channel


logger = logging.getLogger(__name__)


_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


_DEFAULT_SESSION_IDLE_TIMEOUT_S = 30 * 60.0
_DEFAULT_SESSION_SCAN_INTERVAL_S = 60.0


def _parse_seconds(name: str, default: float, *, allow_zero: bool) -> float:
    """A duration in seconds from the environment, or ``default`` when it is not one.

    A value that cannot be a duration is logged and ignored rather than failing startup:
    these knobs tune telemetry, and a typo in one must not take the tools down with it.
    """
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number of seconds; using %s", name, raw, default)
        return default
    if value < 0 or (value == 0 and not allow_zero):
        logger.warning("%s=%r is out of range; using %s", name, raw, default)
        return default
    return value


def _session_detector() -> SessionBoundaryDetector:
    """The detector, with its timing read from the environment (see the module docstring)."""
    return SessionBoundaryDetector(
        None,
        heartbeat_timeout=timedelta(seconds=_parse_seconds(
            "AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S", _DEFAULT_SESSION_IDLE_TIMEOUT_S,
            allow_zero=True,
        )),
        scan_interval_seconds=_parse_seconds(
            "AI_COUNCIL_MCP_SESSION_SCAN_INTERVAL_S", _DEFAULT_SESSION_SCAN_INTERVAL_S,
            allow_zero=False,
        ),
    )


def _parse_bool(value: str | None, *, default: bool) -> bool:
    if value is None:
        return default
    v = value.strip().lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    return default


@dataclass
class TelemetryRuntime:
    dispatcher: TelemetryDispatcher
    session_detector: SessionBoundaryDetector
    context_provider: TelemetryContextProvider
    tool_registry: ToolRegistry
    enabled: bool
    channels: list[Channel] = field(default_factory=list)  # type: ignore[type-arg]
    _stubs_created: bool = field(default=False, repr=False)


_runtime: TelemetryRuntime | None = None
_ensure_started_lock: asyncio.Lock | None = None


def _get_ensure_started_lock() -> asyncio.Lock:
    """Lazy-init a lock bound to the current event loop."""
    global _ensure_started_lock  # noqa: PLW0603
    if _ensure_started_lock is None:
        _ensure_started_lock = asyncio.Lock()
    return _ensure_started_lock


def get_runtime() -> TelemetryRuntime | None:
    return _runtime


def get_dispatcher() -> TelemetryDispatcher | None:
    return _runtime.dispatcher if _runtime is not None else None


def get_context_provider() -> TelemetryContextProvider | None:
    return _runtime.context_provider if _runtime is not None else None


def get_tool_registry() -> ToolRegistry:
    return REGISTRY if _runtime is None else _runtime.tool_registry


def build_runtime() -> TelemetryRuntime:
    """Instantiate a ``TelemetryRuntime`` without starting background tasks.

    Gracefully handles missing/unreachable telemetry + state services: if
    channels cannot be created the runtime is still returned, with ``None``
    stubs so ``dispatcher`` and ``session_detector`` run in fire-and-drop
    mode. Background tasks are **not** started here so callers are free to
    use a different event loop than the one that owns the runtime.
    """
    global _runtime  # noqa: PLW0603

    enabled = _parse_bool(os.getenv("AI_COUNCIL_TELEMETRY_ENABLED"), default=True)
    telemetry_address = os.getenv(
        "AI_COUNCIL_TELEMETRY_ADDRESS", "telemetry-service:50058",
    )

    channels: list[Channel] = []  # type: ignore[type-arg]

    mcp_profile = os.getenv("AI_COUNCIL_MCP_TOOL_PROFILE", "dev").strip() or "dev"

    if not enabled:
        logger.info("telemetry disabled via AI_COUNCIL_TELEMETRY_ENABLED=false")
        runtime = TelemetryRuntime(
            dispatcher=TelemetryDispatcher(None, enabled=False),
            session_detector=_session_detector(),
            context_provider=TelemetryContextProvider(user_id=None, mcp_profile=mcp_profile),
            tool_registry=REGISTRY,
            enabled=False,
            channels=channels,
        )
        _runtime = runtime
        return runtime

    # Do NOT create gRPC channels here — grpclib.Channel binds to the
    # running event loop at construction time.  build_runtime() runs before
    # FastMCP's loop exists, so channels created here would be attached to
    # a different (or no) loop.  Instead we store the addresses and create
    # the channels lazily in ensure_started(), which runs inside FastMCP's
    # event loop on first tool invocation.
    runtime = TelemetryRuntime(
        dispatcher=TelemetryDispatcher(None, enabled=True),
        session_detector=_session_detector(),
        context_provider=TelemetryContextProvider(user_id=None, mcp_profile=mcp_profile),
        tool_registry=REGISTRY,
        enabled=True,
        channels=channels,
    )
    runtime._telemetry_address = telemetry_address  # type: ignore[attr-defined]
    _runtime = runtime
    return runtime


async def startup() -> TelemetryRuntime:
    """Async variant: build the runtime and resolve user_id eagerly.

    Used by the integration test and by any embedder running on a single
    pre-existing event loop.  Creates gRPC channels immediately (safe
    because the caller is already inside the target event loop).
    """
    runtime = build_runtime()
    if runtime.enabled:
        # Create the telemetry stub now — we are already inside the target loop.
        telemetry_address = getattr(runtime, "_telemetry_address", "")
        telemetry_stub = None
        try:
            from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
                TelemetryServiceStub,
            )
            from ai_council_shared.grpc_client import create_stub  # noqa: PLC0415

            if telemetry_address:
                telemetry_stub, tch = create_stub(TelemetryServiceStub, telemetry_address)
                runtime.channels.append(tch)
        except Exception:
            logger.warning(
                "failed to create telemetry stub in startup()",
                exc_info=True,
            )
        runtime.dispatcher._stub = telemetry_stub
        runtime.session_detector._stub = telemetry_stub
        runtime._stubs_created = True
        # User identity is resolved per-request from the forwarded bearer (see
        # TelemetryContextProvider.resolve_identity_cached) — nothing at startup.
        await runtime.dispatcher.start()
        await runtime.session_detector.start()
    return runtime


async def ensure_started() -> None:
    """Idempotently start background tasks for the current event loop.

    Called lazily on first tool invocation (from the middleware) so the
    dispatcher + session detector end up bound to FastMCP's loop.

    gRPC channels are created here (not in ``build_runtime()``) because
    ``grpclib.Channel`` binds to the running ``asyncio`` event loop at
    construction time.  ``build_runtime()`` runs before FastMCP owns the
    loop, so channels created there would be attached to a different loop
    and every RPC would fail with *"Future attached to a different loop"*.

    Uses an ``asyncio.Lock`` to prevent concurrent first-callers from
    double-creating channels.
    """
    runtime = _runtime
    if runtime is None or not runtime.enabled:
        return
    async with _get_ensure_started_lock():
        # Create the telemetry gRPC stub exactly once, inside FastMCP's loop.
        if not runtime._stubs_created:
            telemetry_address = getattr(runtime, "_telemetry_address", "")
            telemetry_stub = None
            try:
                from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
                    TelemetryServiceStub,
                )
                from ai_council_shared.grpc_client import create_stub  # noqa: PLC0415

                if telemetry_address:
                    telemetry_stub, tch = create_stub(TelemetryServiceStub, telemetry_address)
                    runtime.channels.append(tch)
            except Exception:
                logger.warning(
                    "failed to create telemetry stub — running with partially-disabled telemetry",
                    exc_info=True,
                )
            runtime.dispatcher._stub = telemetry_stub
            runtime.session_detector._stub = telemetry_stub
            runtime._stubs_created = True
        # User identity is resolved per-request from the forwarded bearer
        # (TelemetryContextProvider.resolve_identity_cached); no startup resolve.
        await runtime.dispatcher.start()
        await runtime.session_detector.start()


async def shutdown() -> None:
    """Stop dispatcher + session detector and close gRPC channels."""
    global _runtime  # noqa: PLW0603
    runtime = _runtime
    if runtime is None:
        return
    try:
        await runtime.session_detector.stop()
    except Exception:
        logger.warning("session_detector.stop failed", exc_info=True)
    try:
        await runtime.dispatcher.stop()
    except Exception:
        logger.warning("dispatcher.stop failed", exc_info=True)
    for channel in runtime.channels:
        await close_channel_safely(channel)
    _runtime = None


__all__ = [
    "TelemetryRuntime",
    "build_runtime",
    "ensure_started",
    "get_context_provider",
    "get_dispatcher",
    "get_runtime",
    "get_tool_registry",
    "shutdown",
    "startup",
]
