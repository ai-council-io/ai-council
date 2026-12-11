"""Snapshot test: L1-L10 analysis on the PHP bookshop Clean Architecture reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "php_clean_arch"
PROJECT_ID = "bookshop_php"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(
            REFERENCE_PROJECT, PROJECT_ID, ["php"],
            layers=["L1_structure"],
        )
        self.l1 = self.results["L1_structure"]

    def test_expected_namespaces(self) -> None:
        ns_names = {n.properties["name"] for n in self.l1.nodes if n.label == "PHPNamespace"}
        expected = {
            "Bookshop",
            "Bookshop\\Domain",
            "Bookshop\\Domain\\Model",
            "Bookshop\\Domain\\Port",
            "Bookshop\\Application",
            "Bookshop\\Infrastructure",
            "Bookshop\\Infrastructure\\Entity",
            "Bookshop\\Api",
        }
        assert expected == ns_names

    def test_php_file_count(self) -> None:
        php_files = [n for n in self.l1.nodes if n.label == "PHPFile"]
        # 3 models + 3 interfaces + 2 use cases + 3 repos + 1 controller + 3 entities = 15
        assert len(php_files) == 15

    def test_file_count(self) -> None:
        file_nodes = [n for n in self.l1.nodes if n.label == "File"]
        assert len(file_nodes) == 15

    def test_declares_strict_types(self) -> None:
        php_files = [n for n in self.l1.nodes if n.label == "PHPFile"]
        for f in php_files:
            assert f.properties["declares_strict"] is True, (
                f"{f.properties['name']} should declare strict_types"
            )

    def test_mapped_to_edges(self) -> None:
        mapped = [e for e in self.l1.edges if e.edge_type == "MAPPED_TO"]
        # 15 PHPFile→File + namespace→directory mappings
        php_file_mapped = [e for e in mapped if "php_file" in e.source_fqn]
        assert len(php_file_mapped) == 15

    def test_namespace_hierarchy(self) -> None:
        contains = [
            e for e in self.l1.edges
            if e.edge_type == "CONTAINS"
            and "php_namespace" in e.source_fqn
            and "php_namespace" in e.target_fqn
        ]
        # Bookshop→Domain, Bookshop→Application, Bookshop→Infrastructure, Bookshop→Api
        # Domain→Model, Domain→Port, Infrastructure→Entity
        assert len(contains) == 7

    def test_namespace_contains_files(self) -> None:
        contains = [
            e for e in self.l1.edges
            if e.edge_type == "CONTAINS"
            and "php_namespace" in e.source_fqn
            and "php_file" in e.target_fqn
        ]
        assert len(contains) == 15

    def test_metadata(self) -> None:
        assert "namespace_fqns" in self.l1.metadata
        assert "file_fqns" in self.l1.metadata
        assert len(self.l1.metadata["namespace_fqns"]) == 8
        assert len(self.l1.metadata["file_fqns"]) == 15


class TestL2Dependencies:
    def setup_method(self) -> None:
        self.results = run_analysis(
            REFERENCE_PROJECT, PROJECT_ID, ["php"],
            layers=["L1_structure", "L2_dependencies"],
        )
        self.l2 = self.results["L2_dependencies"]

    def test_internal_imports_exist(self) -> None:
        internal = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS" and not e.properties.get("is_external")
        ]
        assert len(internal) > 0

    def test_ports_import_models(self) -> None:
        """Port interfaces import domain models."""
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and "UserRepositoryInterface" in e.source_fqn
            and "User" in e.target_fqn
        ]
        assert len(imports) == 1

    def test_infrastructure_imports_ports(self) -> None:
        """InMemory repos import both model and port."""
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and "InMemoryUserRepository" in e.source_fqn
        ]
        assert len(imports) >= 2  # User + UserRepositoryInterface

    def test_depends_on_edges(self) -> None:
        depends = [e for e in self.l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) > 0

    def test_api_depends_on_application(self) -> None:
        depends = [
            e for e in self.l2.edges
            if e.edge_type == "DEPENDS_ON"
            and "Api" in e.source_fqn
            and "Application" in e.target_fqn
        ]
        assert len(depends) == 1

    def test_coupling_metrics_exist(self) -> None:
        ns_nodes = [n for n in self.l2.nodes if n.label == "PHPNamespace"]
        has_metrics = [n for n in ns_nodes if "instability" in n.properties]
        assert len(has_metrics) > 0


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(
            REFERENCE_PROJECT, PROJECT_ID, ["php"],
            layers=["L1_structure", "L2_dependencies", "L3_metrics"],
        )
        self.l3 = self.results["L3_metrics"]

    def test_class_count(self) -> None:
        classes = [n for n in self.l3.nodes if n.label == "Class"]
        # 3 models + 3 interfaces + 2 use cases + 3 repos + 1 controller + 3 entities = 15
        assert len(classes) == 15

    def test_class_names(self) -> None:
        names = {n.properties["name"] for n in self.l3.nodes if n.label == "Class"}
        expected = {
            "User", "Book", "Order",
            "UserRepositoryInterface", "BookRepositoryInterface",
            "OrderRepositoryInterface",
            "CreateOrderUseCase", "ListBooksUseCase",
            "InMemoryUserRepository", "InMemoryBookRepository",
            "InMemoryOrderRepository",
            "OrderController",
            "UserEntity", "BookEntity", "OrderEntity",
        }
        assert names == expected

    def test_interfaces_detected(self) -> None:
        ifaces = [
            n for n in self.l3.nodes
            if n.label == "Class" and n.properties.get("is_interface")
        ]
        names = {n.properties["name"] for n in ifaces}
        assert names == {
            "UserRepositoryInterface",
            "BookRepositoryInterface",
            "OrderRepositoryInterface",
        }

    def test_implements_edges(self) -> None:
        implements = [e for e in self.l3.edges if e.edge_type == "IMPLEMENTS"]
        # 3 InMemory repos implement their interfaces
        assert len(implements) == 3
        for e in implements:
            assert "InMemory" in e.source_fqn
            assert "Interface" in e.target_fqn

    def test_defines_edges(self) -> None:
        defines = [e for e in self.l3.edges if e.edge_type == "DEFINES"]
        # 15 classes × 2 DEFINES each (logical PHPFile→Class + physical File→Class)
        assert len(defines) == 30
        logical = [e for e in defines if "::php_file/" in e.source_fqn]
        physical = [e for e in defines if "::file/" in e.source_fqn]
        assert len(logical) == 15
        assert len(physical) == 15
        for e in defines:
            assert "php_class" in e.target_fqn

    def test_has_method_edges(self) -> None:
        has_method = [e for e in self.l3.edges if e.edge_type == "HAS_METHOD"]
        # All classes have methods
        assert len(has_method) > 0

    def test_order_has_methods(self) -> None:
        has_method = [
            e for e in self.l3.edges
            if e.edge_type == "HAS_METHOD"
            and e.source_fqn.endswith("Model.Order")
        ]
        method_names = {e.target_fqn.rsplit(".", 1)[-1] for e in has_method}
        assert "__construct" in method_names
        assert "addItem" in method_names
        assert "getTotal" in method_names

    def test_metrics_on_functions(self) -> None:
        functions = [n for n in self.l3.nodes if n.label == "Function"]
        assert len(functions) > 0
        for f in functions:
            assert "cyclomatic_complexity" in f.properties
            assert "params_count" in f.properties
            assert "loc" in f.properties

    def test_class_fqn_format(self) -> None:
        classes = [n for n in self.l3.nodes if n.label == "Class"]
        for c in classes:
            assert c.fqn.startswith(f"{PROJECT_ID}::php_class/")

    def test_create_order_complexity(self) -> None:
        """CreateOrderUseCase.execute has meaningful complexity."""
        execute_funcs = [
            f for f in self.l3.nodes
            if f.label == "Function"
            and "CreateOrderUseCase.execute" in f.fqn
        ]
        assert len(execute_funcs) == 1
        cc = execute_funcs[0].properties["cyclomatic_complexity"]
        assert cc >= 3  # at least if + foreach + if


class TestL5Patterns:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l5 = self.results["L5_patterns"]

    def test_repository_patterns_detected(self) -> None:
        """3 Repository patterns: Book, Order, User RepositoryInterface."""
        repos = [n for n in self.l5.nodes if n.properties["type"] == "repository"]
        assert len(repos) == 3

    def test_repository_confidence(self) -> None:
        repos = [n for n in self.l5.nodes if n.properties["type"] == "repository"]
        for r in repos:
            assert r.properties["confidence"] >= 0.7

    def test_implements_pattern_edges(self) -> None:
        impl_edges = [e for e in self.l5.edges if e.edge_type == "IMPLEMENTS_PATTERN"]
        # 3 repos × 2 (interface + impl) = 6
        assert len(impl_edges) == 6

    def test_pattern_count_metadata(self) -> None:
        assert self.l5.metadata["pattern_count"] == 3
        assert self.l5.metadata["pattern_types"]["repository"] == 3


class TestL6Conventions:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l6 = self.results["L6_conventions"]

    def test_all_naming_compliant(self) -> None:
        assert self.l6.metadata["naming_style_score"] == 1.0

    def test_class_and_function_counts(self) -> None:
        assert self.l6.metadata["class_count"] == 15
        assert self.l6.metadata["function_count"] == 24

    def test_class_nodes_pascal_case(self) -> None:
        class_nodes = [n for n in self.l6.nodes if n.label == "Class"]
        assert len(class_nodes) == 15
        for n in class_nodes:
            assert n.properties["naming_style"] == "PascalCase"
            assert n.properties["naming_compliant"] is True

    def test_function_naming_compliant(self) -> None:
        func_nodes = [n for n in self.l6.nodes if n.label == "Function"]
        for n in func_nodes:
            assert n.properties["naming_compliant"] is True

    def test_namespace_aggregation(self) -> None:
        ns_nodes = [n for n in self.l6.nodes if n.label == "PHPNamespace"]
        assert len(ns_nodes) == 1
        assert ns_nodes[0].properties["style_consistency"] == "high"


class TestL4Architecture:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l4 = self.results["L4_architecture"]

    def test_architecture_style(self) -> None:
        style = self.l4.metadata["architecture_style"]
        assert style in ("clean", "layered")

    def test_arch_groups_created(self) -> None:
        groups = [n for n in self.l4.nodes if n.label == "ArchGroup"]
        assert len(groups) >= 4  # Domain, Application, Infrastructure, Api
        names = {n.properties["name"].lower() for n in groups}
        assert "domain" in names
        assert "application" in names or "api" in names

    def test_belongs_to_edges(self) -> None:
        belongs = [e for e in self.l4.edges if e.edge_type == "BELONGS_TO"]
        assert len(belongs) >= 4

    def test_allowed_dependency_edges(self) -> None:
        allowed = [e for e in self.l4.edges if e.edge_type == "ALLOWED_DEPENDENCY"]
        assert len(allowed) >= 3

    def test_components_in_metadata(self) -> None:
        assert "components" in self.l4.metadata
        assert len(self.l4.metadata["components"]) >= 4


class TestL7DDD:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l7 = self.results["L7_ddd"]

    def test_single_bounded_context(self) -> None:
        assert self.l7.metadata["bounded_context_count"] == 1

    def test_three_aggregates(self) -> None:
        assert self.l7.metadata["aggregate_count"] == 3
        assert set(self.l7.metadata["aggregates"]) == {"User", "Book", "Order"}

    def test_entities_and_ports(self) -> None:
        assert self.l7.metadata["entity_count"] == 3
        assert self.l7.metadata["port_count"] == 3

    def test_no_events(self) -> None:
        assert self.l7.metadata["domain_event_count"] == 0

    def test_nodes_and_edges(self) -> None:
        bc_nodes = [n for n in self.l7.nodes if n.label == "BoundedContext"]
        agg_nodes = [n for n in self.l7.nodes if n.label == "Aggregate"]
        assert len(bc_nodes) == 1
        assert len(agg_nodes) == 3


class TestL8Smells:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l8 = self.results["L8_smells"]

    def test_no_god_class(self) -> None:
        gods = [n for n in self.l8.nodes if n.properties.get("smell_type") == "god_class"]
        assert len(gods) == 0

    def test_no_long_method(self) -> None:
        longs = [n for n in self.l8.nodes if n.properties.get("smell_type") == "long_method"]
        assert len(longs) == 0

    def test_metadata_exists(self) -> None:
        assert "smell_count" in self.l8.metadata
        assert "architecture_smell_count" in self.l8.metadata
        assert "code_smell_count" in self.l8.metadata


class TestL9Quality:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l8 = self.results["L8_smells"]
        self.l9 = self.results["L9_quality"]

    def test_quality_scores_exist(self) -> None:
        scores = self.l9.metadata["quality_scores"]
        assert "maintainability" in scores
        assert "reliability" in scores

    def test_reliability_is_the_share_no_architecture_smell_names(self) -> None:
        """One of eight production namespaces is named by an architecture smell: the betweenness
        hub detector names `Bookshop.Application`, the layer every other layer's dependency paths
        pass through. This test asserted a perfect 1.0 ("the bookshop has no architecture
        smells") from before that detector existed, and read 0.85 since — `1 - 0.15` per smell.
        """
        architecture = {
            n.fqn: n.properties["smell_type"] for n in self.l8.nodes
            if n.properties.get("category") == "architecture"
        }
        named = {
            e.target_fqn.split("::", 1)[1] for e in self.l8.edges
            if e.edge_type == "DETECTED_IN" and e.source_fqn in architecture
        }
        assert sorted(architecture.values()) == ["hub_dependency"]
        assert named == {"php_namespace/Bookshop.Application"}
        assert self.l9.metadata["quality_scores"]["reliability"] == round(7 / 8, 2)

    def test_no_cycle_or_violation(self) -> None:
        ff_nodes = [n for n in self.l9.nodes if n.label == "FitnessFunction"]
        cycle_ff = next(n for n in ff_nodes if "cyclic" in n.properties["name"].lower())
        viol_ff = next(n for n in ff_nodes if "layer" in n.properties["name"].lower())
        assert cycle_ff.properties["status"] == "pass"
        assert viol_ff.properties["status"] == "pass"

    def test_fitness_total(self) -> None:
        assert self.l9.metadata["fitness_total"] == 7


class TestL10Diagrams:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["php"])
        self.l10 = self.results["L10_diagrams"]

    def test_all_four_diagrams_generated(self) -> None:
        assert self.l10.metadata["diagram_count"] == 4
        assert set(self.l10.metadata["diagram_types"]) == {
            "dependency_graph", "layer_diagram", "class_diagram", "fitness_dashboard",
        }

    def test_dependency_graph_has_namespaces(self) -> None:
        graph = self.l10.metadata["diagrams"]["dependency_graph"]
        assert "graph LR" in graph

    def test_layer_diagram_has_layers(self) -> None:
        diagram = self.l10.metadata["diagrams"]["layer_diagram"]
        assert "graph TB" in diagram
        assert "domain" in diagram.lower()

    def test_class_diagram_has_interfaces(self) -> None:
        diagram = self.l10.metadata["diagrams"]["class_diagram"]
        assert "classDiagram" in diagram
        assert "<<interface>>" in diagram

    def test_fitness_dashboard_all_pass(self) -> None:
        dashboard = self.l10.metadata["diagrams"]["fitness_dashboard"]
        assert "| Status |" in dashboard

    def test_no_nodes_or_edges(self) -> None:
        assert len(self.l10.nodes) == 0
        assert len(self.l10.edges) == 0
