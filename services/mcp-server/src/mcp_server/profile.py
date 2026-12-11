"""MCP tool profile loader — applies tool filtering at startup.

Reads ``AI_COUNCIL_MCP_TOOL_PROFILE`` environment variable (default: ``"dev"``),
loads the marker registry — the shared YAML and the build extension's own tools
(``mcp_server.extension.marker_registry``) — and removes tools excluded by the
active profile from the MCPServer ToolManager.

Must be called **after** all tool modules are imported and **before**
``_bootstrap_telemetry()`` so that ``wrap_all_tools()`` only instruments
the tools that survived filtering.
"""
from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from ai_council_shared.telemetry.mcp_middleware import MCP_PROFILE_ACTIVE

from mcp_server.extension import marker_registry

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

_ENV_VAR = "AI_COUNCIL_MCP_TOOL_PROFILE"
_DEFAULT_PROFILE = "dev"


def get_active_profile() -> str:
    """Read the active profile from environment, defaulting to 'dev'."""
    raw = os.getenv(_ENV_VAR, _DEFAULT_PROFILE)
    return raw.strip() if raw else _DEFAULT_PROFILE


def apply_profile(
    mcp_instance: MCPServer,
    profile_name: str,
) -> tuple[set[str], set[str]]:
    """Filter tools based on the active profile.

    Parameters
    ----------
    mcp_instance:
        The MCPServer instance with all tools already registered.
    profile_name:
        The profile to apply (e.g. ``"dev"``, ``"minimal"``).

    Returns
    -------
    tuple[set[str], set[str]]
        ``(kept, removed)`` — sets of tool names.
    """
    registry = marker_registry()
    allowed = registry.resolve_tools_for_profile(profile_name)

    tool_manager = mcp_instance._tool_manager  # noqa: SLF001
    registered = set(tool_manager._tools.keys())  # noqa: SLF001

    # Tools in YAML and not in allowed set → remove
    # Tools NOT in YAML at all → keep (conservative: don't remove unknown tools)
    to_remove: set[str] = set()
    for name in registered:
        if name in registry.tool_markers and name not in allowed:
            to_remove.add(name)

    for name in to_remove:
        tool_manager.remove_tool(name)

    kept = registered - to_remove
    logger.info(
        "profile=%s: kept %d tools, removed %d (%s)",
        profile_name,
        len(kept),
        len(to_remove),
        ", ".join(sorted(to_remove)) if to_remove else "none",
    )

    # Set Prometheus gauge
    MCP_PROFILE_ACTIVE.labels(profile=profile_name).set(1)

    _seal_against_late_registration(tool_manager, registry, allowed, profile_name)

    return kept, to_remove


def _seal_against_late_registration(
    tool_manager: object,
    registry: object,
    allowed: set[str],
    profile_name: str,
) -> None:
    """Make the profile a property of the SERVER, not of import order.

    Everything above is a one-shot sweep over what happened to be registered at the moment
    ``server.py`` reached this line. Registration itself is an import side effect — every tool
    module decorates with ``@mcp.tool()`` at module scope — so a tool module imported LATER
    lands in the registry with nobody left to filter it, silently and permanently.

    That is not a hypothetical import order. ``server.py`` imports ``switch_mode`` after this
    point on purpose (it has to be wrapped for telemetry on its own), several tool modules are
    behind feature flags, and any code that reaches for one function out of a tools module
    re-runs its decorators for the whole file. Measured 2026-08-25:
    importing one function out of ``mcp_server.tools.reflection`` put the module's
    HookDelivered checkpoints back into a ``dev`` server that had just excluded them.

    So the filter is installed rather than run: a name the profile excludes cannot be
    registered afterwards, whoever imports what and in whichever order. Register-then-remove
    keeps FastMCP's own validation and return value intact.

    Runtime modes never write the registry at all (ADR-192): a session's view is computed
    against what this seal leaves registered, so every view is bounded by the profile by
    construction.
    """
    original = getattr(tool_manager, "add_tool", None)
    if original is None or getattr(original, "_ai_council_profile_sealed", False):
        return

    markers = getattr(registry, "tool_markers", {})

    def add_tool(*args: object, **kwargs: object) -> object:
        result = original(*args, **kwargs)
        name = getattr(result, "name", None)
        if isinstance(name, str) and name in markers and name not in allowed:
            tool_manager.remove_tool(name)  # type: ignore[attr-defined]
            logger.info(
                "profile=%s: %s registered after the profile was applied — removed again",
                profile_name,
                name,
            )
        return result

    add_tool._ai_council_profile_sealed = True  # type: ignore[attr-defined]
    tool_manager.add_tool = add_tool  # type: ignore[attr-defined]


__all__ = ["apply_profile", "get_active_profile"]
