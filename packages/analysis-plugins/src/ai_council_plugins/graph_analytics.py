"""Graph analytics over the dependency graph — communities + centrality.

Per ADR-008 all graph algorithms run Python-side (Neo4j Community Edition has no
GDS). This module is the single substrate both L7 (subsystem / bounded-context
detection) and L8 (hub / god-node detection) build on:

* **Communities** — Leiden (``graspologic_native``) on the undirected, weight-aware
  projection: de-facto subsystems, which may differ from the declared package
  structure (architecture drift).
* **Centrality** — unweighted directed betweenness (``rustworkx``) + total degree:
  the architectural chokepoints through which dependency paths flow (a signal raw
  coupling counts miss).

Both libraries are permissive (MIT, Apache-2.0): the paid build loads closed code
into the same process, so no copyleft library may be imported here (OC-6.17,
`knowledge/note/fee6c73657554ad0b1b003ecad7de20a`).

The module is deliberately pure: it takes ``(source, target, weight)`` edges and
returns plain dicts keyed by node FQN, so it is trivially unit-testable and has
no Neo4j/plugin dependencies.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass, field

import graspologic_native
import rustworkx

#: Full Leiden cycles per run, each starting from the previous partition. One cycle scored below
#: the partitions this module produced before on the stand's largest projects; three scored at
#: least as well, at a third of the old time (measured 2026-12-02, OC-6.17).
_LEIDEN_ITERATIONS = 3


@dataclass
class GraphMetrics:
    """Per-node analytics keyed by node FQN."""

    communities: dict[str, int] = field(default_factory=dict)
    """Node FQN → community id (Leiden partition of the dependency graph)."""

    betweenness: dict[str, float] = field(default_factory=dict)
    """Node FQN → betweenness centrality, normalized to [0, 1]."""

    degree: dict[str, int] = field(default_factory=dict)
    """Node FQN → total degree: incoming plus outgoing edges after parallel edges collapse."""
    modularity: float | None = None
    """Newman modularity of the partition on the undirected, weight-aware projection: how much more
    the communities hold together than chance would. Leiden ALWAYS returns a partition — on a small
    layered app an arbitrary one — and this is the number that says whether it means anything.
    ``None`` for an empty graph."""


def compute_graph_metrics(
    edges: Iterable[tuple[str, str, float]],
    *,
    resolution: float | None = None,
    seed: int = 42,
) -> GraphMetrics:
    """Compute community + centrality metrics for a directed dependency graph.

    Args:
        edges: ``(source_fqn, target_fqn, weight)`` triples. Self-loops are
            dropped and parallel edges collapse (weights summed).
        resolution: optional Leiden resolution (higher → more, smaller
            communities). ``None`` uses the modularity objective.
        seed: RNG seed for deterministic Leiden partitions (runs must be
            reproducible — the pipeline is replayed on re-analysis).

    Returns:
        :class:`GraphMetrics` with communities, betweenness and degree. Empty
        input yields empty dicts.
    """
    adjacency = _collapse_edges(edges)
    if not adjacency:
        return GraphMetrics()

    names = _ordered_node_names(adjacency)
    communities, modularity = _detect_communities(_undirected(adjacency), resolution, seed)
    degree = dict.fromkeys(names, 0)
    for source, target in adjacency:
        degree[source] += 1
        degree[target] += 1

    return GraphMetrics(
        communities=communities,
        betweenness=_betweenness(adjacency, names),
        degree=degree,
        modularity=modularity,
    )


def _collapse_edges(
    edges: Iterable[tuple[str, str, float]],
) -> dict[tuple[str, str], float]:
    """Drop self-loops and sum weights of parallel edges."""
    collapsed: dict[tuple[str, str], float] = {}
    for source, target, weight in edges:
        if source == target:
            continue
        collapsed[(source, target)] = collapsed.get((source, target), 0.0) + float(weight)
    return collapsed


def _ordered_node_names(adjacency: dict[tuple[str, str], float]) -> list[str]:
    """Stable, deterministic node ordering (first-seen order)."""
    names: list[str] = []
    seen: set[str] = set()
    for source, target in adjacency:
        for node in (source, target):
            if node not in seen:
                seen.add(node)
                names.append(node)
    return names


def _undirected(adjacency: dict[tuple[str, str], float]) -> list[tuple[str, str, float]]:
    """Merge A→B and B→A into ONE undirected edge carrying both weights.

    Everything that describes an edge travels with that edge through the merge: a weight list kept
    per DIRECTED edge no longer describes the projected graph (2026-07-24 incident,
    `knowledge/decision/a11a9c42d99b426dbbcd64a8f8fe72cd`).
    """
    merged: dict[tuple[str, str], float] = {}
    for (source, target), weight in adjacency.items():
        key = (source, target) if source < target else (target, source)
        merged[key] = merged.get(key, 0.0) + weight
    return [(source, target, weight) for (source, target), weight in merged.items()]


def _detect_communities(
    undirected: list[tuple[str, str, float]],
    resolution: float | None,
    seed: int,
) -> tuple[dict[str, int], float]:
    """Leiden partition of the undirected projection, numbered largest first, and its modularity.

    The modularity is always Newman's (resolution 1): with a ``resolution`` Leiden optimises a
    different objective, and L7 compares this number with its floor.
    """
    _quality, membership = graspologic_native.leiden(
        undirected,
        resolution=1.0 if resolution is None else resolution,
        seed=seed,
        iterations=_LEIDEN_ITERATIONS,
    )
    communities = _numbered_largest_first(membership)
    return communities, graspologic_native.modularity(undirected, communities)


def _numbered_largest_first(membership: dict[str, int]) -> dict[str, int]:
    """Renumber communities 0, 1, … by size, ties by the smallest member name.

    L7 names subsystems in this order, so the numbers are part of the answer and must not depend
    on how the engine happened to label its clusters.
    """
    groups: dict[int, list[str]] = {}
    for node, community in membership.items():
        groups.setdefault(community, []).append(node)
    ordered = sorted(groups.values(), key=lambda members: (-len(members), min(members)))
    return {node: number for number, members in enumerate(ordered) for node in members}


def _betweenness(adjacency: dict[tuple[str, str], float], names: list[str]) -> dict[str, float]:
    """Directed, unweighted betweenness normalized to [0, 1].

    Unweighted on purpose: a dependency edge's weight (import count) means
    "stronger tie", but betweenness treats weight as path *length*, so feeding
    the coupling weight would invert the intent. Topological chokepoints are
    what we want.

    Single-threaded on purpose: given a graph over its threshold rustworkx spreads the work over
    every core of the host, and an analysis shares that host with the whole stack.
    """
    index = {name: i for i, name in enumerate(names)}
    graph = rustworkx.PyDiGraph()
    graph.add_nodes_from(names)
    graph.add_edges_from_no_data([(index[source], index[target]) for source, target in adjacency])
    raw = rustworkx.digraph_betweenness_centrality(graph, normalized=False, parallel_threshold=sys.maxsize)
    n = len(names)
    # Max betweenness in a directed graph of n nodes is (n-1)(n-2).
    denominator = (n - 1) * (n - 2) if n > 2 else 0
    if denominator <= 0:
        return dict.fromkeys(names, 0.0)
    return {names[i]: raw[i] / denominator for i in range(n)}
