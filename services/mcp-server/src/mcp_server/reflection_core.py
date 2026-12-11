"""Reflection rendering core — shared by MCP tools and the HTTP endpoint.

Kept separate from ``mcp_server.tools.reflection`` so the completion-check
HTTP route (used by the deterministic Stop hook, A1) can render the same
checklist without importing the tool module — importing that module
registers the MCP tools as a side effect and is gated by the
``AI_COUNCIL_REFLECTION_TOOLS_ENABLED`` feature flag.
"""
from __future__ import annotations

from typing import Any

from mcp_server.client import get_client
from mcp_server.completion_budget import fit
from mcp_server.hook_delivery.project_rules import version_of
from mcp_server.prompts import get_prompt_factory

# Cap for the problem summary. Convention texts are NEVER capped or
# truncated (delivered in full, each exactly once) — the budget applies to
# the problem summary around them, so a checkpoint stays readable inline
# instead of being dumped to a file by the client.
MAX_SMELLS = 15

_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


async def fetch_context(
    project_id: str,
    *,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch live context from the graph for template rendering.

    Single batch call via ``get_reflection_context`` — no chatty sequential RPCs — and the call
    ASKS for the page this module keeps: the cap below travels with the request, and the edited
    files narrow the problem listing at the server. Measured 2026-10-16 on keycloak, the problem
    listing unbounded: 4.3 MB / 7.3 s for the 15 rows the checkpoint renders. Knowledge entries
    are not fetched: the checklist renders none.

    The total then comes from the listing's envelope rather than from the length of its page
    (`compact_context`), because a page counted by itself says "15 of 15" about a project with
    7 125 problems.
    """
    client = get_client()
    edited_files = [
        str(path) for path in ((extra or {}).get("edited_files") or []) if path
    ]
    ctx = await client.get_reflection_context(
        project_id,
        include_conventions=True,
        include_smells=True,
        edited_files=edited_files,
        smells_limit=MAX_SMELLS,
    )
    if extra:
        ctx.update(extra)
    return compact_context(ctx)


def compact_context(ctx: dict[str, Any]) -> dict[str, Any]:
    """Summarize the context lists in place, and say what each page is a page OF.

    - Problems: the project's total and by-severity counts come from the listing's envelope — a
      page counted by its own length turns 7 125 problems into "15". The rows are the server's
      answer, already narrowed to the edited files when the caller sent them
      (`filtered_to_paths`), kept worst-first and capped at ``MAX_SMELLS``.
    - Conventions are intentionally untouched (full text, each once).

    What this does NOT do any more: filter the problems itself. It used to match each edited path
    as a SUBSTRING of a problem's `file_path`, `entity_fqn` or `description` — the last of which
    matched prose that merely mentioned a path — and it could only do that over every problem in
    the project, which is the 4.3 MB this change stopped fetching. The narrowing belongs where the
    rows are, and `graph_service.domain.quality.get_smells_for_paths` resolves a path through
    `file_scope` on the way (the hook's spelling and the project's differ).

    An envelope with no counts (an older gateway during a rolling restart) leaves the page's own
    length as all there is to say; it is counted, never reported as zero.
    """
    smells = list(ctx.get("smells") or [])
    envelope_total = ctx.pop("smells_envelope_total", None)
    ctx["smells_total"] = (
        int(envelope_total) if isinstance(envelope_total, int | float | str) and str(envelope_total).strip()
        else len(smells)
    )
    envelope_severities = ctx.pop("smells_envelope_by_severity", None)
    by_severity: dict[str, int] = {}
    if isinstance(envelope_severities, dict) and envelope_severities:
        by_severity = {str(sev): int(count) for sev, count in envelope_severities.items()}
    else:
        for s in smells:
            sev = s.get("severity") or "unknown"
            by_severity[sev] = by_severity.get(sev, 0) + 1
    ctx["smells_by_severity"] = ", ".join(
        f"{sev}={count}"
        for sev, count in sorted(
            by_severity.items(),
            key=lambda kv: _SEVERITY_RANK.get(kv[0], 9),
        )
    )

    # Whether these rows are the edited files' problems is the SERVER's answer: it is the party
    # that narrowed them, and a reader told otherwise would take a short list for the whole
    # project's. Absent means not narrowed.
    ctx["smells_filtered_to_edits"] = ctx.pop("smells_envelope_filtered_to_paths", False) is True

    smells.sort(key=lambda s: _SEVERITY_RANK.get(s.get("severity") or "", 9))
    ctx["smells"] = smells[:MAX_SMELLS]
    ctx["smells_in_area"] = ctx["smells"]

    return ctx


async def render_completion_check(
    project_id: str,
    edited_files: list[str] | None = None,
    *,
    window: dict[str, str] | None = None,
    rules_already_delivered: bool = False,
    budget_chars: int | None = None,
) -> str:
    """Render the completion checklist for a project.

    The one renderer of the checklist: the Stop hook reaches it over HTTP
    (`/mcp/hooks/completion-check`) and the ``think_about_whether_you_are_done``
    MCP tool calls it directly, so the two cannot drift. ``budget_chars`` is the
    channel of an agent that cuts a held turn's reason (`completion_budget.fit`).

    Which project rules the reader already holds is the hook's to say, never assumed here:
    ``window`` is the record of what its context window was handed (fqn → version, written by the
    hook once the rulebook or a prompt reached the reader); a rule held at its version is counted
    and not repeated, every other MUST rule is shown. ``rules_already_delivered`` without a
    ``window`` says a rulebook went out but not what it carried (a hook of the previous release, a
    marker restored without its record): then nothing is claimed about which rules arrived. With
    neither, every rule is shown — the safe direction for a caller that knows nothing.
    """
    extra: dict[str, Any] = {}
    if edited_files:
        extra["edited_files"] = edited_files
    extra["rules_already_delivered"] = rules_already_delivered or window is not None
    ctx = await fetch_context(project_id, extra=extra)
    if window is not None:
        ctx.update(_against_the_window(ctx.get("must_conventions") or [], window))
    factory = get_prompt_factory()
    return fit(ctx, lambda c: factory.render("think_about_whether_you_are_done", **c), budget_chars)


def _against_the_window(rules: list[dict[str, Any]], window: dict[str, str]) -> dict[str, Any]:
    """The MUST rules marked by whether the window holds each at its version (the version the
    rules channel records, `project_rules.version_of`), and the project-scope counts the
    checklist states. Counted here, before `completion_budget.fit` drops any rule from the list."""
    marked = [{**c, "in_window": window.get(str(c.get("fqn", ""))) == version_of(c)} for c in rules]
    project = [c for c in marked if c.get("scope") == "project"]
    return {
        "must_conventions": marked,
        "window_record": True,
        "project_must_total": len(project),
        "project_must_in_window": sum(1 for c in project if c["in_window"]),
    }
