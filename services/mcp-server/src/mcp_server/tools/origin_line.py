"""The line a NEW entry inherits from the knowledge its session read, when the writer's own line was not measured.

HK-D25, second amendment, the second rung of the order of evidence: a measured line first (never overruled here);
else the lines of what Council handed this session (`mcp_server.knowledge_origin`); else the table of
`unmeasured_write`. The lines of what was read:

- an entry with no branch, or on a default branch, is knowledge of the base: it pulls the new entry nowhere;
- an entry on branch X pulls it to X; a branch that is an ancestor of another read branch folds into the descendant,
  which sees it (third amendment);
- two lines neither of which sees the other: a conclusion from both is true on neither until they merge, so the
  entry is HELD and the lines are named. Choosing one of them is the agent's step and is not offered yet.

What it does NOT do: look at a measured or treeless write (`resolve_anchors` decided those), read any road but
`get_knowledge` (the memory's blind spot), or follow MERGED_INTO — a branch merged into the line of another read
branch is still counted as its own line.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from mcp_server.knowledge_origin import KNOWLEDGE_ORIGIN
from mcp_server.tools.branch_anchors import AnchorResolution, anchors_for_branch, resolve_anchors

logger = logging.getLogger(__name__)

#: `AnchorResolution.derived_source` of a line inherited from what the session read.
ORIGIN = "origin"


@dataclass(frozen=True)
class OriginLines:
    """The lines what a session read pulls a new entry to, and the entries that pull it there."""

    lines: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


def _is_default(row: Mapping[str, Any]) -> bool:
    """The default-branch flag, whatever spelling the store holds it in (a string carrier: compared, never truthy)."""
    return str(row.get("is_default")).lower() == "true"


def _ancestors(name: str, parents: Mapping[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    todo = list(parents.get(name, ()))
    while todo:
        parent = todo.pop()
        if parent not in seen:
            seen.add(parent)
            todo.extend(parents.get(parent, ()))
    return seen


def lines_of(received: Mapping[str, Iterable[str]], rows: Iterable[Mapping[str, Any]]) -> OriginLines:
    """The lines ``received`` (entry → its branch names) pulls a new entry to, over the project's ``rows``."""
    rows = list(rows)
    defaults = {str(row.get("name")) for row in rows if _is_default(row)}
    parents: dict[str, set[str]] = {}
    for row in rows:
        if row.get("parent"):
            parents.setdefault(str(row.get("name")), set()).add(str(row["parent"]))
    pulled: dict[str, set[str]] = {}
    for fqn, branches in received.items():
        names = set(branches)
        if names and not names & defaults:
            for name in names:
                pulled.setdefault(name, set()).add(fqn)
    kept = sorted(x for x in pulled if not any(x in _ancestors(y, parents) for y in pulled if y != x))
    return OriginLines(tuple(kept), tuple(sorted({fqn for line in kept for fqn in pulled[line]})))


_READS_NOT_USED = (
    "Council could not read this project's branches, so the knowledge this session read was not used to place the "
    "entry; it was placed as if this session had read nothing."
)


async def _branch_rows(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
) -> list[dict[str, Any]] | None:
    """The project's branches, or ``None`` when the gateway could not say — never an empty list for an outage."""
    try:
        payload = await client.list_branches(project_id)
    except Exception:
        logger.warning("could not read branches of %s; a new entry is placed without its origin", project_id,
                       exc_info=True)
        return None
    return list((payload or {}).get("branches") or [])


async def place_new_entry(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    repo: str,
) -> AnchorResolution:
    """Where a NEW entry goes: this session's measured line, else the lines of what it read (HK-D25)."""
    return await place_by_origin(client, project_id, repo, await resolve_anchors(client, project_id, repo,
                                                                                 new_entry=True))


async def place_by_origin(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    repo: str,
    resolution: AnchorResolution,
) -> AnchorResolution:
    """``resolution`` placed by what this session read, when nothing of its own placed it; otherwise unchanged."""
    if not resolution.branch_unknown or resolution.anchors or resolution.treeless:
        return resolution
    received = KNOWLEDGE_ORIGIN.received(project_id)
    if not received:
        return resolution
    rows = await _branch_rows(client, project_id)
    if rows is None:
        return replace(resolution, warning=_READS_NOT_USED)
    origin = lines_of(received, rows)
    if not origin.lines:
        return resolution
    traced = replace(resolution, origin_lines=origin.lines, origin_entries=origin.evidence)
    line, *others = origin.lines
    if others:
        return traced
    placed = await anchors_for_branch(client, project_id, line, repo)
    if not placed.anchors:
        return resolution
    return replace(traced, anchors=placed.anchors, warning=placed.warning, branch_unknown=False,
                   derived_branch=line, derived_source=ORIGIN)
