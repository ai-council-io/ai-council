from __future__ import annotations

import json

import httpx

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp


@mcp.tool()
async def start_analysis(project: str | None = None, layers: list[str] | None = None) -> str:
    """Call after changing proto/, graph schema, or analysis plugins — or when project data looks stale — to rebuild the
    knowledge base (analysis layers L1-L10). Returns a job_id to poll with get_analysis_progress.

    Args:
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
        layers: Optional list of specific layers (e.g. ["L1", "L2"]). All layers by default.
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.start_analysis(project_id=project_id, layers=layers)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def get_analysis_progress(job_id: str) -> str:
    """Call after start_analysis to poll a job by job_id. Returns state, current layer, and progress.

    Args:
        job_id: Analysis job UUID
    """
    client = get_client()
    try:
        result = await client.get_progress(job_id=job_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return json.dumps(
                {"error": "job_not_found", "job_id": job_id,
                 "hint": "Check the job_id from start_analysis; old jobs may be pruned."},
                ensure_ascii=False, indent=2,
            )
        raise
    return json.dumps(result, ensure_ascii=False, indent=2)
