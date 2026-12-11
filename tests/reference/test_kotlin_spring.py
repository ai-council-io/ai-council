"""Snapshot test: L1-L10 analysis on the Kotlin Spring + JPA reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "kotlin_spring"
PROJECT_ID = "shop_kotlin"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["kotlin"])
        self.l1 = self.results["L1_structure"]

    def test_expected_packages(self) -> None:
        pkgs = {n.properties["name"] for n in self.l1.nodes if n.label == "KotlinPackage"}
        assert pkgs == {
            "com", "com.shop", "com.shop.model",
            "com.shop.repository", "com.shop.service", "com.shop.web",
        }

    def test_kotlin_file_count(self) -> None:
        assert len([n for n in self.l1.nodes if n.label == "KotlinFile"]) == 7


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["kotlin"])
        self.l3 = self.results["L3_metrics"]

    def test_expected_classes(self) -> None:
        names = {n.properties["name"] for n in self.l3.nodes if n.label == "Class"}
        assert names == {
            "Application", "User", "Order", "OrderRepository",
            "OrderService", "OrderServiceImpl", "OrderController",
        }

    def test_interface_flag(self) -> None:
        iface = next(n for n in self.l3.nodes if n.properties.get("name") == "OrderService")
        assert iface.properties["is_interface"] is True

    def test_implements_edge(self) -> None:
        implements = [e for e in self.l3.edges if e.edge_type == "IMPLEMENTS"]
        assert any(e.target_fqn.endswith("com.shop.service.OrderService") for e in implements)

    def test_top_level_main_function(self) -> None:
        # ``fun main(...)`` is a top-level function, not a method.
        main = next(
            n for n in self.l3.nodes
            if n.label == "Function" and n.properties["name"] == "main"
        )
        assert main.properties["is_method"] is False

    def test_method_complexity(self) -> None:
        compute = next(
            n for n in self.l3.nodes
            if n.label == "Function"
            and n.properties["name"] == "computeRevenue"
            and n.properties["cyclomatic_complexity"] > 1
        )
        # base 1 + for + if => 3
        assert compute.properties["cyclomatic_complexity"] == 3


class TestDataLayer:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["kotlin"])
        self.dl = self.results["data_layer"]

    def test_jpa_tables(self) -> None:
        tables = {n.properties["name"] for n in self.dl.nodes if n.label == "Table"}
        assert tables == {"users", "orders"}

    def test_maps_to_and_references(self) -> None:
        maps_to = [e for e in self.dl.edges if e.edge_type == "MAPS_TO"]
        references = [e for e in self.dl.edges if e.edge_type == "REFERENCES"]
        assert len(maps_to) == 2
        assert any(e.properties.get("column") == "user_id" for e in references)
