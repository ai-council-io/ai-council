"""Snapshot test: L1-L10 analysis on the C# Entity Framework reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "csharp_efcore"
PROJECT_ID = "shop_csharp"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["csharp"])
        self.l1 = self.results["L1_structure"]

    def test_expected_namespaces(self) -> None:
        ns = {n.properties["name"] for n in self.l1.nodes if n.label == "CSharpNamespace"}
        assert ns == {"Shop", "Shop.Models", "Shop.Data", "Shop.Services"}

    def test_csharp_file_count(self) -> None:
        assert len([n for n in self.l1.nodes if n.label == "CSharpFile"]) == 4

    def test_namespace_hierarchy(self) -> None:
        contains = [
            e for e in self.l1.edges
            if e.edge_type == "CONTAINS"
            and "csharp_namespace" in e.source_fqn
            and "csharp_namespace" in e.target_fqn
        ]
        # Shop -> Models, Shop -> Data, Shop -> Services
        assert len(contains) == 3


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["csharp"])
        self.l3 = self.results["L3_metrics"]

    def test_expected_classes(self) -> None:
        names = {n.properties["name"] for n in self.l3.nodes if n.label == "Class"}
        assert names == {"ShopContext", "Order", "User", "IOrderService", "OrderService"}

    def test_interface_flag(self) -> None:
        iface = next(n for n in self.l3.nodes if n.properties.get("name") == "IOrderService")
        assert iface.properties["is_interface"] is True

    def test_implements_edge(self) -> None:
        implements = [e for e in self.l3.edges if e.edge_type == "IMPLEMENTS"]
        assert any(e.target_fqn.endswith("Shop.Services.IOrderService") for e in implements)

    def test_method_complexity(self) -> None:
        compute = next(
            n for n in self.l3.nodes
            if n.label == "Function" and n.properties["name"] == "ComputeRevenue"
        )
        # base 1 + foreach + if => 3
        assert compute.properties["cyclomatic_complexity"] == 3


class TestDataLayer:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["csharp"])
        self.dl = self.results["data_layer"]

    def test_entity_framework_tables(self) -> None:
        tables = {n.properties["name"] for n in self.dl.nodes if n.label == "Table"}
        # "Orders" from DbSet name, "users" from [Table("users")]
        assert tables == {"Orders", "users"}

    def test_maps_to_and_references(self) -> None:
        maps_to = [e for e in self.dl.edges if e.edge_type == "MAPS_TO"]
        references = [e for e in self.dl.edges if e.edge_type == "REFERENCES"]
        assert len(maps_to) == 2
        assert len(references) >= 1
