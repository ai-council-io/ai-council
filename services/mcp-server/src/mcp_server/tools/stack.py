"""MCP tools for technology stack detection and framework guidance."""

from __future__ import annotations

import logging

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.tools.formatters import format_stack_guidance, format_technology_stack

logger = logging.getLogger(__name__)


@mcp.tool()
async def get_technology_stack(project: str | None = None) -> str:
    """Call to learn the frameworks, databases, and tooling in use BEFORE proposing libraries or infra changes. Returns
    detected technologies with versions and confidence.

    Returns frameworks, databases, ORMs, build tools, platforms, and
    other technologies detected during analysis, grouped by category with confidence.
    Version details identify package declarations, dependency requirements, or differing
    declarations, with their manifest paths.

    Args:
        project: Project UUID or name. Omit to use default.
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.get_technologies(project_id)
    return format_technology_stack(data)


@mcp.tool()
async def get_stack_guidance(
    project: str | None = None,
    focus: str | None = None,
) -> str:
    """Call BEFORE working with an unfamiliar part of this project's stack. Returns expert guidance for the detected
    technologies.

    Returns framework-specific conventions, best practices, directory
    structure expectations, common patterns, and pitfalls.  For known
    platforms (SuiteCRM, WordPress, etc.) returns a curated expert guide.
    For other stacks, uses the RAG pipeline if LLM is configured.

    Args:
        project: Project UUID or name. Omit to use default.
        focus: Optional focus area — "conventions", "architecture",
            "testing", "security", "performance", or a specific
            framework name (e.g. "react", "django", "suitecrm").
    """
    project_id = await resolve_project(project)
    client = get_client()

    # Fetch guidance from rag-service (static guide or LLM fallback).
    guidance_data = await client.get_stack_guidance(project_id, focus)

    # Also fetch full technology list for the formatter.
    stack_data = await client.get_technologies(project_id)

    source = guidance_data.get("source", "none")
    guidance = guidance_data.get("guidance", "")

    if source == "static_guide" and guidance:
        return format_stack_guidance(stack_data, guide_content=guidance)
    # No curated guide: `guidance` then carries the reason rather than an empty string, and the
    # reason is the answer. It used to be dropped here and replaced by "LLM not configured",
    # which named a capability the product does not have instead of the fact it does know.
    return format_stack_guidance(stack_data, note=guidance)
