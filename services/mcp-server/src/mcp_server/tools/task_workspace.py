"""Task workspace MCP tools — get_task_diff, brief_me_on_diff, check_diff_conventions.

These three tools give an AI agent running inside a workspace task
the same diff intelligence the UI gets via T-WD-008: the raw diff
itself, a chained briefing over each affected FQN, and a convention
check covering both proven and provisional bindings.

All three back onto api-gateway's ``/tasks/{id}/diff`` and
``/tasks/{id}/diff/enrichment`` endpoints (T-WD-007), which forward
to ``task-workspace-service`` (ADR-034).  Per
``no-smart-api-gateway``, no business logic lives here — formatting
+ chaining only.

When called from a workspace runner, ``task_id`` is auto-resolved
from ``AI_COUNCIL_DEFAULT_TASK`` env var so the agent doesn't have
to know its own task id.  Explicit arg overrides.
"""
from __future__ import annotations

from typing import Any

from mcp_server.client import get_client, resolve_project, resolve_task
from mcp_server.server import mcp
from mcp_server.tools.formatters import assembled_badge, fmt_degraded
from mcp_server.xml_text import xml_attr, xml_text

# ---------------------------------------------------------------------------
# Formatters — match the existing enforcement.py XML idiom
# ---------------------------------------------------------------------------


def _fmt_diff(data: dict[str, Any]) -> str:
    """Format ``GetTaskDiff`` response as compact XML.

    The raw diff body can be large; we surface it once at the bottom
    and emit a per-file summary first so the model sees the «what
    files changed» answer without having to scan the patch.
    """
    head = data.get("head_sha", "")
    wt = data.get("working_tree_hash", "")
    base = data.get("base_commit", "")
    not_modified = bool(data.get("not_modified", False))
    files = data.get("files") or []

    lines: list[str] = [
        f'<task_diff head_sha="{xml_attr(head)}" '
        f'working_tree_hash="{xml_attr(wt)}" '
        f'base_commit="{xml_attr(base)}" '
        f'files_changed="{int(data.get("files_changed", 0))}" '
        f'lines_added="{int(data.get("lines_added", 0))}" '
        f'lines_removed="{int(data.get("lines_removed", 0))}" '
        f'not_modified="{str(not_modified).lower()}">'
    ]
    for f in files:
        lines.append(
            f'  <file path="{xml_attr(str(f.get("path", "")))}" '
            f'change_type="{xml_attr(str(f.get("change_type", "")))}" '
            f'lines_added="{int(f.get("lines_added", 0))}" '
            f'lines_removed="{int(f.get("lines_removed", 0))}" '
            f'is_untracked="{str(bool(f.get("is_untracked"))).lower()}" />'
        )
    raw = data.get("raw_diff") or ""
    if raw and not not_modified:
        # Embed the diff inside CDATA-equivalent: escape `<`/`>` so the
        # outer XML parses cleanly even with HTML inside the patch.
        lines.append("  <raw_diff>")
        lines.append(xml_text(raw))
        lines.append("  </raw_diff>")
    lines.append("</task_diff>")
    return "\n".join(lines)


