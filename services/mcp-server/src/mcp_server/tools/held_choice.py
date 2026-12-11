"""The target of a move `update_knowledge` was asked for: the caller's measured line, or a line chosen for a held entry.

HK-D25, third amendment: an entry held between lines (what its session read lives on branches that do not see each
other) offers those lines, and its agent may choose one. The choice is not a branch the agent states about itself —
ADR-132 still holds — but one of the lines the graph stored on the entry when it was written; graph-service refuses
any other (`MoveKnowledge.chosen_line`). This side only turns the chosen name into the anchors the move writes.

What it does NOT do: judge whether the line was offered (graph-service does, from the entry), or lift a hold any other
way — a measured move of a held entry keeps the hold (its resolution by the system is HK-7.43 part 4d).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from mcp_server.tools.branch_anchors import AnchorResolution, anchors_for_branch, resolve_anchors
from mcp_server.tools.branch_placement import _move_refusal
from mcp_server.xml_text import xml_text

#: `AnchorResolution.derived_source` of a line an agent chose for a held entry.
CHOSEN = "chosen"

_BOTH = (
    "<knowledge_error>choose_line and move_to_current_branch name two targets for one entry; give one of them. "
    "Nothing was changed.</knowledge_error>"
)


async def asked_move(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    *,
    to_current: bool,
    chosen: str,
) -> AnchorResolution | str | None:
    """The move an update asked for — ``None`` for none, the refusal's text when it cannot be made.

    Resolved BEFORE anything is written: a move that cannot be made must not leave the body changed and the branch not.
    """
    if to_current and chosen:
        return _BOTH
    if chosen:
        return await chosen_line_move(client, project_id, chosen)
    if not to_current:
        return None
    move = await resolve_anchors(client, project_id)
    refusal = _move_refusal(move)
    return move if refusal is None else refusal


async def chosen_line_move(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    line: str,
) -> AnchorResolution | str:
    """The anchors of the chosen ``line``, carrying the choice for graph-service to judge; a refusal when none."""
    placed = await anchors_for_branch(client, project_id, line)
    if not placed.anchors:
        why = placed.warning or f"no repository of this project has a branch {line!r}"
        return (
            f"<knowledge_error>Council could not place the line {xml_text(line)}: {xml_text(why)}. "
            "Nothing was changed.</knowledge_error>"
        )
    return replace(placed, derived_branch=line, derived_source=CHOSEN, chosen_line=line)
