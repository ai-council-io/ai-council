"""Shared L2 dependency helpers — coupling metrics and DEPENDS_ON edges.

The package/namespace-level coupling computation is identical across
languages once per-pair dependency counts are known, so it lives here.
"""

from __future__ import annotations

from collections import defaultdict

from ai_council_plugins.context import EdgeData, NodeData


def append_depends_on_edges(
    edges: list[EdgeData],
    deps: dict[tuple[str, str], int],
) -> None:
    """Append DEPENDS_ON edges from per-pair dependency counts."""
    for (src_fqn, tgt_fqn), count in deps.items():
        edges.append(EdgeData(
            source_fqn=src_fqn,
            target_fqn=tgt_fqn,
            edge_type="DEPENDS_ON",
            properties={"weight": count, "import_count": count},
        ))


def compute_coupling_metrics(
    deps: dict[tuple[str, str], int],
    canonical_fqns: set[str],
    label: str,
    test_fqns: set[str] | None = None,
    partial_scope: bool = False,
) -> list[NodeData]:
    """Compute afferent/efferent coupling and instability per grouping node.

    Args:
        deps: (source_fqn, target_fqn) -> import count.
        canonical_fqns: the full set of grouping-node FQNs to emit metrics for.
        label: Neo4j label of the grouping node (e.g. "CSharpNamespace").
        test_fqns: grouping nodes known to be test-only (from L1's marking).
            Layer stores DETACH-DELETE and recreate the layer's nodes, so a
            later writer must re-carry ``is_test`` or L1's mark is lost (M6).
        partial_scope: True when the run covers a subset of files (per-file
            reanalysis). Coupling is a PROJECT-WIDE property; computing it
            over one file's edges and storing it zeroes every other package
            (M15) — so partial runs emit no coupling nodes at all and the
            last full run's values survive.
    """
    if partial_scope:
        return []
    ca: dict[str, int] = defaultdict(int)
    ce: dict[str, int] = defaultdict(int)
    for src_fqn, tgt_fqn in deps:
        ce[src_fqn] += 1
        ca[tgt_fqn] += 1

    nodes: list[NodeData] = []
    for fqn in canonical_fqns:
        ca_val = ca.get(fqn, 0)
        ce_val = ce.get(fqn, 0)
        total = ca_val + ce_val
        # No edges at all → instability is UNMEASURABLE, and the key is omitted.
        #
        # `ce / (ca + ce)` has no value when the denominator is zero, and `0.0` is not a neutral
        # stand-in: zero means "maximally stable", the best possible verdict, which an isolated
        # package has not earned. Measured on this install — 2 804 of 3 174 stored zeros were
        # nodes with no edges at all, so 88 % of "perfectly stable" packages were "no data".
        #
        # Omitted rather than set to None: `stringify_properties` renders None as the STRING
        # "null", which readers coerce back to 0.0 — the absence would arrive as the verdict it
        # replaces. An absent key is what every reader here already treats as no data
        # (`coalesce(...)`).
        properties: dict[str, object] = {
            "afferent_coupling": ca_val,
            "efferent_coupling": ce_val,
        }
        if total > 0:
            properties["instability"] = round(ce_val / total, 3)
        if test_fqns and fqn in test_fqns:
            properties["is_test"] = True
        nodes.append(NodeData(
            fqn=fqn,
            label=label,
            properties=properties,
        ))
    return nodes


def test_marked_fqns(l1_result: object) -> set[str]:
    """FQNs of L1 nodes carrying ``is_test`` — for re-marking in later layers."""
    nodes = getattr(l1_result, "nodes", None) or []
    return {
        n.fqn for n in nodes
        if getattr(n, "properties", {}).get("is_test")
    }
