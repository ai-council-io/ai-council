from __future__ import annotations

import logging
from typing import Any

from ai_council_shared.degradation import degraded_marker

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.tools.formatters import (
    format_architecture,
    format_problem_kinds,
    format_quality,
)

logger = logging.getLogger(__name__)


@mcp.tool()
async def get_quality_dashboard(project: str | None = None) -> str:
    """Call to answer 'how healthy is this project?'. Returns ISO 25010 quality scores, fitness functions, and
    convention
    compliance.

    When fitness functions fail, shows the top offending entities with
    file paths and line numbers for quick navigation.

    Args:
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.get_quality_scores(project_id)

    # The side read is best-effort — the scores render without it — and DECLARED when it fails: a
    # dead graph-service otherwise produced exactly the page a clean project produces. The
    # offenders under a failed fitness function arrive with the function itself, named by the
    # analysis that counted them; the whole project's smells are no longer fetched to guess them.
    unread: list[dict[str, str]] = []

    # Unified problem kinds across ALL sources (native + external, ADR-040) —
    # source is metadata, so this surfaces SonarQube bugs/vulns alongside native
    # smells. Best-effort: a quality dashboard must still render without it.
    try:
        kinds_data: dict[str, Any] | None = await client.get_problem_kinds(project_id)
    except Exception as exc:  # noqa: BLE001 - declared below, never fatal to the dashboard
        logger.warning(
            "Quality dashboard: problem kinds read failed for %s", project_id, exc_info=True,
        )
        kinds_data = None
        unread.append(degraded_marker("problem_kinds", "", exc))

    out = format_quality({**result, "degraded": [*(result.get("degraded") or []), *unread]})
    if kinds_data and kinds_data.get("kinds"):
        out = f"{out}\n\n{format_problem_kinds(kinds_data)}"
    return out


@mcp.tool()
async def get_architecture_overview(project: str | None = None) -> str:
    """Call to answer 'how is this system organized?'. Returns architecture style, groups/layers, violations, and
    detected
    patterns (test fixtures excluded).

    Args:
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.get_architecture(project_id)
    return format_architecture(result)
