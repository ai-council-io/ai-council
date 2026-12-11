"""Tool marker and profile system for MCP tool classification.

Tools are tagged with markers (ReadOnly, Write, Reflection, etc.) in a
YAML configuration file. Profiles define subsets of tools by
including/excluding marker groups. At MCP server startup, the active
profile determines which tools are available to the client.

Override chain (first wins):
  1. ``<project_root>/.ai-council/mcp_tool_profiles.yml``
  2. ``~/.ai-council/mcp_tool_profiles.yml``
  3. Packaged default in ``ai_council_shared/resources/mcp_tool_profiles.yml``, plus the markers a
     build's extension declares for its own tools (``extra_tools``) — the packaged file names only
     the open tools, and the user and project overrides apply to both.
"""
from __future__ import annotations

import enum
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ai_council_shared._resources import resource_path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default YAML path
# ---------------------------------------------------------------------------

_DEFAULT_YAML = resource_path("mcp_tool_profiles.yml")


# ---------------------------------------------------------------------------
# Marker enum
# ---------------------------------------------------------------------------


class ToolMarker(enum.Enum):
    """Classification marker for an MCP tool."""

    ReadOnly = "ReadOnly"
    Write = "Write"
    Reflection = "Reflection"
    Optional = "Optional"
    Beta = "Beta"
    Ops = "Ops"
    Meta = "Meta"
    HookDelivered = "HookDelivered"
    ModelRun = "ModelRun"


# ---------------------------------------------------------------------------
# Profile config
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolProfileConfig:
    """A named profile that selects tools by marker inclusion/exclusion."""

    name: str
    description: str
    include_markers: frozenset[ToolMarker]
    exclude_markers: frozenset[ToolMarker]


# ---------------------------------------------------------------------------
# Marker registry
# ---------------------------------------------------------------------------


@dataclass
class MarkerRegistry:
    """Maps tool names to their markers and profiles."""

    tool_markers: dict[str, frozenset[ToolMarker]] = field(default_factory=dict)
    profiles: dict[str, ToolProfileConfig] = field(default_factory=dict)
    marker_descriptions: dict[str, str] = field(default_factory=dict)

    def get_markers(self, tool_name: str) -> frozenset[ToolMarker]:
        """Return markers for a tool, or empty set if unknown."""
        return self.tool_markers.get(tool_name, frozenset())

    def resolve_tools_for_profile(self, profile_name: str) -> set[str]:
        """Compute the set of tool names that should be active for a profile.

        Resolution rules:
        - ``include_markers`` empty → all tools included (before exclusions).
        - A tool is included if it has **any** marker in ``include_markers``.
        - A tool is excluded if it has **any** marker in ``exclude_markers``.
        - Tools with the ``Meta`` marker are **always** included.
        - Exclusion wins over inclusion (except for Meta).
        """
        if profile_name not in self.profiles:
            raise KeyError(f"unknown profile '{profile_name}', available: {sorted(self.profiles)}")

        profile = self.profiles[profile_name]
        result: set[str] = set()

        for tool_name, markers in self.tool_markers.items():
            # Meta tools are always included
            if ToolMarker.Meta in markers:
                result.add(tool_name)
                continue

            # Inclusion check
            if profile.include_markers and not markers & profile.include_markers:
                continue
            # else: empty include_markers means include everything

            # Exclusion check
            if profile.exclude_markers and markers & profile.exclude_markers:
                continue

            result.add(tool_name)

        return result


# ---------------------------------------------------------------------------
# YAML loader
# ---------------------------------------------------------------------------


def parse_markers(raw: list[str]) -> frozenset[ToolMarker]:
    """Parse a list of marker name strings into a frozenset of ToolMarker."""
    result: set[ToolMarker] = set()
    for name in raw:
        try:
            result.add(ToolMarker(name))
        except ValueError:
            logger.warning("unknown marker '%s' in tool profiles YAML — skipping", name)
    return frozenset(result)


