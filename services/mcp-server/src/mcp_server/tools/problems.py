"""Unified problem MCP tools (source-first, ADR-040).

Native AI Council smells and external findings (SonarQube, …) are presented as
ONE problem set — the source is metadata, not a separate category. List the kinds
of problems, then drill into the problems of a kind.
"""

from __future__ import annotations

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.tools.branch_anchors import read_branch
from mcp_server.tools.formatters import (
    format_problem_kinds,
    format_problems,
    format_riskiest_problems,
)


@mcp.tool()
async def list_problem_kinds(project: str | None = None) -> str:
    """Call FIRST when hunting for issues — shows problem categories across ALL sources (native smells + external
    scanners)
    with counts. Then drill in with get_problems_of_kind.

    Native AI Council smells (god_class, long_method, …) and external findings
    (e.g. SonarQube rules like python:S2068, python:S3776) appear in ONE ranked
    list — critical/high first. The ``source`` is shown as metadata, not as a
    separate section. Each kind carries its severity breakdown. Use
    ``get_problems_of_kind`` to see the individual problems of a kind.

    Args:
        project: Project UUID or name. Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.get_problem_kinds(
        project_id,
        branch=(await read_branch(client, project_id)) or None,
    )
    return format_problem_kinds(data)


@mcp.tool()
async def get_problems_of_kind(
    kind: str, project: str | None = None, offset: int = 0, limit: int = 50,
) -> str:
    """Call after list_problem_kinds to enumerate one kind's individual findings (file:line, severity, message).

    Unified across sources — ``kind`` is any value from ``list_problem_kinds``: a
    native smell type (e.g. ``god_class``) or an external rule id (e.g.
    ``python:S2068``). Each problem reports its source, severity, location and
    message, most severe first, then by blast radius.

    The answer is one page: ``total`` is every problem of the kind, ``shown`` the rows on
    this page. When more remain, ``<more next_offset=…>`` names the offset to call with next.

        Response size: one page. At most ``limit`` rows (graph-service holds a page to 500),
        and only as many as fit the response budget; rows the budget cut are counted in
        ``budget_omitted`` and start the next page, so none is skipped.

    Args:
        kind: The problem kind (a smell_type or a rule_id).
        project: Project UUID or name. Omit to see available projects.
        offset: How many problems of the kind to skip, in the order above. 0 = from the top.
        limit: The most problems to return on this page.
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.get_problems_by_kind(
        project_id, kind,
        branch=(await read_branch(client, project_id)) or None,
        page=(offset, limit),
    )
    return format_problems(data)


@mcp.tool()
async def get_riskiest_problems(
    limit: int = 15, project: str | None = None,
) -> str:
    """Call BEFORE planning a refactor to see which problem areas are most dangerous to touch (severity weighted by
    coupling). Returns a ranked list across ALL sources.

    Use this to answer "what is the most dangerous thing to refactor?". Returns
    distinct refactor TARGETS (hotspot files), worst-first, scored by
    ``risk = blast-radius x total-severity-of-the-file's-problems``. Blast-radius is
    the number of packages that depend on the file's package, up to three hops away;
    a test file's is 0, since nothing depends on a test — so a file of complex code
    in a widely-depended-on core package outranks a critical
    but isolated finding (e.g. a one-line hardcoded-secret fix in a leaf service,
    which is a quick fix, not a dangerous refactor). Returning targets (not raw
    problem rows) keeps one hotspot from crowding out the next.

    Native AI Council smells and external findings (SonarQube, …) are ranked
    together; ``source`` is metadata. Each target reports its rank, risk score,
    blast-radius, problem count, severity breakdown, file path, and its top
    problems inline — then drill in with ``brief_me_on`` / ``explore_entity`` /
    ``find_usages`` / ``get_problems_of_kind`` to plan a safe refactor.

        Response size: one page. Every target is named, riskiest first, and problems are shown
        in the same order until the page is full; a target that lost rows to the page says how
        many with `budget_omitted`, and `problems` stays its real count (audit AF-107).

    Args:
        limit: Maximum number of target files to return (1-100, default 15).
        project: Project UUID or name. Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.get_riskiest_problems(
        project_id, limit,
        branch=(await read_branch(client, project_id)) or None,
    )
    return format_riskiest_problems(data)