def _fmt_brief_me_on_diff(
    *,
    task_id: str,
    head_sha: str,
    working_tree_hash: str,
    fqn_briefs: list[tuple[str, dict[str, Any]]],
    unreachable: list[dict[str, str]] | None = None,
) -> str:
    """Format the chained brief output as one XML envelope.

    ``fqn_briefs`` is the full ordered list of (fqn, brief_payload)
    pairs the chain produced — the chip per file is collapsed into
    one block per unique FQN so the model doesn't see the same
    convention three times for three files.

    Declared degradation rides along (AM-1.6.b-1). Each brief in the
    chain can be incomplete, and a chained tool that drops the banner
    turns N partial answers into one answer that looks whole. Markers
    are merged across FQNs and deduped, because one unreachable
    graph-service produces the same marker on every FQN in the chain.
    """
    degraded: list[dict[str, str]] = list(unreachable or [])
    seen_markers: set[tuple[str, str]] = {
        (d.get("kind", ""), d.get("target", "")) for d in degraded
    }
    for _fqn, brief in fqn_briefs:
        for marker in brief.get("degraded") or []:
            if not isinstance(marker, dict):
                continue
            key = (str(marker.get("kind", "")), str(marker.get("target", "")))
            if key in seen_markers:
                continue
            seen_markers.add(key)
            degraded.append(marker)

    lines: list[str] = [
        f'<diff_brief task_id="{xml_attr(task_id)}" '
        f'head_sha="{xml_attr(head_sha)}" '
        f'working_tree_hash="{xml_attr(working_tree_hash)}" '
        f'fqn_count="{len(fqn_briefs)}">',
    ]
    lines.extend(fmt_degraded({"degraded": degraded}))
    for fqn, brief in fqn_briefs:
        target_type = xml_attr(str(brief.get("target_type", "")))
        lines.append(f'  <fqn target="{xml_attr(fqn)}" type="{target_type}">')
        summary = brief.get("summary", "")
        if summary:
            lines.append(f"    <summary>{xml_text(str(summary))}</summary>")
        for c in brief.get("conventions", []):
            lines.append(
                f'    <convention severity="{xml_attr(str(c.get("severity", "")))}" '
                f'name="{xml_attr(str(c.get("name", "")))}">'
                f'{xml_text(str(c.get("description", "")))}</convention>'
            )
        for k in brief.get("knowledge", []):
            content = str(k.get("content", ""))[:200]
            lines.append(
                f'    <knowledge type="{xml_attr(str(k.get("type", "")))}" '
                f'title="{xml_attr(str(k.get("title", "")))}'
                f'{assembled_badge(k)}">'
                f'{xml_text(content)}</knowledge>'
            )
        for d in brief.get("dependencies", []):
            lines.append(
                f'    <dependency fqn="{xml_attr(str(d.get("fqn", "")))}" '
                f'relationship="{xml_attr(str(d.get("relationship", "")))}" />'
            )
        lines.append("  </fqn>")
    lines.append("</diff_brief>")
    return "\n".join(lines)


