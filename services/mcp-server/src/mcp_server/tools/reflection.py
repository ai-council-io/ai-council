"""The completion checklist as an MCP tool — the same text the Stop hook delivers.

WHAT IT DOES NOT DO, first: on the default profiles nobody sees this tool. It is marked
`HookDelivered` (`mcp_tool_profiles.yml`), because the Stop hook (`completion-check.sh`) fetches
the same checklist from `/mcp/hooks/completion-check` at the end of every turn that leaves
uncommitted changes, without depending on the agent choosing to call anything. The tool stays for
the `all` profile and renders through the one function the hook's route renders through
(`reflection_core.render_completion_check`), so the two cannot drift.
"""
from __future__ import annotations

from mcp_server.client import resolve_project
from mcp_server.reflection_core import render_completion_check
from mcp_server.server import mcp


@mcp.tool()
async def think_about_whether_you_are_done(
    project: str | None = None,
    edited_files: list[str] | None = None,
) -> str:
    """Call when you believe the task is finished — BEFORE reporting done. Returns a completion checklist (tests,
    conventions, knowledge persistence).

    Call this when the task appears finished. It verifies:
    - Tests pass and linting is clean
    - Must-conventions are satisfied
    - Knowledge entries have been persisted
    - No outstanding smells introduced

    Args:
        project: Project UUID or name. Omit to see available projects.
        edited_files: List of files you edited during this task.
    """
    project_id = await resolve_project(project)
    return await render_completion_check(project_id, edited_files)
