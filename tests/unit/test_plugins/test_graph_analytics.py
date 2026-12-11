"""Tests for graph_analytics — Leiden communities, modularity, betweenness centrality, degree."""

from __future__ import annotations

import pytest
from ai_council_plugins.graph_analytics import compute_graph_metrics


def _newman_modularity(edges: list[tuple[str, str, float]], communities: dict[str, int]) -> float:
    """Newman modularity on the undirected projection, written out here independently of the module."""
    undirected: dict[frozenset[str], float] = {}
    for source, target, weight in edges:
        if source != target:
            key = frozenset((source, target))
            undirected[key] = undirected.get(key, 0.0) + weight
    total = sum(undirected.values())
    strength: dict[str, float] = {}
    inside: dict[int, float] = {}
    for pair, weight in undirected.items():
        a, b = tuple(pair)
        strength[a] = strength.get(a, 0.0) + weight
        strength[b] = strength.get(b, 0.0) + weight
        if communities[a] == communities[b]:
            inside[communities[a]] = inside.get(communities[a], 0.0) + weight
    per_community: dict[int, float] = {}
    for node, value in strength.items():
        per_community[communities[node]] = per_community.get(communities[node], 0.0) + value
    return sum(inside.get(c, 0.0) / total - (s / (2 * total)) ** 2 for c, s in per_community.items())


def _triangles_joined_by_one_edge() -> list[tuple[str, str, float]]:
    return [
        ("a1", "a2", 1.0), ("a2", "a3", 1.0), ("a3", "a1", 1.0),
        ("b1", "b2", 1.0), ("b2", "b3", 1.0), ("b3", "b1", 1.0),
        ("a1", "b1", 1.0),
    ]


def _two_clusters() -> list[tuple[str, str, float]]:
    """Two dense triangles joined by a single bridge node 'gw'."""
    return [
        # cluster A
        ("a1", "a2", 1.0), ("a2", "a3", 1.0), ("a3", "a1", 1.0),
        # cluster B
        ("b1", "b2", 1.0), ("b2", "b3", 1.0), ("b3", "b1", 1.0),
        # bridge: both clusters route through gw
        ("a1", "gw", 1.0), ("gw", "b1", 1.0),
    ]


class TestCommunities:
    def test_two_clusters_are_separated(self) -> None:
        m = compute_graph_metrics(_two_clusters())
        # a-nodes share a community, b-nodes share a community, and the two differ.
        assert m.communities["a1"] == m.communities["a2"] == m.communities["a3"]
        assert m.communities["b1"] == m.communities["b2"] == m.communities["b3"]
        assert m.communities["a1"] != m.communities["b1"]

    def test_number_of_communities_is_reasonable(self) -> None:
        m = compute_graph_metrics(_two_clusters())
        assert 2 <= len(set(m.communities.values())) <= 3

    def test_communities_are_numbered_largest_first(self) -> None:
        """L7 names subsystems in the order of these numbers, so the numbering is part of the answer."""
        clique = [(a, b, 1.0) for a in "pqrs" for b in "pqrs" if a < b]
        triangle = [("x", "y", 1.0), ("y", "z", 1.0), ("z", "x", 1.0)]
        m = compute_graph_metrics([*triangle, *clique, ("z", "p", 0.1)])
        assert {m.communities[n] for n in "pqrs"} == {0}
        assert {m.communities[n] for n in "xyz"} == {1}

    def test_equal_communities_are_numbered_by_their_first_name(self) -> None:
        """{a, z1, z2} starts before {b1, b2, b3} but ends after it, so first and last name disagree."""
        first = [("a", "z1", 1.0), ("z1", "z2", 1.0), ("z2", "a", 1.0)]
        second = [("b1", "b2", 1.0), ("b2", "b3", 1.0), ("b3", "b1", 1.0)]
        m = compute_graph_metrics([*second, *first, ("z2", "b1", 0.1)])
        assert {m.communities[n] for n in ("a", "z1", "z2")} == {0}
        assert {m.communities[n] for n in ("b1", "b2", "b3")} == {1}

    def test_the_same_input_gets_the_same_partition(self) -> None:
        edges = _two_clusters() + [("b3", "a2", 1.0), ("gw", "a3", 1.0)]
        assert compute_graph_metrics(edges).communities == compute_graph_metrics(list(edges)).communities


class TestModularity:
    def test_two_triangles_joined_by_one_edge_score_five_fourteenths(self) -> None:
        """m = 7 edges, each triangle holds 3 of them and a degree sum of 7: Q = 2·(3/7 − (7/14)²) = 5/14."""
        m = compute_graph_metrics(_triangles_joined_by_one_edge())
        assert m.communities["a1"] == m.communities["a2"] == m.communities["a3"] != m.communities["b1"]
        assert m.modularity == pytest.approx(5 / 14)

    def test_modularity_is_newman_s_even_when_a_resolution_steers_the_partition(self) -> None:
        """A resolution changes what Leiden optimises; the number L7 compares with its floor stays plain modularity."""
        edges = _two_clusters() + [("b3", "a2", 1.0)]
        m = compute_graph_metrics(edges, resolution=3.0)
        assert m.modularity == pytest.approx(_newman_modularity(edges, m.communities))

    def test_reciprocal_weights_count_twice_in_modularity(self) -> None:
        edges = [("a", "b", 1.0), ("b", "a", 1.0), ("c", "d", 1.0), ("b", "c", 0.1)]
        m = compute_graph_metrics(edges)
        assert m.modularity == pytest.approx(_newman_modularity(edges, m.communities))


