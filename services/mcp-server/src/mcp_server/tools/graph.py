from __future__ import annotations

import logging
from typing import Literal

from ai_council_shared.degradation import degraded_marker
from ai_council_shared.fqn import without_entity_suffix
from ai_council_shared.tool_arguments import FILTER_NOT_APPLIED, to_list

from mcp_server.client import (
    current_task_id,
    get_client,
    resolve_project,
    resolve_repo,
)
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.server import mcp
from mcp_server.tools.branch_anchors import read_branch, read_line
from mcp_server.tools.formatters import (
    fmt_degraded,
    format_architecture_history,
    format_entity,
    format_graph,
    format_path,
    format_usages,
)
from mcp_server.xml_text import xml_attr, xml_text

logger = logging.getLogger(__name__)


@mcp.tool()
async def explore_entity(
    fqn: str,
    project: str | None = None,
    snippet_lines: int = 30,
    include_tests: bool = False,
    repo: str | None = None,
) -> str:
    """Call to understand one specific class/function/module you are about to touch — INSTEAD of reading the whole file.
    Returns location, dependencies, dependents, children, knowledge excerpts, and a source snippet.

    Returns properties, breadcrumb path, children (methods for classes),
    code smells, patterns, and architecture group for the entity.

    Response size: entity sections share a whole-response budget and report omissions.
    Rules are delivered whole. Source snippets contain at most 100 lines.

    Args:
        fqn: Fully Qualified Name (e.g. "mypackage.module.ClassName")
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
        snippet_lines: Number of source lines to include (1-100, default 30)
        include_tests: Include test code in dependents (excluded by default to reduce noise)
        repo: Repository name or UUID when the reader's branch belongs to one repository.
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.get_entity_context(
        project_id, fqn, snippet_lines=min(snippet_lines, 100),
        line=await read_line(client, project_id, await resolve_repo(project_id, repo)),
    )
    if not result.get("entity"):
        return await _suggest_entities(client, project_id, fqn)
    return format_entity(result, exclude_tests=not include_tests)


@mcp.tool()
async def architecture_as_of(
    at: str = "",
    compare_to: str = "",
    project: str | None = None,
    all_branches: bool = False,
    repo: str | None = None,
    kinds: str | list[str] | None = None,
) -> str:
    """Call to learn WHEN the architecture changed — what depended on what at a past date.
    Answers "when did this dependency appear", "what changed since the release", "when did this
    architecture violation start" — questions the current graph cannot answer because it only
    holds now.

    Ask with one date to get a slice, or with two to get the diff between them. The diff runs
    FROM `at` TO `compare_to`, so `at` is the older moment in the usual reading.

    Only architectural edges keep a history — package dependencies, component membership, and
    dependency-rule violations. Call-level and file-level edges do not (ADR-064), so this will
    not tell you when a method started calling another.

    Two limits the answer states for itself, and both change what it can mean. Its RESOLUTION is
    one analysis run, not one edit: a relationship that appeared and vanished between two runs
    leaves no trace. And closed history is kept for a bounded window — a moment behind it comes
    back as `before_retention` rather than as a short list that looks like a small architecture.

    Args:
        at: ISO-8601 moment, e.g. "2026-06-01" or "2026-06-01T12:00:00Z". Empty = now.
        compare_to: Second moment. Given, the answer also carries the diff from `at` to here.
        project: Project UUID or name. Omit to see available projects.
        all_branches: Answer across every line of development rather than the one your
            working tree is on. Your branch is MEASURED, never stated — history is kept per
            line of development, so a branch with its own analysed overlay answers about ITS
            architecture; one without says so and answers from the base line.
        repo: Repository name, when the project has several and the branch belongs to one.
        kinds: Edge kinds to narrow to — list, JSON string, or comma-separated, e.g.
            ["DEPENDS_ON"] or "DEPENDS_ON". Empty = every kind that keeps history.
    """
    project_id = await resolve_project(project)
    repo_id = await resolve_repo(project_id, repo)
    client = get_client()
    result = await client.get_architecture_as_of(
        project_id,
        at=at,
        compare_to=compare_to,
        kinds=",".join(to_list(kinds, if_omitted=FILTER_NOT_APPLIED)),
        branch=await read_branch(get_client(), project_id, all_branches=all_branches),
        repo_id=repo_id,
        task_id=current_task_id(),
    )
    return format_architecture_history(result)


async def _suggest_entities(
    client: AsyncHTTPClient,
    project_id: str,
    fqn: str,
) -> str:
    """Search for similar entities when exact FQN is not found."""
    # Extract the meaningful name part for search
    after_prefix = fqn.split("/", 1)[-1] if "/" in fqn else fqn
    last_segment = without_entity_suffix(after_prefix.rsplit(".", 1)[-1])

    try:
        search_result = await client.search_entities(
            project_id, last_segment, limit=5,
        )
        items = search_result.get("results", [])
    except Exception as exc:  # noqa: BLE001 - declared in the answer, never fatal to it
        # "No similar entities" would be a claim about the project; what is known is that the
        # search did not answer (ADR-204).
        logger.warning("Similar-name search failed for %s", fqn, exc_info=True)
        return "\n".join([
            f"<error>Entity not found: {xml_text(fqn)}.",
            *fmt_degraded({"degraded": [degraded_marker("similar_entities", fqn, exc)]}),
            "Similar names could not be searched — use search_code to browse.</error>",
        ])

    if not items:
        return (
            f"<error>Entity not found: {xml_text(fqn)}. "
            "No similar entities found. Use search_code to browse.</error>"
        )

    lines = [f"<error>Entity not found: {xml_text(fqn)}. Similar entities:"]
    for item in items:
        item_fqn = xml_attr(item.get("fqn", ""))
        item_name = xml_attr(item.get("name", ""))
        item_type = xml_attr(item.get("type", ""))
        lines.append(f'  <suggestion fqn="{item_fqn}" name="{item_name}" type="{item_type}" />')
    lines.append("</error>")
    return "\n".join(lines)


@mcp.tool()
async def get_dependency_graph(
    project: str | None = None,
    level: Literal["package", "module", "class", "function"] = "module",
    depth: int = 2,
    start_fqn: str | None = None,
    include_tests: bool = False,
) -> str:
    """Call to see project structure at package/module/class granularity — INSTEAD of walking directories. Returns nodes
    and typed edges (test fixtures excluded unless include_tests=True).

    At class and function level the edges include calls, and `<call_coverage>` says per language
    what a missing call edge means: "exact" draws an edge only where the language names one function
    (a missing edge is not a missing call), "heuristic" guesses by name, "not_built" has none.

    Args:
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
        level: Granularity: packages (DEPENDS_ON), modules (IMPORTS), classes (IMPORTS, CALLS,
            INHERITS) or functions (CALLS).
        depth: Traversal depth (1-5)
        start_fqn: Optional FQN to start from (subgraph). If omitted, returns full graph.
        include_tests: Include test packages/modules (excluded by default to reduce noise)
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.get_project_graph(
        project_id, level=level, depth=depth, start_fqn=start_fqn,
        include_tests=include_tests,
    )
    return format_graph(result, level=level, depth=depth, exclude_tests=not include_tests)


