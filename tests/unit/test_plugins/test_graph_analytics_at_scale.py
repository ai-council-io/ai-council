"""graph_analytics at ten times the largest package graph measured on a real installation.

L7 and L8 hand it every DEPENDS_ON edge between a project's packages in one call, so its cost
grows with the project. The graph here carries planted communities, so the partition can be
judged as well as timed.

What it does not check: wall-clock time on a loaded machine is noisy, so the bound is generous —
it separates a native engine (seconds) from one that is quadratic in Python (many minutes), not
one native engine from another.
"""

from __future__ import annotations

import random
import time

from ai_council_plugins.graph_analytics import compute_graph_metrics

from tests.scale_profile import HEADROOM, LARGEST_PACKAGE_GRAPH

#: Measured 2026-12-02 on this graph, single-threaded: 41 s through the module (betweenness 44 s
#: alone, Leiden 0.4 s); networkx's pure-Python betweenness alone did not finish in 600 s.
_BOUND_S = 300.0
_COMMUNITY_SIZE = 200
_SHARE_INSIDE = 0.9


def _planted_graph() -> tuple[list[tuple[str, str, float]], int]:
    rnd = random.Random(20261202)
    nodes = LARGEST_PACKAGE_GRAPH.nodes * HEADROOM
    planted = nodes // _COMMUNITY_SIZE
    names = [f"pkg{index}" for index in range(nodes)]
    edges: set[tuple[str, str]] = {(names[i], names[i + 1]) for i in range(nodes - 1) if (i + 1) % _COMMUNITY_SIZE}
    while len(edges) < LARGEST_PACKAGE_GRAPH.edges * HEADROOM:
        source = rnd.randrange(nodes)
        if rnd.random() < _SHARE_INSIDE:
            base = source - source % _COMMUNITY_SIZE
            target = base + rnd.randrange(_COMMUNITY_SIZE)
        else:
            target = rnd.randrange(nodes)
        if target < nodes and target != source:
            edges.add((names[source], names[target]))
    return [(source, target, float(rnd.randint(1, 9))) for source, target in sorted(edges)], planted


def test_ten_times_the_largest_package_graph_is_measured_whole_and_in_time() -> None:
    edges, planted = _planted_graph()
    started = time.monotonic()
    metrics = compute_graph_metrics(edges)
    took = time.monotonic() - started

    nodes = LARGEST_PACKAGE_GRAPH.nodes * HEADROOM
    assert took < _BOUND_S, f"{nodes} packages, {len(edges)} edges took {took:.1f} s (bound {_BOUND_S:.0f} s)"
    assert len(metrics.communities) == len(metrics.betweenness) == len(metrics.degree) == nodes
    assert metrics.modularity is not None and metrics.modularity > 0.6, metrics.modularity
    found = len(set(metrics.communities.values()))
    assert planted * 0.5 <= found <= planted * 2, f"{found} communities for {planted} planted"
    assert all(0.0 <= value <= 1.0 for value in metrics.betweenness.values())
