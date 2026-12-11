"""MCP tool — import a canonical-JSON knowledge bundle (T12.2.d, P12.2; dispatched since ADR-215).

Counterpart to ``export_project_knowledge`` (T12.1). Accepts the bundle as a UTF-8 text string (the
assistant either has it in context from a prior export call or the developer pasted it in) and
forwards it to the api-gateway, which answers with the RUN rag-service started. The tool then reads
the run back until it is done, or until one tool call's allowance runs out
(`mcp_collect_ceiling_seconds`): an import grows with the bundle and has no ceiling of its own, so a
large one is collected by a second identical call, which re-attaches to the same run.

What it does NOT do: decide that an import failed. A run still going at the ceiling is reported as
still going; FAILED and UNDETERMINED come from rag-service with their cause.

Why text input (not file path): the MCP tool surface is text-in / text-out. Bundles are JSON, which
is naturally text; converting to UTF-8 bytes happens at the gateway client boundary.
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.rag.v1 import KnowledgeImportRunState
from ai_council_shared.agent_budgets import mcp_collect_ceiling_seconds

from mcp_server.client import get_client, resolve_project
from mcp_server.run_collect import collect_run
from mcp_server.server import mcp
from mcp_server.xml_text import xml_attr, xml_text

logger = logging.getLogger(__name__)

#: The state names as the gateway renders them — `member.name` of the proto enum, so a rename there
#: reaches this module instead of silently making every comparison below false.
_RUNNING = str(KnowledgeImportRunState.RUNNING.name)
_COMPLETED = str(KnowledgeImportRunState.COMPLETED.name)
_UNKNOWN = str(KnowledgeImportRunState.UNKNOWN.name)

#: Every field of the import's result, line by line, in the words the wire uses. A field rag-service
#: adds and this table does not name is still printed, on the last line, so nothing is dropped.
_RESULT_LINES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("conventions", (
        "imported_conventions", "renamed_conventions", "unchanged_conventions",
        "adopted_conventions", "relinked_conventions", "convention_links",
    )),
    ("knowledge", (
        "imported_knowledge", "renamed_knowledge", "unchanged_knowledge", "adopted_knowledge",
        "relinked_knowledge", "knowledge_links", "knowledge_cited_links", "indexed_knowledge",
        "index_failures",
    )),
    ("binding", ("link_failures",)),
    ("authors", ("placeholder_users_created", "missing_authors")),
    ("repositories", ("repositories_named", "repository_renames", "unmapped_repositories")),
    ("references", ("references_rewritten", "references_kept_both", "references_left_on_unmapped")),
    ("revisions", ("revisions_written", "revisions_not_replayed", "revisions_unplaced")),
)


@mcp.tool()
async def import_project_knowledge(project: str, bundle: str) -> str:
    """Call when the user provides a knowledge bundle to restore or copy into this project. Imports a canonical
    bundle (knowledge + conventions) and waits for the import to finish, or answers that it is still running.

    The import runs in the background: this call starts it and reads it back. A bundle too large to
    finish inside one call is reported as still running with how far it has got; call again with the
    SAME bundle and it re-attaches to the same import instead of starting a second one. If the answer
    says there is no record of the run (the service restarted, or it ended over an hour ago), the same
    call imports again, and entries already written come back as `unchanged_*`.

    Identity is (source FQN, body hash), so re-import is idempotent and cheap: an entry already present
    with the same body is `unchanged_*` and nothing is written for it. An entry whose body changed is
    updated in place. An existing same-body entry (same name, or a knowledge twin under another UUID) is
    adopted, `adopted_*`. Only a same-name entry whose body DIFFERS lands at a `-imported-<hash8>` FQN
    (`renamed_*`). Each entry is checked against this project's code as it is written: `relinked_*`
    counts the entries checked (one that matched nothing too), `*_links` the edges. References to code
    are read in this project's repository names: `repository_renames` says which were renamed,
    `unmapped_repositories` which could not be matched (their references are left as they are).

    Errors: 400 — the bundle does not parse (the parser's reason code, e.g. `UnsupportedFormatVersion`);
    404 — project not found or not yours; 413 — bundle over the size cap; 503 — a service is down.

    Args:
        project: Project name or UUID — the target of the import.
        bundle: The bundle as a JSON string, exactly as ``export_project_knowledge`` produced it —
            ``format_version``, ``source``, ``authors``, ``conventions``, ``knowledge_entries``
            (``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a``).
    """
    project_id = await resolve_project(project)
    client = get_client()
    # Raw bytes on the wire — no JSON re-serialisation that would lose the byte-deterministic
    # ordering the format mandates.
    started = await client.import_project_knowledge(project_id, bundle.encode("utf-8"))
    run_id = str(started.get("run_id") or "")
    run = started
    if run_id and str(started.get("state") or "") == _RUNNING:
        run = await collect_run(
            lambda: client.get_knowledge_import_run(project_id, run_id),
            running=_RUNNING,
            ceiling_seconds=mcp_collect_ceiling_seconds(),
        )
    return render_import_run(run)


def render_import_run(run: dict[str, Any]) -> str:
    """One run as the agent reads it — its state first, then what it did or what stopped it."""
    state = str(run.get("state") or "")
    head = (
        f'<import_run state="{xml_attr(state)}" run_id="{xml_attr(run.get("run_id", ""))}" '
        f'entries="{xml_attr(run.get("entries_done", 0))}/{xml_attr(run.get("entries_total", 0))}" '
        f'phase="{xml_attr(run.get("phase", ""))}">'
    )
    if state == _COMPLETED:
        body = _render_result(run.get("result") or {})
    elif state == _RUNNING:
        body = [
            "  STILL RUNNING: this call's wait ran out before the import finished. Nothing is lost —",
            "  call import_project_knowledge again with the SAME bundle to re-attach and keep reading.",
        ]
    elif state == _UNKNOWN:
        body = [
            "  NO RECORD of this import: knowledge-import runs live in rag-service's memory, so a",
            "  restart (or an hour past the end) forgets them. Call again with the same bundle —",
            "  entries already written come back unchanged, the rest are imported.",
        ]
    else:
        body = [
            f"  The import did not complete ({xml_text(state)}).",
            f"  cause: {xml_text(run.get('failure_reason') or 'no reason given')}",
            "  Entries written before it stopped are written and bound; calling again with the same",
            "  bundle finishes the rest.",
        ]
    return "\n".join([head, *body, "</import_run>"])


def _render_result(result: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    named: set[str] = set()
    for label, keys in _RESULT_LINES:
        named.update(keys)
        lines.append(f"  {label}: " + " ".join(_pair(key, result.get(key)) for key in keys))
    rest = sorted(set(result) - named)
    if rest:
        lines.append("  other: " + " ".join(_pair(key, result.get(key)) for key in rest))
    return lines


def _pair(key: str, value: object) -> str:
    """One `key=value` of the result as element text — a key rag-service adds is its text, too."""
    return f"{xml_text(key)}={_value(value)}"


def _value(value: object) -> str:
    """A result value as element text: what came off the wire escaped, this renderer's separators
    (`,` and `->`) left readable — a bare `>` is legal in element text."""
    if isinstance(value, dict):
        return ",".join(f"{xml_text(k)}->{xml_text(v)}" for k, v in sorted(value.items())) or "none"
    if isinstance(value, list):
        return ",".join(xml_text(v) for v in value) or "none"
    if isinstance(value, bool):
        return "true" if value else "false"
    return xml_text(0 if value is None else value)
