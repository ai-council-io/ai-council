"""What a store by title owes its writer when it did not update the entry the writer meant.

`store_knowledge` always asks graph-service for an update by title. Two answers mean that the
update did NOT happen and a separate entry was written instead, and each is said in the receipt:
the same-titled entry belongs to another source (AF-147, `upsert_refused`), or it lives on a branch
the writer's line does not see (BR-1.3, `upsert_unseen`). Moved out of `knowledge_tool` whole
(size ratchet).
"""

from __future__ import annotations

from typing import Any

from mcp_server.xml_text import xml_attr


def upsert_notices(result: dict[str, Any]) -> list[str]:
    """Every reason this write's update by title became a new entry — none for an ordinary write."""
    return [*_upsert_refusal_notice(result), *_unseen_namesake_notice(result)]


def _upsert_refusal_notice(result: dict[str, Any]) -> list[str]:
    """Say that the idempotent write asked for did not happen, and why (AF-147).

    ``store_knowledge`` always asks for upsert-by-title, so a caller re-storing a note
    reasonably believes it updated the one it meant. When a same-titled entry belongs to
    a different source the server creates a separate entry instead — correct, and
    invisible unless said out loud. The silent version of this is how one ticket's
    distilled note replaced another's and nobody found out until the knowledge was
    asked for and was not there.
    """
    refusal = result.get("upsert_refused")
    if not isinstance(refusal, dict):
        return []
    return [
        f'  <upsert_refused held_by="{xml_attr(refusal.get("held_by", ""))}" '
        f'wrote="{xml_attr(refusal.get("wrote", ""))}">'
        f"An entry with this exact title already exists and belongs to a different "
        f"source, so it was NOT updated — a separate entry was created. If you meant "
        f"to update that one, read it first and write through its own source."
        f"</upsert_refused>",
    ]


def _unseen_namesake_notice(result: dict[str, Any]) -> list[str]:
    """Say that a same-titled entry on a branch the writer does not see was left alone (BR-1.3).

    ``store_knowledge`` asks for an update by title. When the only entry with this title lives on a
    line the writer's branch cannot read, the server writes a new entry on the writer's branch
    instead of rewriting that one — and the writer, who asked for an update, has to be told.
    """
    unseen = result.get("upsert_unseen")
    if not isinstance(unseen, dict):
        return []
    lines: list[str] = []
    for entry in unseen.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        branches = ", ".join(str(b) for b in entry.get("branches") or []) or "no branch"
        lines.append(
            f'  <namesake_not_seen fqn="{xml_attr(str(entry.get("fqn", "")))}" '
            f'branches="{xml_attr(branches)}">'
            "An entry with this exact title lives on a branch your line does not see, so it was "
            "NOT updated — this write made a new entry on your branch. To change that one, work "
            "from a tree on its branch, or move it onto yours with "
            "update_knowledge(move_to_current_branch=True)."
            "</namesake_not_seen>",
        )
    return lines