def _fmt_check_diff_conventions(
    *,
    task_id: str,
    head_sha: str,
    working_tree_hash: str,
    file_to_fqn: list[dict[str, Any]],
    applicable_conventions: list[dict[str, Any]],
    smells_delta: list[dict[str, Any]] | None = None,
    impact_summary: dict[str, Any] | None = None,
    degraded: list[dict[str, str]] | None = None,
) -> str:
    """Format the convention check as XML.

    Per-file blocks list bound + provisional FQNs alongside the
    conventions that fire on each.  An aggregate block at the top
    surfaces the unique convention list with severity + provisional
    flag so the model can scan «what must I not violate» without
    walking every file.

    Three blocks joined it in AF-75, and they answer the rest of the question the tool
    is called with. `<degraded>` says the check is INCOMPLETE — an empty rule list
    beside a `diff_truncated` marker covers fewer files than the caller changed.
    `<smell>` and `<impact>` were computed by the backend from the day v2 shipped and
    declared by nobody between there and here, so they reached no reader at all;
    "what is already wrong with what you touched" and "how far it reaches" belong in
    the same answer as "what must you not violate".
    """
    lines: list[str] = [
        f'<diff_convention_check task_id="{xml_attr(task_id)}" '
        f'head_sha="{xml_attr(head_sha)}" '
        f'working_tree_hash="{xml_attr(working_tree_hash)}">',
    ]
    lines.extend(fmt_degraded({"degraded": degraded or []}))
    # Aggregate convention list — collapsed by convention_fqn.
    for conv in applicable_conventions:
        provisional = bool(conv.get("any_provisional"))
        lines.append(
            f'  <convention severity="{xml_attr(str(conv.get("severity", "")))}" '
            f'name="{xml_attr(str(conv.get("name", "")))}" '
            f'provisional="{str(provisional).lower()}" '
            f'file_count="{len(conv.get("files") or [])}">'
            f'{xml_text(str(conv.get("description", "")))}'
            "</convention>"
        )
    # Per-file blocks for path-level discovery.
    by_path = {b["path"]: b for b in file_to_fqn}
    convs_by_path: dict[str, list[dict[str, Any]]] = {}
    for conv in applicable_conventions:
        for path in conv.get("files") or []:
            convs_by_path.setdefault(path, []).append(conv)
    for path, binding in by_path.items():
        provisional = bool(binding.get("provisional"))
        lines.append(
            f'  <file path="{xml_attr(path)}" '
            f'provisional="{str(provisional).lower()}">'
        )
        for fqn in binding.get("fqns") or []:
            lines.append(f'    <fqn>{xml_text(str(fqn))}</fqn>')
        for conv in convs_by_path.get(path, []):
            lines.append(
                f'    <applies severity="{xml_attr(str(conv.get("severity", "")))}" '
                f'name="{xml_attr(str(conv.get("name", "")))}" />'
            )
        lines.append("  </file>")
    for smell in smells_delta or []:
        lines.append(
            f'  <smell type="{xml_attr(str(smell.get("smell_type", "")))}" '
            f'severity="{xml_attr(str(smell.get("severity", "")))}" '
            f'file="{xml_attr(str(smell.get("file_path", "")))}" '
            f'fqn="{xml_attr(str(smell.get("entity_fqn", "")))}">'
            f'{xml_text(str(smell.get("description", "")))}</smell>'
        )
    impact = impact_summary or {}
    if impact.get("affected_entities_count"):
        lines.append(
            f'  <impact entities="{int(impact.get("affected_entities_count", 0))}" '
            f'dependents="{int(impact.get("total_dependent_count", 0))}" '
            f'max_transitive="{int(impact.get("max_transitive_dependents", 0))}" />'
        )
    lines.append("</diff_convention_check>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------


@mcp.tool()
async def get_task_diff(
    task_id: str | None = None,
    project: str | None = None,
    include_untracked: bool = True,
    base_commit: str = "",
) -> str:
    """Call in a workspace task to see the current working-tree diff BEFORE reviewing, continuing, or committing work.

    Returns the unified diff plus per-file summary (path + change
    type + +/- counts + untracked flag) and the diff identity
    (head_sha + working_tree_hash) so a follow-up call from the
    same agent session can use the etag to avoid re-shipping the
    body.

    Args:
        task_id: Workspace task UUID.  Omit to use
            ``AI_COUNCIL_DEFAULT_TASK`` (set by the runner).
        project: Project UUID or name.  Currently unused at this
            layer (the gateway derives it from the task row); kept
            for symmetry with other workspace MCP tools and future
            cross-project extensions.
        include_untracked: Append untracked files as synthetic
            ``new file`` diffs.  Defaults true.
        base_commit: Override the diff anchor.  Empty falls back to
            ``task.base_commit``.
    """
    resolved_task = resolve_task(task_id)
    # ``project`` is accepted for API symmetry but not yet load-bearing
    # at the gateway layer; resolving it surfaces good error messages
    # when the agent sets a wrong DEFAULT_PROJECT in env.
    if project is not None:
        await resolve_project(project)
    client = get_client()
    data = await client.get_task_diff(
        resolved_task,
        include_untracked=include_untracked,
        base_commit=base_commit,
    )
    return _fmt_diff(data)


@mcp.tool()
async def brief_me_on_diff(
    task_id: str | None = None,
    project: str | None = None,
) -> str:
    """Call BEFORE reviewing or continuing a workspace task — briefs you on every entity the current diff touches
    (knowledge, conventions, dependents).

    Chains :func:`brief_me_on` over the unique FQNs surfaced by the
    diff enrichment.  The chain dedupes — a class that appears in
    three changed files briefs once.  Provisional FQNs (synthesised
    from the path of an untracked file) are included so a brand-new
    module is contextualised the same way an edited tracked module
    would be.

    Args:
        task_id: Workspace task UUID.  Omit to use
            ``AI_COUNCIL_DEFAULT_TASK``.
        project: Project UUID or name.  Required when calling
            ``brief_me_on`` on each FQN (the gateway endpoint expects
            it).  Omit to use ``AI_COUNCIL_DEFAULT_PROJECT``.
    """
    resolved_task = resolve_task(task_id)
    project_id = await resolve_project(project)
    client = get_client()
    enrichment = await client.get_task_diff_enrichment(resolved_task)
    fqns: list[str] = []
    seen: set[str] = set()
    for binding in enrichment.get("file_to_fqn") or []:
        for fqn in binding.get("fqns") or []:
            if fqn and fqn not in seen:
                seen.add(fqn)
                fqns.append(fqn)
    fqn_briefs: list[tuple[str, dict[str, Any]]] = []
    unreachable: list[dict[str, str]] = []
    for fqn in fqns:
        try:
            brief = await client.brief_me_on(project_id, fqn)
        except Exception as exc:  # noqa: BLE001 — chain is best-effort, one missing brief shouldn't sink the rest
            # Best-effort, but not silent: a dropped FQN used to vanish from the
            # envelope entirely, so a file whose brief failed read exactly like a file
            # with no rules and no knowledge attached to it.
            detail = " ".join(str(exc).split())[:200] or exc.__class__.__name__
            unreachable.append({"kind": "brief", "target": fqn, "detail": detail})
            continue
        fqn_briefs.append((fqn, brief))
    return _fmt_brief_me_on_diff(
        task_id=resolved_task,
        head_sha=str(enrichment.get("head_sha", "")),
        working_tree_hash=str(enrichment.get("working_tree_hash", "")),
        fqn_briefs=fqn_briefs,
        unreachable=unreachable,
    )


@mcp.tool()
async def check_diff_conventions(
    task_id: str | None = None,
    project: str | None = None,
) -> str:
    """Call BEFORE committing a workspace task — surfaces every convention the current diff must follow or violates.

    Reuses the gateway's ``/diff/enrichment`` two-phase output —
    no extra Council-side computation, no separate
    ``check_conventions_before_editing`` round-trip.  Aggregates
    conventions by ``convention_fqn`` (deduped) AND lists per-file
    bindings so the model can answer both «what must I not violate»
    and «which files trigger this rule».

    Provisional bindings (path-heuristic matches against untracked /
    not-yet-ingested files) are flagged so the model treats them as
    «anticipated, not proven» rather than «certain violation».

    Args:
        task_id: Workspace task UUID.  Omit to use
            ``AI_COUNCIL_DEFAULT_TASK``.
        project: Project UUID or name.  Currently unused at this
            layer; kept for symmetry.
    """
    resolved_task = resolve_task(task_id)
    if project is not None:
        await resolve_project(project)
    client = get_client()
    data = await client.get_task_diff_enrichment(resolved_task)
    return _fmt_check_diff_conventions(
        task_id=resolved_task,
        head_sha=str(data.get("head_sha", "")),
        working_tree_hash=str(data.get("working_tree_hash", "")),
        file_to_fqn=list(data.get("file_to_fqn") or []),
        applicable_conventions=list(data.get("applicable_conventions") or []),
        smells_delta=list(data.get("smells_delta") or []),
        impact_summary=dict(data.get("impact_summary") or {}),
        degraded=list(data.get("degraded") or []),
    )


# ---------------------------------------------------------------------------
# Task-local analysis (T11.5.c.3.c) — pre-merge quality check
# ---------------------------------------------------------------------------


def _fmt_smell(smell: dict[str, Any]) -> str:
    return (
        f'    <smell type="{xml_attr(str(smell.get("smell_type", "")))}" '
        f'severity="{xml_attr(str(smell.get("severity", "")))}" '
        f'entity_fqn="{xml_attr(str(smell.get("entity_fqn", "")))}" '
        f'file_path="{xml_attr(str(smell.get("file_path", "")))}" />'
    )


def _fmt_task_analysis_report(task_id: str, data: dict[str, Any]) -> str:
    """Format the GET /analysis payload as compact XML.

    Leads with the before/after smell delta (the actionable answer:
    "did my work introduce or resolve smells vs main?"), then the
    provenance (head_sha + timestamps). The full absolute report JSON
    is summarised, not dumped — the delta is what the agent acts on.
    """
    if data.get("status") == "not_found":
        return (
            f'<task_analysis task_id="{xml_attr(task_id)}" status="not_found">'
            "No analysis report yet — call run_task_analysis first, then poll "
            "this tool once the workflow completes."
            "</task_analysis>"
        )
    delta = data.get("delta") or {}
    available = bool(delta.get("delta_available"))
    added = list(delta.get("added") or [])
    resolved = list(delta.get("resolved") or [])
    lines = [
        f'<task_analysis task_id="{xml_attr(task_id)}" '
        f'head_sha="{xml_attr(str(data.get("head_sha", "")))}" '
        f'generated_at="{xml_attr(str(data.get("generated_at", "")))}" '
        f'computed_at="{xml_attr(str(data.get("computed_at", "")))}">',
        f'  <delta available="{str(available).lower()}" '
        f'introduced="{len(added)}" resolved="{len(resolved)}" '
        f'unchanged="{int(delta.get("unchanged_count", 0))}" '
        f'main_total="{int(delta.get("main_smell_count", 0))}" '
        f'task_total="{int(delta.get("task_smell_count", 0))}">',
    ]
    if not available:
        lines.append(
            "    <note>Delta unavailable — the main-branch baseline could not "
            "be read, so introduced/resolved cannot be trusted.</note>",
        )
    if added:
        lines.append("    <introduced>")
        lines.extend(f"  {_fmt_smell(s)}" for s in added)
        lines.append("    </introduced>")
    if resolved:
        lines.append("    <resolved>")
        lines.extend(f"  {_fmt_smell(s)}" for s in resolved)
        lines.append("    </resolved>")
    lines.append("  </delta>")
    summary = (data.get("report") or {}).get("summary")
    if isinstance(summary, dict) and summary:
        pairs = " ".join(
            f'{xml_text(str(k))}="{xml_attr(str(v))}"' for k, v in summary.items()
        )
        lines.append(f"  <report_summary {pairs} />")
    lines.append("</task_analysis>")
    return "\n".join(lines)


@mcp.tool()
async def run_task_analysis(
    task_id: str | None = None,
    project: str | None = None,
) -> str:
    """Call BEFORE opening an MR to run a task-local pre-merge quality analysis. Returns a reference; read results with
    get_task_analysis_report.

    Runs the full L1-L10 pipeline on the task's working tree (Council-side,
    ADR-027 option C) and computes the real before/after smell delta vs the
    project's main branch. Fire-and-forget: returns the Temporal workflow id
    immediately; the analysis takes minutes. Poll ``get_task_analysis_report``
    afterwards to read the result.

    Use this before committing/pushing to check whether your changes introduced
    or resolved code smells relative to main.

    Args:
        task_id: Workspace task UUID. Omit to use ``AI_COUNCIL_DEFAULT_TASK``
            (set by the runner) so an in-task agent needn't know its own id.
        project: Project UUID or name. Currently unused at this layer (the
            gateway derives it from the task row); kept for symmetry.
    """
    resolved_task = resolve_task(task_id)
    if project is not None:
        await resolve_project(project)
    client = get_client()
    data = await client.run_task_analysis(resolved_task)
    workflow_id = xml_text(str(data.get("workflow_id", "")))
    return (
        f'<task_analysis_started task_id="{xml_attr(resolved_task)}" '
        f'workflow_id="{xml_attr(workflow_id)}">'
        "Analysis started. Poll get_task_analysis_report to read the delta "
        "once the workflow completes (typically a few minutes)."
        "</task_analysis_started>"
    )


@mcp.tool()
async def get_task_analysis_report(
    task_id: str | None = None,
    project: str | None = None,
) -> str:
    """Call after run_task_analysis to read the latest pre-merge findings for the task.

    Returns the before/after smell delta vs main (introduced / resolved /
    unchanged counts plus the specific smells) and a summary of the absolute
    report. If no analysis has run yet, says so — call ``run_task_analysis``
    first, then poll this tool.

    Args:
        task_id: Workspace task UUID. Omit to use ``AI_COUNCIL_DEFAULT_TASK``.
        project: Project UUID or name. Currently unused at this layer; kept
            for symmetry.
    """
    resolved_task = resolve_task(task_id)
    if project is not None:
        await resolve_project(project)
    client = get_client()
    data = await client.get_task_analysis_report(resolved_task)
    return _fmt_task_analysis_report(resolved_task, data)
