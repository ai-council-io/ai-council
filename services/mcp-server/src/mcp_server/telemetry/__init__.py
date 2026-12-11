"""mcp-server telemetry subsystem.

Public entry points used by ``mcp_server.server`` to wire the middleware:

- :func:`startup` — resolve user_id via state-service, start dispatcher +
  session detector background tasks, populate the tool registry.
- :func:`shutdown` — cleanly stop background tasks and flush buffered events.
- :func:`get_dispatcher`, :func:`get_context_provider`, :func:`get_tool_registry`
  — module singletons used by :mod:`mcp_server.telemetry.wrap`.

See ``knowledge/note/7bae757dc99a4e1a9748667fbc531235`` §0.C for the full specification.
"""
from __future__ import annotations

from mcp_server.telemetry.context import TelemetryContextProvider
from mcp_server.telemetry.dispatcher import TelemetryDispatcher
from mcp_server.telemetry.fingerprints import REGISTRY, build_registry
from mcp_server.telemetry.session import SessionBoundaryDetector, SessionState
from mcp_server.telemetry.startup import (
    TelemetryRuntime,
    build_runtime,
    ensure_started,
    get_context_provider,
    get_dispatcher,
    get_runtime,
    get_tool_registry,
    shutdown,
    startup,
)

__all__ = [
    "REGISTRY",
    "SessionBoundaryDetector",
    "SessionState",
    "TelemetryContextProvider",
    "TelemetryDispatcher",
    "TelemetryRuntime",
    "build_registry",
    "build_runtime",
    "ensure_started",
    "get_context_provider",
    "get_dispatcher",
    "get_runtime",
    "get_tool_registry",
    "shutdown",
    "startup",
]
