"""Every relationship L3 writes is one the store refreshes and loads back (ADR-158).

The store deletes a layer's own relationships among surviving nodes before writing the new ones
(`LAYER_EDGE_SPECS`), and a resumed run loads them back (`LAYER_LOAD_CONFIG`). A relationship L3
writes that neither names is never refreshed: a class that stops using a trait would keep its
`USES_TRAIT` edge for good, and nothing would fail. Found 2026-09-24, when the PHP resolver began
writing `USES_TRAIT` — the schema had declared it and the readers counted it as a usage, but no list
of the store named it. The same sweep found `data_layer`'s `MAPS_TO` / `HAS_COLUMN` / `REFERENCES` /
`CONTAINS` and `L0_stack`'s `USES_TECHNOLOGY` in no refresh list either; every layer's labels and
relationships are held by `test_every_label_a_layer_writes_is_reconciled.py` since 2026-10-06.

## What it does not do

It sees the relationships the fixtures below make L3 write, and the relationship names written as
literals in the L3 plugins' source. A relationship built from a variable on a path no fixture takes
is seen by neither.
"""

from __future__ import annotations

import ast
from pathlib import Path

import ai_council_plugins.l3_metrics as l3_package
from ai_council_plugins.runner import run_analysis
from analysis_worker.storage import L3_EDGE_TYPES, LAYER_EDGE_SPECS, LAYER_LOAD_CONFIG

from tests.unit.test_plugins.method_calling_its_sibling import A_CALL

_MORE: dict[str, dict[str, str]] = {
    "php": {
        "src/C.php": (
            "<?php\nnamespace App;\ninterface I { function m(); }\ntrait T { function t() {} }\nclass B {}\n"
            "class C extends B implements I {\n    use T;\n    function m() { $this->t(); }\n}\n"
        ),
    },
    "cpp": {"src/n.cpp": "namespace N {\nclass A {};\nclass B : public A {};\n}\n"},
    "python": {"app/b.py": "class A:\n    pass\n\n\nclass B(A):\n    pass\n"},
    "java": {
        "app/B.java": (
            "package app;\ninterface I { void m(); }\nclass A {}\n"
            "class B extends A implements I { public void m() {} }\n"
        ),
    },
}


def _written_by_l3(tmp_path: Path) -> set[tuple[str, str]]:
    """(relationship, label of its source node) for every edge L3 writes over the fixtures."""
    fixtures: list[tuple[str, dict[str, str]]] = [(lang.value, {rel: src}) for lang, (rel, src) in A_CALL.items()]
    fixtures += list(_MORE.items())
    written: set[tuple[str, str]] = set()
    for number, (language, files) in enumerate(fixtures):
        root = tmp_path / f"{number}-{language}"
        for rel, source in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(source, encoding="utf-8")
        results = run_analysis(root, "p", [language], layers=["L1", "L3"])
        labels = {n.fqn: n.label for layer in ("L1_structure", "L3_metrics") for n in results[layer].nodes}
        written |= {(e.edge_type, labels.get(e.source_fqn, "?")) for e in results["L3_metrics"].edges}
    return written


def _refreshed(relationship: str, label: str) -> bool:
    return any(rel == relationship and label in labels for specs in LAYER_EDGE_SPECS.values() for rel, labels in specs)


def test_every_relationship_l3_writes_is_refreshed_by_some_layer(tmp_path: Path) -> None:
    written = _written_by_l3(tmp_path)

    assert {"DEFINES", "HAS_METHOD", "INHERITS", "IMPLEMENTS", "USES_TRAIT", "CALLS"} <= {r for r, _ in written}, (
        "the fixtures stopped making L3 write these relationships: the check below would pass by seeing nothing"
    )
    unrefreshed = sorted((rel, label) for rel, label in written if not _refreshed(rel, label))
    assert not unrefreshed, (
        f"L3 writes {unrefreshed}, and no layer's store refreshes them among surviving nodes: add the "
        "relationship to analysis_worker.storage.L3_EDGE_TYPES"
    )


def test_every_relationship_named_in_the_l3_plugins_is_refreshed() -> None:
    """The source's literal names reach the paths no fixture takes."""
    named: set[str] = set()
    for source in Path(l3_package.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "EdgeData"):
                continue
            argument = next((k.value for k in node.keywords if k.arg == "edge_type"),
                            node.args[2] if len(node.args) > 2 else None)
            if argument is not None:
                named |= {
                    c.value for c in ast.walk(argument) if isinstance(c, ast.Constant) and isinstance(c.value, str)
                }
    refreshed = {rel for specs in LAYER_EDGE_SPECS.values() for rel, _ in specs}

    assert "CALLS" in named, "the scan found no EdgeData in the L3 plugins: it is reading the wrong place"
    assert named <= refreshed, f"{sorted(named - refreshed)} are written by L3 and refreshed by no layer"


def test_what_l3_refreshes_is_what_a_resumed_run_loads() -> None:
    """One list for both — except `CONTAINS` from a C++ namespace, which L3 sweeps among the edges it
    wrote but a resumed run cannot load: loading is by kind alone, and every layer writes `CONTAINS`."""
    assert set(LAYER_LOAD_CONFIG["L3_metrics"].edge_types) == set(L3_EDGE_TYPES)
    swept = {(rel, tuple(labels)) for rel, labels in LAYER_EDGE_SPECS["L3_metrics"]}
    assert {rel for rel, _ in swept if rel != "CONTAINS"} == set(L3_EDGE_TYPES)
    assert {labels for rel, labels in swept if rel == "CONTAINS"} == {("CppNamespace",)}
