"""Which project the tool call being served works in, and whether anybody named it.

## What this does not do

It does not choose the project. `mcp_server.client.resolve_project` does — from what the caller
named, or, when it named nothing, from the projects the caller's own session reported to the
gateway (`/api/v1/session-projects`). This module only carries that answer through the rest of the
call, for two readers:

* the tool's result, which says a DERIVED project out loud (`<project_derived …/>`). An answer about
  a project nobody named, read as if it had been named, is how a note lands in the wrong project;
* telemetry, which stamps the project on the call's event — `project_id` was empty on every call.

It does not reach a tool that never calls `resolve_project`, and it says nothing about a named
project: naming one is the caller's own statement, and repeating it back is noise.

Strict JSON answers get no notice. Three tools render JSON a caller may parse, and prose appended
there would turn a working answer into a parse error — the same rule the attribution notice follows.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mcp_server.xml_text import xml_attr

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

_AsyncToolFn = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class ProjectScope:
    """The project a call works in."""

    project_id: str
    #: The name, when resolution had it on hand; a UUID passed straight through has none.
    project_name: str = ""
    #: "" when the caller (or the deployment default) named it; `session` or `tree` when it was
    #: derived from what the caller's own session — else its working tree — reported.
    derived_from: str = ""


_SCOPE: ContextVar[ProjectScope | None] = ContextVar("aic_project_scope", default=None)


def note_project(scope: ProjectScope) -> None:
    """Record the project the current call resolved. Called by `resolve_project` only."""
    _SCOPE.set(scope)


def resolved_project() -> ProjectScope | None:
    """The project the current call resolved so far, or None when it has resolved none."""
    return _SCOPE.get()


def with_project_scope(fn: _AsyncToolFn) -> _AsyncToolFn:
    """Scope a tool call's resolved project to that call, and announce a derived one in its answer."""

    async def outer(**kwargs: Any) -> Any:  # noqa: ANN401 — passthrough wrapper
        token = _SCOPE.set(None)
        try:
            result = await fn(**kwargs)
            scope = _SCOPE.get()
        finally:
            _SCOPE.reset(token)
        if (
            scope is None
            or not scope.derived_from
            or not isinstance(result, str)
            or result.lstrip().startswith(("{", "["))
        ):
            return result
        name = scope.project_name or scope.project_id
        return (
            f"{result}\n\n<project_derived project=\"{xml_attr(name)}\" "
            f"project_id=\"{xml_attr(scope.project_id)}\" from=\"{xml_attr(scope.derived_from)}\" "
            "reason=\"no project was named, and this is the one project your "
            f"{xml_attr(scope.derived_from)} has been working in — pass `project` to work in "
            "another\"/>"
        )

    return outer


def wrap_all_tools_with_project_scope(mcp_instance: MCPServer) -> int:
    """Wrap every registered tool. Must run AFTER the telemetry wrap, so the event is built inside
    the scope and can read the project; returns the number of tools wrapped."""
    tools = mcp_instance._tool_manager._tools  # noqa: SLF001 — no public accessor
    for tool in tools.values():
        tool.fn = with_project_scope(tool.fn)  # type: ignore[attr-defined]
    return len(tools)


__all__ = [
    "ProjectScope",
    "note_project",
    "resolved_project",
    "with_project_scope",
    "wrap_all_tools_with_project_scope",
]