def load_profiles(
    yaml_path: str | Path | None = None,
    *,
    project_root: str | Path | None = None,
    extra_tools: Mapping[str, Iterable[ToolMarker]] | None = None,
) -> MarkerRegistry:
    """Load marker registry from YAML with override chain.

    Parameters
    ----------
    yaml_path:
        Path to the default YAML. If ``None``, uses the packaged default.
    project_root:
        Optional project root for project-level overrides.
    extra_tools:
        Markers of tools the base YAML does not name — those a build's extension registers. Added
        to the base before the overrides. A name the base already marks raises ``ValueError``: an
        extension declares its own tools, it does not re-mark open ones.
    """
    base_path = Path(yaml_path) if yaml_path else _DEFAULT_YAML

    # Load base
    if not base_path.exists():
        raise FileNotFoundError(f"tool profiles YAML not found: {base_path}")

    with base_path.open() as f:
        data: dict = yaml.safe_load(f)

    _add_extra_tools(data, extra_tools or {})

    # Apply overrides (user global, then project)
    for override_path in _override_paths(project_root):
        if override_path.exists():
            logger.info("applying tool profiles override from %s", override_path)
            with override_path.open() as f:
                override_data: dict = yaml.safe_load(f) or {}
            _merge_override(data, override_data)

    return _build_registry(data)


def _add_extra_tools(data: dict, extra_tools: Mapping[str, Iterable[ToolMarker]]) -> None:
    """Add the extension's tools to the base data (mutates it), refusing a name the base marks."""
    tools = data.setdefault("tools", {}) or {}
    data["tools"] = tools
    clashing = sorted(set(extra_tools) & set(tools))
    if clashing:
        raise ValueError(f"extension tools already marked in the tool profiles YAML: {clashing}")
    for name, markers in extra_tools.items():
        tools[name] = sorted(marker.value for marker in markers)


def _override_paths(project_root: str | Path | None) -> list[Path]:
    """Return override paths in order (user global first, then project)."""
    paths: list[Path] = []
    user_override = Path.home() / ".ai-council" / "mcp_tool_profiles.yml"
    paths.append(user_override)
    if project_root:
        project_override = Path(project_root) / ".ai-council" / "mcp_tool_profiles.yml"
        paths.append(project_override)
    return paths


def _merge_override(base: dict, override: dict) -> None:
    """Merge override data into base (mutates base in place).

    Override rules:
    - ``tools`` entries are merged (override adds/replaces per-tool markers)
    - ``profiles`` entries are merged (override adds/replaces per-profile config)
    - ``markers`` entries are merged
    """
    if "markers" in override:
        base.setdefault("markers", {}).update(override["markers"])
    if "tools" in override:
        base.setdefault("tools", {}).update(override["tools"])
    if "profiles" in override:
        base.setdefault("profiles", {}).update(override["profiles"])


def _build_registry(data: dict) -> MarkerRegistry:
    """Build a MarkerRegistry from parsed YAML data."""
    registry = MarkerRegistry()

    # Marker descriptions
    for name, info in (data.get("markers") or {}).items():
        desc = info.get("description", "") if isinstance(info, dict) else str(info)
        registry.marker_descriptions[name] = desc

    # Tool → markers
    for tool_name, marker_names in (data.get("tools") or {}).items():
        if not isinstance(marker_names, list):
            logger.warning("tool '%s' has non-list markers: %s — skipping", tool_name, marker_names)
            continue
        registry.tool_markers[tool_name] = parse_markers(marker_names)

    # Profiles
    for profile_name, profile_data in (data.get("profiles") or {}).items():
        if not isinstance(profile_data, dict):
            continue
        registry.profiles[profile_name] = ToolProfileConfig(
            name=profile_name,
            description=profile_data.get("description", ""),
            include_markers=parse_markers(profile_data.get("include_markers", [])),
            exclude_markers=parse_markers(profile_data.get("exclude_markers", [])),
        )

    return registry


__all__ = [
    "MarkerRegistry",
    "ToolMarker",
    "ToolProfileConfig",
    "load_profiles",
    "parse_markers",
]
