"""One readable line saying why a result is in the page (AM-4.5).

`[type] Name --EDGE--> [type] Name` — the shape the roadmap asks for, so an agent can see
the relationship that led it somewhere instead of reassembling it from six XML elements.

## Provenance is part of the explanation, not a detail beside it

Every edge in this graph is either `EXTRACTED` — the parser saw it in the source — or
`INFERRED`, a heuristic guess. A chain rendered without that distinction reads as ground
truth, and an agent that follows an inferred edge believing it was extracted draws a
conclusion the graph never supported.

So an inferred hop is annotated inside the line, and a MISSING provenance is treated as
inferred: failing toward doubt keeps an unlabelled edge from being promoted to fact, which
is the direction that cannot mislead.

The common case — extracted — carries no marker, because annotating everything would train
the reader to skip the annotation.
"""

from __future__ import annotations

from typing import Any

__all__ = ["explain_path", "explain_usage"]

#: Appended to a hop whose edge is not known to be extracted from source.
_INFERRED_MARK = " (INFERRED)"


def _label(node: dict[str, Any]) -> str:
    """`[Type] Name`, falling back to the FQN's tail when a row carries no name."""
    node_type = str(node.get("type") or "").strip()
    name = str(node.get("name") or "").strip()
    if not name:
        fqn = str(node.get("fqn") or "").strip()
        # The tail after the last separator is the readable part of an FQN.
        name = fqn.rpartition(".")[2] or fqn.rpartition("/")[2] or fqn
    return f"[{node_type}] {name}" if node_type else name


def _arrow(edge_type: str, *, forward: bool, inferred: bool) -> str:
    """`--CALLS-->` or `<--CALLS--`, with an untyped edge left as a plain link.

    An empty type would otherwise render as `---->`, which looks like a typo rather than
    missing data.
    """
    label = str(edge_type or "").strip()
    mark = "!" if inferred else ""
    if not label:
        # A bare arrow, not `--!-->` padded to look like a typed edge with a typo.
        return f"{mark}-->" if forward else f"<--{mark}"
    if forward:
        return f"--{label}{mark}-->"
    return f"<--{label}{mark}--"


def _is_inferred(edge: dict[str, Any]) -> bool:
    """Anything not explicitly EXTRACTED counts as inferred — including absent."""
    return str(edge.get("provenance") or "").upper() != "EXTRACTED"


def explain_path(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> str:
    """Render an ordered node/edge chain as one line.

    ``nodes`` and ``edges`` arrive as separate fields of one response, so a mismatched
    pair is possible; edges beyond the available nodes are ignored rather than trusted.
    """
    if not nodes:
        return ""

    parts: list[str] = [_label(nodes[0])]
    inferred_any = False
    for index, node in enumerate(nodes[:-1]):
        if index >= len(edges):
            break
        edge = edges[index]
        # The edge points forward when it starts at the node we are leaving.
        forward = str(edge.get("source") or "") == str(node.get("fqn") or "")
        inferred = _is_inferred(edge)
        inferred_any = inferred_any or inferred
        parts.append(_arrow(str(edge.get("type") or ""), forward=forward, inferred=inferred))
        parts.append(_label(nodes[index + 1]))

    line = " ".join(parts)
    # Spelled out once at the end as well as marked per hop: `!` is easy to skim past,
    # and the word is what makes the caveat unmissable.
    return line + _INFERRED_MARK if inferred_any else line


def explain_usage(
    user: dict[str, Any],
    edge_type: str,
    target_name: str,
    provenance: str = "EXTRACTED",
    candidates: int | None = None,
) -> str:
    """Render one `find_usages` row as `[Type] User --EDGE--> target`.

    `find_usages` reported the edge type as an attribute and never stated the
    relationship, leaving the reader to infer which side calls which. A call the
    language could not pin to one declaration is drawn to each (ADR-197), and its
    row says so — read alone it would pass for THE target.
    """
    inferred = str(provenance or "").upper() != "EXTRACTED"
    arrow = _arrow(edge_type, forward=True, inferred=inferred)
    line = f"{_label(user)} {arrow} {target_name}".strip()
    if candidates:
        return f"{line} (INFERRED: one of {candidates} declarations this call may reach)"
    return line + _INFERRED_MARK if inferred else line
