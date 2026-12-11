"""MCP tool — export a project's canonical-JSON knowledge bundle (T12.1).

Wraps the api-gateway endpoint ``GET /api/v1/projects/{id}/export-knowledge``.
Returns the bundle text + sanity-check counts so the AI assistant can
hand it back to the developer or pipe it into an import elsewhere.

Why this tool exists: AI assistants (Claude Code, Cursor, etc.) need
a programmatic way to ask «give me this project's conventions and
knowledge in a portable format» — for instance, when the developer asks
«export this project so I can share the knowledge base with a new
machine».  The UI export button (T12.3) covers the human path; this
tool covers the assistant path.
"""

from __future__ import annotations

import logging

from ai_council_shared.export import FORMAT_VERSION

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp

logger = logging.getLogger(__name__)


@mcp.tool()
async def export_project_knowledge(project: str) -> str:
    """Call when the user asks to back up or transfer curated knowledge and conventions to another Council instance.
    Returns the canonical-JSON knowledge bundle (v1.0).

    Bundle shape is specified in ``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a``: includes
    every ``:Convention`` and ``:KnowledgeEntry`` for the project,
    binding FQNs preserved, authorship resolved to emails.  Same
    format as the orchestrator's APOC on-mutation backup — bundles
    written by either path are interchangeable.

    The bundle is returned as a JSON-text string ready for the
    assistant to surface, save to disk, or feed into a paired
    `import_project_knowledge` (P12.2, not yet implemented) on a
    different Council instance.

    Args:
        project: Project name or UUID. If omitted, will list available
            projects.

    Returns:
        An XML-tagged result with ``<export_bundle>`` (the canonical
        JSON text) plus a sibling ``<summary>`` carrying the convention
        + knowledge entry counts and the server-suggested filename.
        Format is stable for parsing — same envelope shape as other
        bulk-data tools (``list_knowledge``).

    Errors:
        * 404 → project not found OR caller is not the owner (existence
          hiding — same status for both per ADR-rationale in
          ``test_export.py::TestAuthorization``).
        * 503 → graph-service / state-service / rag-service downstream
          unavailable.  Operator retries once infra recovers.
    """
    project_id = await resolve_project(project)
    client = get_client()

    result = await client.export_project_knowledge(project_id)
    # Wrap in stable XML tags so the assistant can parse the bundle
    # text out of the structured envelope without confusing it with
    # the summary line.  The bundle itself has a `"format_version"`
    # field as the first JSON key (deterministic ordering) so
    # downstream consumers can validate the contract.
    bundle_text = result["bundle_text"]
    # ``withheld`` is rendered unconditionally. This bundle is a PORTABLE copy,
    # not the whole project: deleted entries and knowledge living only on
    # unlanded branch work are left out by policy. Printed only when non-empty,
    # its absence would read as "the project has nothing else" — a quiet signal
    # confused with an absent one.
    summary = (
        f"<summary>\n"
        f"  conventions={result['convention_count']} "
        f"knowledge_entries={result['knowledge_entry_count']} "
        f"bytes={result['byte_size']} "
        f"withheld={result.get('withheld', 'unknown')} "
        f'filename="{result["filename"]}"\n'
        f"</summary>"
    )
    # The version comes from the shared constant, not a literal: two copies of a
    # format version are two caps that drift, and the envelope attribute would
    # keep claiming 1.1 after the format moved on.
    return (
        f'<export_bundle format="json" version="{FORMAT_VERSION}">\n{bundle_text}\n'
        f"</export_bundle>\n{summary}"
    )