@mcp.tool()
async def find_usages(
    fqn: str,
    project: str | None = None,
    limit: int = 50,
    include_tests: bool = False,
) -> str:
    """Call BEFORE renaming, changing a signature, or deleting an entity — INSTEAD of grep — to find real referencers.
    Returns importers/callers/inheritors with locations. Callers are CALLS edges, and `<call_coverage>`
    says whether the target's language has them: where it says not_built, no caller listed is not
    "unused".

    Response size: the page holds up to `limit` usage rows; `total` counts all matching rows and
    `hidden_test_usages` counts rows excluded by the test filter.

    Args:
        fqn: Fully qualified name of the entity to find usages for
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
        limit: Maximum number of results (default 50)
        include_tests: Include test code in results (excluded by default to reduce noise)
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.find_usages(project_id, fqn, limit=limit, exclude_tests=not include_tests)
    return format_usages(data)


@mcp.tool()
async def find_path(
    from_fqn: str,
    to_fqn: str,
    project: str | None = None,
    max_depth: int = 8,
    rels: str | list[str] | None = None,
) -> str:
    """Call to trace a directed dependency or call chain from the source to the target.
    Test entities appear only as explicitly requested endpoints. Each edge on the
    path is tagged with its provenance ([EXTRACTED] = from source, [INFERRED] =
    heuristic) so you know which links are ground truth. `<call_coverage>` says, for both ends,
    whether that language has call edges at all.

        Response size: `max_depth` bounds the path length and a path element is an FQN, so
        the answer grows with depth, not with the project (audit AF-107).

    Args:
        from_fqn: FQN of the source entity (partial names are resolved).
        to_fqn: FQN of the target entity.
        project: Project UUID or name. Omit to see available projects.
        max_depth: Maximum path length to search (1-15, default 8).
        rels: Relationship types to traverse — list, JSON string, or comma-separated,
            e.g. ["CALLS", "IMPORTS"] or "CALLS,IMPORTS" (default: all —
            DEPENDS_ON, IMPORTS, CALLS, USES_TYPE, INHERITS, IMPLEMENTS,
            CONTAINS, DEFINES).
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.find_path(
        project_id, from_fqn, to_fqn, max_depth=max_depth,
        rels=",".join(to_list(rels, if_omitted=FILTER_NOT_APPLIED)) or None,
    )
    return format_path(data)
