"""Tool views: which tools ONE client connection lists and may call, by its context and modes.

What this does not do, first:

* It never changes what the server REGISTERS. The FastMCP registry is shared by every
  connection of the process and is not touched after start-up; a view only narrows what one
  connection lists and may call (``mcp_server.tool_view.ToolViewMiddleware`` applies it).
  Until ADR-192 this module removed tools from that registry, so one agent's
  ``switch_mode(modes=["review"])`` hid the write tools of every user of every company —
  production, 2026-09-28..30: 24 switches from 18 sessions of one account, 444 calls by 8 users
  with no write tool to call (``knowledge/note/bd43295ec7f845a39649c40068cb2fab``).
* A view cannot bring back a tool the server's profile excluded: it is computed against the
  live registry, which ``mcp_server.profile`` sealed at start-up.
* A view does not outlive its connection. It is kept against the SDK ``Connection`` object in a
  weak mapping, so it goes when the connection goes — a server restart, a client reconnect.
* It is not a permission. A session widens its own view again with ``switch_mode``; a server-held
  read-only restriction is a different mechanism.
* Connections that live for one exchange (protocol 2026-07-28 over HTTP, stateless HTTP) have
  nowhere to keep a view; ``switch_mode`` refuses there (``mcp_server.incoming.incoming_connection``).

A context sets the base profile; modes compose on top IN ORDER. Each mode adds the tools
carrying any of its ``add_markers``, then removes those carrying any of its ``remove_markers``
(``Meta`` tools are never removed), so a later mode overrides an earlier one:
``["write", "review"]`` ends read-only.
"""
from __future__ import annotations

import logging
import weakref
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from ai_council_shared._resources import resource_path
from ai_council_shared.tools.profiles import MarkerRegistry, ToolMarker, parse_markers

from mcp_server.extension import marker_registry

logger = logging.getLogger(__name__)

# Resolve the packaged modes YAML through the shared package (ADR-049) rather
# than walking the repo tree — it lives inside ai_council_shared/resources/.
_DEFAULT_MODES_YAML = resource_path("mcp_modes.yml")

#: How many characters of a session id a person is shown — enough to find it in MCP Live.
_SESSION_PREFIX = 8


# ---------------------------------------------------------------------------
# Mode / Context config
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModeConfig:
    """A composable mode that modifies tool visibility."""

    name: str
    description: str
    add_markers: frozenset[ToolMarker]
    remove_markers: frozenset[ToolMarker]


@dataclass(frozen=True)
class ContextConfig:
    """A client context that sets the default profile."""

    name: str
    description: str
    default_profile: str


# ---------------------------------------------------------------------------
# Mode YAML loader
# ---------------------------------------------------------------------------


def load_modes_config(
    yaml_path: str | Path | None = None,
) -> tuple[dict[str, ContextConfig], dict[str, ModeConfig]]:
    """Load contexts and modes from YAML.

    Only the packaged file (or an explicit ``yaml_path``) is read: unlike the tool profiles,
    modes have no user or project override.

    Returns
    -------
    tuple[dict[str, ContextConfig], dict[str, ModeConfig]]
    """
    path = Path(yaml_path) if yaml_path else _DEFAULT_MODES_YAML
    if not path.exists():
        logger.warning("modes YAML not found at %s — using empty config", path)
        return {}, {}

    with path.open() as f:
        data: dict = yaml.safe_load(f) or {}

    contexts: dict[str, ContextConfig] = {}
    for name, info in (data.get("contexts") or {}).items():
        if not isinstance(info, dict):
            continue
        contexts[name] = ContextConfig(
            name=name,
            description=info.get("description", ""),
            default_profile=info.get("default_profile", "dev"),
        )

    modes: dict[str, ModeConfig] = {}
    for name, info in (data.get("modes") or {}).items():
        if not isinstance(info, dict):
            continue
        modes[name] = ModeConfig(
            name=name,
            description=info.get("description", ""),
            add_markers=parse_markers(info.get("add_markers", [])),
            remove_markers=parse_markers(info.get("remove_markers", [])),
        )

    return contexts, modes


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Refusal:
    """A call this server will not run, and the sentence that says why."""

    text: str
    #: True when the connection's own view hid a registered tool — its client holds a stale list.
    hidden_by_view: bool


@dataclass(frozen=True)
class ToolView:
    """What one connection chose: its context, the profile that implies, and its modes."""

    context: str
    profile: str
    modes: tuple[str, ...] = ()
    switched_at: datetime | None = None
    #: The client's own session (``X-AI-Council-Session-ID``) at the switch — what MCP Live shows.
    client_session: str = ""
    #: The transport's ``mcp-session-id`` — the unit whose tool list this view shapes.
    transport_session: str = ""

    def session_label(self) -> str:
        """A short name a person can look up in MCP Live; the transport id when the client sent none."""
        return (self.client_session or self.transport_session)[:_SESSION_PREFIX]


