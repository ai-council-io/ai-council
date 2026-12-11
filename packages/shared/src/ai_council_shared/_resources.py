"""Single source of truth for locating bundled shared resources (ADR-049).

Resource files (default_conventions.yml, mcp_tool_profiles.yml, mcp_modes.yml,
reflection_prompt_defaults.yml) live INSIDE the package at
``ai_council_shared/resources/`` — not in a sibling ``packages/shared/resources``
directory. That placement is deliberate: the files then travel with the package
automatically via each service's existing ``COPY packages/shared/src`` and are
included in the wheel, so no service Dockerfile needs a bespoke
``COPY packages/shared/resources`` line (the recurring FileNotFoundError footgun
this ADR removes).

Every loader — inside shared AND in other services (e.g. mcp-server's
mode_manager) — resolves resources through :func:`resource_path` /
:data:`RESOURCES_DIR` so the location is defined in exactly one place.
"""

from __future__ import annotations

from pathlib import Path

# Resources sit next to this module, inside the package. Because the path is
# derived from this module's own location, any importer (any service that
# depends on ai_council_shared) resolves it correctly regardless of where the
# caller lives.
RESOURCES_DIR: Path = Path(__file__).resolve().parent / "resources"


def resource_path(name: str) -> Path:
    """Absolute path to a bundled shared resource file by basename."""
    return RESOURCES_DIR / name
