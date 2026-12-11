"""Snapshot test: L1-L3 analysis on the C++ CMake shapes reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "cpp_cmake"
PROJECT_ID = "shapes_cpp"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["cpp"])
        self.l1 = self.results["L1_structure"]

    def test_namespaces(self) -> None:
        ns = {n.properties["name"] for n in self.l1.nodes if n.label == "CppNamespace"}
        assert ns == {"geometry", "app"}

    def test_cpp_files(self) -> None:
        # include/shape.hpp, src/shape.cpp, src/main.cpp
        files = {n.properties["qualified_name"] for n in self.l1.nodes if n.label == "CppFile"}
        assert files == {"include/shape.hpp", "src/shape.cpp", "src/main.cpp"}


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["cpp"])
        self.l3 = self.results["L3_metrics"]

    def test_classes_from_header(self) -> None:
        names = {n.properties["name"] for n in self.l3.nodes if n.label == "Class"}
        assert names == {"Shape", "Circle", "Rectangle"}

    def test_inheritance(self) -> None:
        inherits = {
            (e.source_fqn.split("/")[-1], e.target_fqn.split("/")[-1])
            for e in self.l3.edges if e.edge_type == "INHERITS"
        }
        assert ("geometry.Circle", "geometry.Shape") in inherits
        assert ("geometry.Rectangle", "geometry.Shape") in inherits

    def test_calls_across_the_include_directory(self) -> None:
        """`main.cpp` includes `"shape.hpp"`, which lives in `include/`: found by its path suffix."""
        calls = {
            (e.source_fqn.split("/")[-1], e.target_fqn.split("/")[-1])
            for e in self.l3.edges if e.edge_type == "CALLS"
        }
        assert calls == {("main", "app.totalArea"), ("app.totalArea", "geometry.Shape.area")}

    def test_namespace_contains_class(self) -> None:
        contains = [
            e for e in self.l3.edges
            if e.edge_type == "CONTAINS" and e.source_fqn.endswith("cpp_namespace/geometry")
        ]
        assert len(contains) == 3


class TestL2Dependencies:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["cpp"])
        self.l2 = self.results["L2_dependencies"]

    def test_namespace_dependency(self) -> None:
        deps = {
            (e.source_fqn.split("/")[-1], e.target_fqn.split("/")[-1])
            for e in self.l2.edges if e.edge_type == "DEPENDS_ON"
        }
        # main.cpp (app) includes shape.hpp (geometry)
        assert ("app", "geometry") in deps