@dataclass
class ModeManager:
    """Resolves and keeps per-connection tool views. Never touches the FastMCP registry."""

    _marker_registry: MarkerRegistry
    _default_profile: str
    _default_context: str = "standalone"
    _contexts: dict[str, ContextConfig] = field(default_factory=dict)
    _mode_configs: dict[str, ModeConfig] = field(default_factory=dict)
    _protected_tools: frozenset[str] = field(default_factory=frozenset)
    #: Connection -> its view. Weak: a view goes with its connection. A connection absent here
    #: sees the default view.
    _views: weakref.WeakKeyDictionary[Any, ToolView] = field(
        default_factory=weakref.WeakKeyDictionary, repr=False,
    )

    @property
    def default_view(self) -> ToolView:
        """The view a new connection starts with: the server's profile and context, no modes."""
        return ToolView(context=self._default_context, profile=self._default_profile)

    @property
    def default_profile(self) -> str:
        return self._default_profile

    @property
    def default_context(self) -> str:
        return self._default_context

    def is_default(self, view: ToolView) -> bool:
        return (
            not view.modes
            and view.context == self._default_context
            and view.profile == self._default_profile
        )

    def view_of(self, connection: object | None) -> ToolView:
        """The view of ``connection``; the default one for ``None`` or a connection that never switched."""
        if connection is None:
            return self.default_view
        return self._views.get(connection, self.default_view)

    def set_view(self, connection: object, view: ToolView) -> None:
        """Keep ``view`` for ``connection``. A view equal to the default drops the entry."""
        if self.is_default(view):
            self._views.pop(connection, None)
        else:
            self._views[connection] = view

    def live_views(self) -> list[ToolView]:
        """Views held by connections that are still open, oldest switch first."""
        views = list(self._views.values())
        return sorted(views, key=lambda v: v.switched_at or datetime.min.replace(tzinfo=UTC))

    def resolve(
        self,
        view: ToolView,
        *,
        modes: Iterable[str] | None = None,
        context: str | None = None,
    ) -> ToolView:
        """The view ``view`` becomes when its session asks for ``modes`` and/or ``context``. Pure.

        ``None`` leaves that half unchanged; an empty ``modes`` resets to the context's base
        profile. A context change keeps the active modes. Raises ``ValueError`` naming the valid
        choices for an unknown mode or context, before anything is changed.
        """
        new_context, new_profile = view.context, view.profile
        if context is not None:
            if context not in self._contexts:
                raise ValueError(
                    f"unknown context '{context}', available: {sorted(self._contexts)}"
                )
            new_context = context
            new_profile = self._contexts[context].default_profile
        new_modes = view.modes
        if modes is not None:
            new_modes = tuple(modes)
            for mode_name in new_modes:
                if mode_name not in self._mode_configs:
                    raise ValueError(
                        f"unknown mode '{mode_name}', available: {sorted(self._mode_configs)}"
                    )
        return replace(view, context=new_context, profile=new_profile, modes=new_modes)

    def visible(self, view: ToolView, registered: Iterable[str]) -> frozenset[str]:
        """The names from ``registered`` that ``view`` lists and may call. Pure.

        Built from ``view.profile``, then each mode in order; protected tools and tools the
        profile YAML does not classify are always kept. Intersected with ``registered``, so a
        view can narrow the server's set or restore it, never exceed it.
        """
        registered_names = frozenset(registered)
        allowed = set(self._marker_registry.resolve_tools_for_profile(view.profile))
        for mode_name in view.modes:
            mode = self._mode_configs[mode_name]
            if mode.add_markers:
                for tool_name, markers in self._marker_registry.tool_markers.items():
                    if markers & mode.add_markers:
                        allowed.add(tool_name)
            if mode.remove_markers:
                allowed = {
                    tool_name for tool_name in allowed
                    if ToolMarker.Meta in self._marker_registry.get_markers(tool_name)
                    or not self._marker_registry.get_markers(tool_name) & mode.remove_markers
                }
        allowed |= self._protected_tools
        allowed |= {n for n in registered_names if n not in self._marker_registry.tool_markers}
        return frozenset(registered_names & allowed)

    def excluded_by_profile(self, name: str, registered: Iterable[str]) -> bool:
        """Whether ``name`` is a tool this server knows of but its profile keeps unregistered."""
        return name in self._marker_registry.tool_markers and name not in frozenset(registered)

    def markers_of(self, name: str) -> list[str]:
        return sorted(marker.value for marker in self._marker_registry.get_markers(name))

    def refusal(self, view: ToolView, name: str, registered: Iterable[str]) -> Refusal | None:
        """Why a connection with ``view`` may not call ``name``, or ``None`` when nothing here objects.

        Two causes are named, because the SDK's ``Unknown tool: <name>`` names neither: the
        connection's own view hides a registered tool, or the server's profile left the tool
        unregistered. A name this server has never heard of gets ``None`` — the SDK's answer is
        the truth for it.
        """
        registered_names = frozenset(registered)
        if name in registered_names:
            if name in self.visible(view, registered_names):
                return None
            return Refusal(text=self._hidden_text(view, name), hidden_by_view=True)
        if self.excluded_by_profile(name, registered_names):
            markers = ", ".join(self.markers_of(name)) or "no marker"
            return Refusal(
                text=(
                    f"'{name}' is not served by this server: its tool profile "
                    f"'{self._default_profile}' leaves out tools marked {markers}. The operator "
                    "chooses the profile with AI_COUNCIL_MCP_TOOL_PROFILE; switch_mode cannot add "
                    "a tool the profile left out."
                ),
                hidden_by_view=False,
            )
        return None

    def _hidden_text(self, view: ToolView, name: str) -> str:
        if view.modes:
            noun = "modes" if len(view.modes) > 1 else "mode"
            cause = f"{noun} " + ", ".join(f"'{mode}'" for mode in view.modes)
        else:
            cause = f"context '{view.context}' (profile '{view.profile}')"
        when = f" (switch_mode at {view.switched_at:%H:%M:%S} UTC)" if view.switched_at else ""
        restore = "switch_mode(modes=[]) restores the server's full set"
        if view.context != self._default_context:
            restore += f" once switch_mode(context='{self._default_context}') restores the context"
        return (
            f"'{name}' is hidden in THIS session by {cause}{when}; other sessions are not "
            f"affected. To call it here, reset this session: {restore}."
        )

    def config_snapshot(self, registered: Iterable[str]) -> dict[str, Any]:
        """What ``/config`` answers: the view a NEW session gets, and the sessions that chose another.

        No user or company is named here: ``/config`` is not tenant-scoped, and a session label
        is enough to find the session in MCP Live, which is.
        """
        registered_names = sorted(registered)
        sessions = []
        for view in self.live_views():
            visible = self.visible(view, registered_names)
            sessions.append({
                "session": view.session_label(),
                "context": view.context,
                "profile": view.profile,
                "modes": list(view.modes),
                "visible_tool_count": len(visible),
                "hidden_tools": sorted(set(registered_names) - visible),
                "since": view.switched_at.isoformat() if view.switched_at else None,
            })
        return {
            "profile": self._default_profile,
            "context": self._default_context,
            "modes_scope": "session",
            "active_tools": registered_names,
            "total_registered": len(registered_names),
            "active_tool_count": len(registered_names),
            "sessions_with_own_view": sessions,
            "available_profiles": sorted(self._marker_registry.profiles.keys()),
            "available_modes": sorted(self._mode_configs.keys()),
            "available_contexts": sorted(self._contexts.keys()),
        }


