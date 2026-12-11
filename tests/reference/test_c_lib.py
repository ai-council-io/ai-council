"""Snapshot test: L1-L3 analysis on the C linked-list reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "c_lib"
PROJECT_ID = "list_c"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["c"])
        self.l1 = self.results["L1_structure"]

    def test_c_files(self) -> None:
        files = {n.properties["qualified_name"] for n in self.l1.nodes if n.label == "CFile"}
        assert files == {"include/list.h", "src/list.c", "src/main.c"}

    def test_no_namespace_nodes(self) -> None:
        # C has no namespace/package concept.
        assert not [n for n in self.l1.nodes if n.label.endswith("Namespace")]


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["c"])
        self.l3 = self.results["L3_metrics"]

    def test_structs_as_classes(self) -> None:
        names = {n.properties["name"] for n in self.l3.nodes if n.label == "Class"}
        # struct Node + typedef struct List, both declared in the guarded header
        assert {"Node", "List"} <= names

    def test_functions(self) -> None:
        names = {n.properties["name"] for n in self.l3.nodes if n.label == "Function"}
        assert {"list_create", "list_append", "list_sum", "list_free", "main"} <= names

    def test_list_sum_complexity(self) -> None:
        fn = next(n for n in self.l3.nodes if n.properties.get("name") == "list_sum")
        # base 1 + while => 2
        assert fn.properties["cyclomatic_complexity"] == 2


class TestL2Dependencies:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["c"])
        self.l2 = self.results["L2_dependencies"]

    def test_directory_dependency(self) -> None:
        deps = {
            (e.source_fqn.split("/")[-1], e.target_fqn.split("/")[-1])
            for e in self.l2.edges if e.edge_type == "DEPENDS_ON"
        }
        # src/*.c include ../include/list.h  →  directory src depends on include
        assert ("src", "include") in deps