class TestCentrality:
    def test_bridge_node_has_highest_betweenness(self) -> None:
        m = compute_graph_metrics(_two_clusters())
        gw = m.betweenness["gw"]
        assert all(gw >= v for k, v in m.betweenness.items() if k != "gw")
        assert gw > 0.0

    def test_betweenness_is_normalized(self) -> None:
        m = compute_graph_metrics(_two_clusters())
        assert all(0.0 <= v <= 1.0 for v in m.betweenness.values())

    def test_degree_counts_all_incident_edges(self) -> None:
        m = compute_graph_metrics(_two_clusters())
        # gw connects a1 -> gw -> b1: total degree 2.
        assert m.degree["gw"] == 2

    def test_a_mutual_dependency_is_two_incident_edges(self) -> None:
        m = compute_graph_metrics([("a", "b", 1.0), ("b", "a", 1.0)])
        assert m.degree == {"a": 2, "b": 2}

    def test_betweenness_on_a_chain_is_exact(self) -> None:
        """a→b→c→d: b lies on a→c and a→d, c on a→d and b→d; (n−1)(n−2) = 6."""
        m = compute_graph_metrics([("a", "b", 1.0), ("b", "c", 1.0), ("c", "d", 1.0)])
        assert m.betweenness == pytest.approx({"a": 0.0, "b": 1 / 3, "c": 1 / 3, "d": 0.0})

    def test_betweenness_follows_edge_direction(self) -> None:
        """b→a and b→c: no path runs THROUGH b, so its betweenness is zero though it touches both."""
        m = compute_graph_metrics([("b", "a", 1.0), ("b", "c", 1.0)])
        assert m.betweenness["b"] == 0.0


class TestReciprocalEdges:
    """A→B together with B→A must not blow up the Leiden partition.

    Regression guard for the 2026-07-24 incident (`knowledge/decision/a11a9c42d99b426dbbcd64a8f8fe72cd`):
    the undirected projection merges the two directions into one edge, and a weight list kept per
    DIRECTED edge no longer described it — the whole L7 layer died on any project with one mutual
    dependency.
    """

    def test_mutual_dependency_does_not_raise(self) -> None:
        m = compute_graph_metrics([("a", "b", 1.0), ("b", "a", 1.0)])
        assert set(m.communities) == {"a", "b"}

    def test_reciprocal_weights_are_summed_not_dropped(self) -> None:
        """The merged undirected edge carries BOTH directions' weight, so a
        mutual dependency binds its pair more tightly than a one-way one."""
        # Two pairs joined by a weak bridge; only the left pair is mutual.
        edges = [
            ("a", "b", 1.0), ("b", "a", 1.0),   # mutual → combined weight 2
            ("c", "d", 1.0),                     # one-way → weight 1
            ("b", "c", 0.1),                     # weak bridge
        ]
        m = compute_graph_metrics(edges)
        assert m.communities["a"] == m.communities["b"]
        assert m.communities["c"] == m.communities["d"]
        assert m.communities["a"] != m.communities["c"]

    def test_mutual_dependency_with_resolution_does_not_raise(self) -> None:
        """The resolution branch takes the same weights — cover it too."""
        m = compute_graph_metrics(
            [("a", "b", 1.0), ("b", "a", 1.0)], resolution=1.0,
        )
        assert set(m.communities) == {"a", "b"}

    def test_dense_mutual_graph_is_partitioned(self) -> None:
        """Every edge reciprocated — the pathological shape of the incident."""
        pairs = [("n1", "n2"), ("n2", "n3"), ("n3", "n1"), ("n3", "n4")]
        edges = [(s, t, 1.0) for s, t in pairs] + [(t, s, 1.0) for s, t in pairs]
        m = compute_graph_metrics(edges)
        assert set(m.communities) == {"n1", "n2", "n3", "n4"}


class TestEdgeCases:
    def test_empty_graph(self) -> None:
        m = compute_graph_metrics([])
        assert m.communities == {}
        assert m.betweenness == {}
        assert m.degree == {}

    def test_single_edge(self) -> None:
        m = compute_graph_metrics([("x", "y", 1.0)])
        assert set(m.communities) == {"x", "y"}
        assert m.betweenness["x"] == 0.0
        assert m.betweenness["y"] == 0.0

    def test_self_loops_are_ignored(self) -> None:
        m = compute_graph_metrics([("x", "x", 1.0), ("x", "y", 1.0)])
        assert m.degree["x"] == 1  # self-loop dropped, only x->y counts

    def test_duplicate_edges_collapse(self) -> None:
        m = compute_graph_metrics([("x", "y", 1.0), ("x", "y", 2.0)])
        assert m.degree["x"] == 1
        assert m.degree["y"] == 1