# ---------------------------------------------------------------------------
# Module-level singleton — the CONFIGURATION is shared; the views are per connection.
# ---------------------------------------------------------------------------

_mode_manager: ModeManager | None = None


def get_mode_manager() -> ModeManager | None:
    return _mode_manager


def init_mode_manager(
    *,
    profile_name: str = "dev",
    context_name: str = "standalone",
    modes_yaml_path: str | Path | None = None,
) -> ModeManager:
    """Initialize the process's ModeManager: the configuration every connection's view reads."""
    global _mode_manager  # noqa: PLW0603

    contexts, mode_configs = load_modes_config(modes_yaml_path)
    manager = ModeManager(
        _marker_registry=marker_registry(),
        _default_profile=profile_name,
        _default_context=context_name,
        _contexts=contexts,
        _mode_configs=mode_configs,
        _protected_tools=frozenset({"switch_mode"}),
    )
    _mode_manager = manager
    logger.info(
        "ModeManager initialized: profile=%s, context=%s, modes are per session",
        profile_name,
        context_name,
    )
    return manager


__all__ = [
    "ContextConfig",
    "ModeConfig",
    "ModeManager",
    "Refusal",
    "ToolView",
    "get_mode_manager",
    "init_mode_manager",
    "load_modes_config",
]
