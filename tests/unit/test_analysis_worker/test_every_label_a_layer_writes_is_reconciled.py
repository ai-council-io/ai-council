"""Every node label a layer owns is reconciled by its store, and every relationship it writes is swept.

After the write, a full layer store deletes the layer's nodes the run did not write again
(`LAYER_CLEANUP_LABELS`, `_sweep_layer_nodes`, ADR-217) and the layer's relationships it did not write
again (`LAYER_EDGE_SPECS`, `_sweep_layer_edges`, ADR-193). A label or a relationship the lists do not name is
never reconciled: a node keeps living after the source stopped producing it, under whatever fqn it
had. Found 2026-10-06 when node identity renamed derived nodes: `DomainEvent` (L7) and `Table`,
`Column`, `DataSource` (data_layer) were in no list, so `domain_event/OrderPlacedEvent` and every
column the old DDL parser had attached to the wrong table would have stayed for good.

## What it does not do

It sees what the layers write over the reference projects and the identity gate's corpus — a label or
a relationship only another project produces is not seen. A label's owner is the first layer in the
run that emits it (`File` belongs to L0_filesystem though L3 writes properties on it). A relationship is
checked against the list of the layer that WRITES it: the sweep reads the writer off the edge's stamp, so
two layers writing one kind from one label (`CONTAINS` from `Directory`: L0 and L1) each name it
(`tests/integration/test_a_layer_sweeps_only_the_edges_it_wrote_neo4j.py`). What stays open below has its
reason, and the test fails when one stops occurring so the list cannot outlive its cause.
"""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis
from analysis_worker.storage import LAYER_CLEANUP_LABELS, LAYER_EDGE_SPECS

from tests.unit.test_plugins.test_every_node_a_layer_writes_names_one_entity import _CORPUS, _REFERENCE

#: Relationships a layer writes that its store does not sweep, open and named: each is written from a
#: node no layer writes, so the edge cannot be created (knowledge/note/f42ef0e049d5400ba0cd0ee9a11d1fc8).
_OPEN: dict[tuple[str, str, str], str] = {
    ("L0_stack", "USES_TECHNOLOGY", "?"): "source `project/<pid>` is no node (knowledge/note/7421b5bf…)",
    ("L3_metrics", "EXPOSES", "?"): "source is no node of any layer",
    ("data_layer", "MAPS_TO", "?"): "the ORM parser names a class the L3 plugin does not write",
}


def _written(tmp_path: Path) -> tuple[list[str], dict[str, set[str]], dict[str, set[tuple[str, str]]]]:
    corpus = tmp_path / "corpus"
    for rel, text in _CORPUS.items():
        (corpus / rel).parent.mkdir(parents=True, exist_ok=True)
        (corpus / rel).write_text(text)
    order: list[str] = []
    labels: dict[str, set[str]] = {}
    edges: dict[str, set[tuple[str, str]]] = {}
    for root in [*sorted(p for p in _REFERENCE.iterdir() if p.is_dir()), corpus]:
        results = run_analysis(root, "p")
        label_of = {n.fqn: n.label for result in results.values() for n in result.nodes}
        for layer, result in results.items():
            if layer not in order:
                order.append(layer)
            labels.setdefault(layer, set()).update(n.label for n in result.nodes)
            edges.setdefault(layer, set()).update((e.edge_type, label_of.get(e.source_fqn, "?")) for e in result.edges)
    return order, labels, edges


def test_every_label_and_relationship_a_layer_owns_is_reconciled(tmp_path: Path) -> None:
    order, labels, edges = _written(tmp_path)
    assert {"Table", "Column", "DomainEvent", "Aggregate"} <= set().union(*labels.values()), (
        "the corpus stopped making the layers write what this gate is there for"
    )

    owner: dict[str, str] = {}
    for layer in order:
        for label in sorted(labels[layer]):
            owner.setdefault(label, layer)
    uncleaned = sorted(
        (layer, label) for label, layer in owner.items() if label not in LAYER_CLEANUP_LABELS.get(layer, [])
    )
    assert not uncleaned, f"labels whose stale nodes no store removes — add them to LAYER_CLEANUP_LABELS: {uncleaned}"

    unswept = {
        (layer, rel, source) for layer in order for rel, source in edges[layer]
        if not any(r == rel and source in sources for r, sources in LAYER_EDGE_SPECS.get(layer, []))
    }
    assert sorted(unswept - set(_OPEN)) == [], "relationships no store sweeps — add them to LAYER_EDGE_SPECS"
    assert sorted(set(_OPEN) - unswept) == [], "these are swept now, or no longer written: drop them from _OPEN"
