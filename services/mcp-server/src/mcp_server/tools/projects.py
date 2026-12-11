from __future__ import annotations

import logging

from ai_council_shared.degradation import degraded_marker

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.tools.formatters import format_project_overview, format_projects

logger = logging.getLogger(__name__)


@mcp.tool()
async def list_projects() -> str:
    """Call FIRST in a session when the project id or name is unknown or ambiguous. Returns every analyzed project
    you can reach — across all your companies — with IDs, names, and languages."""
    client = get_client()
    # Spans every company the caller belongs to, deliberately: this listing must
    # agree with what ``resolve_project`` will accept. When it did not, a name
    # that resolved fine was missing from the list, and "not in the list" read as
    # "does not exist" — which is exactly how knowledge got written into the
    # wrong company's project (2026-07-31).
    result = await client.list_projects(all_companies=True)
    projects = result.get("projects", result if isinstance(result, list) else [])
    return format_projects(projects)


@mcp.tool()
async def get_project_overview(project: str | None = None) -> str:
    """Call for a quick shape-of-the-project sanity check. Returns project details and graph statistics (node/edge
    counts
    by type).

    Args:
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    proj = await client.get_project(project_id)
    # The statistics are best-effort — the project details answer without them — and DECLARED
    # when they fail (ADR-204): left out silently, "the gateway did not answer" read as "this
    # project has no graph data", measured during a redeploy on 2026-10-13.
    unread: list[dict[str, str]] = []
    try:
        stats = await client.get_project_stats(project_id)
    except Exception as exc:  # noqa: BLE001 - declared below, never fatal to the overview
        logger.warning("Project overview: statistics read failed for %s", project_id, exc_info=True)
        stats = {}
        unread.append(degraded_marker("stats", "", exc))
    return format_project_overview({"project": proj, "stats": stats, "degraded": unread})
