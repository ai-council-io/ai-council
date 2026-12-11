"""Snapshot test: L1-L10 analysis on the TypeScript bookshop Clean Architecture reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "ts_clean_arch"
PROJECT_ID = "bookshop_ts"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(
            REFERENCE_PROJECT, PROJECT_ID, ["typescript"],
            layers=["L1_structure"],
        )
        self.l1 = self.results["L1_structure"]

    def test_ts_package(self) -> None:
        pkgs = [n for n in self.l1.nodes if n.label == "TSPackage"]
        assert len(pkgs) == 1
        assert pkgs[0].properties["name"] == "@bookshop/root"
        assert pkgs[0].properties["qualified_name"] == "bookshop.root"
        assert pkgs[0].fqn == f"{PROJECT_ID}::ts_package/bookshop.root"

    def test_ts_module_count(self) -> None:
        modules = [n for n in self.l1.nodes if n.label == "TSModule"]
        # 13 .ts files
        assert len(modules) == 13

    def test_file_count(self) -> None:
        files = [n for n in self.l1.nodes if n.label == "File"]
        assert len(files) == 13

    def test_expected_module_names(self) -> None:
        names = {m.properties["name"] for m in self.l1.nodes if m.label == "TSModule"}
        expected = {
            "domain.model.user", "domain.model.book", "domain.model.order",
            "domain.model.index",
            "domain.port.user-repository", "domain.port.book-repository",
            "domain.port.order-repository",
            "application.create-order", "application.list-books",
            "infrastructure.in-memory-user-repo",
            "infrastructure.in-memory-book-repo",
            "infrastructure.in-memory-order-repo",
            "api.routes",
        }
        assert names == expected

    def test_barrel_detection(self) -> None:
        modules = {m.properties["name"]: m for m in self.l1.nodes if m.label == "TSModule"}
        assert modules["domain.model.index"].properties["is_barrel"] is True
        assert modules["domain.model.user"].properties["is_barrel"] is False

    def test_module_fqn_format(self) -> None:
        modules = [n for n in self.l1.nodes if n.label == "TSModule"]
        for m in modules:
            assert m.fqn.startswith(f"{PROJECT_ID}::ts_module/")

    def test_directory_nodes(self) -> None:
        dirs = {n.properties["path"] for n in self.l1.nodes if n.label == "Directory"}
        assert "src" in dirs
        assert "src/domain" in dirs
        assert "src/domain/model" in dirs
        assert "src/api" in dirs

    def test_contains_module_edges(self) -> None:
        contains = [
            e for e in self.l1.edges
            if e.edge_type == "CONTAINS"
            and "ts_package" in e.source_fqn
            and "ts_module" in e.target_fqn
        ]
        assert len(contains) == 13

    def test_mapped_to_edges(self) -> None:
        mapped = [
            e for e in self.l1.edges
            if e.edge_type == "MAPPED_TO" and "ts_module" in e.source_fqn
        ]
        assert len(mapped) == 13

    def test_metadata(self) -> None:
        assert len(self.l1.metadata["module_fqns"]) == 13
        assert self.l1.metadata["package_name"] == "bookshop.root"


class TestL2Dependencies:
    def setup_method(self) -> None:
        self.results = run_analysis(
            REFERENCE_PROJECT, PROJECT_ID, ["typescript"],
            layers=["L1_structure", "L2_dependencies"],
        )
        self.l2 = self.results["L2_dependencies"]

    def test_all_imports_internal(self) -> None:
        imports = [e for e in self.l2.edges if e.edge_type == "IMPORTS"]
        external = [e for e in imports if e.properties.get("is_external")]
        assert len(external) == 0
        assert len(imports) == 21

    def test_order_imports_user_and_book(self) -> None:
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and "domain.model.order" in e.source_fqn
            and e.source_fqn.endswith("domain.model.order")
        ]
        assert len(imports) == 2
        targets = {e.target_fqn.split("/")[-1] for e in imports}
        assert "domain.model.user" in targets
        assert "domain.model.book" in targets

    def test_barrel_reexports(self) -> None:
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and "domain.model.index" in e.source_fqn
        ]
        assert len(imports) == 3
        assert all(e.properties["import_type"] == "reexport" for e in imports)

    def test_application_imports_domain(self) -> None:
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and "application.create-order" in e.source_fqn
        ]
        assert len(imports) == 4

    def test_infrastructure_imports_domain(self) -> None:
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and "infrastructure" in e.source_fqn
        ]
        # 3 repos × 2 imports each = 6
        assert len(imports) == 6

    def test_depends_on_count(self) -> None:
        depends = [e for e in self.l2.edges if e.edge_type == "DEPENDS_ON"]
        # application→domain, infrastructure→domain, api→application
        assert len(depends) == 3

    def test_api_depends_on_application(self) -> None:
        depends = [
            e for e in self.l2.edges
            if e.edge_type == "DEPENDS_ON"
            and "api" in e.source_fqn
            and "application" in e.target_fqn
        ]
        assert len(depends) == 1

    def test_infrastructure_depends_on_domain(self) -> None:
        depends = [
            e for e in self.l2.edges
            if e.edge_type == "DEPENDS_ON"
            and "infrastructure" in e.source_fqn
            and "domain" in e.target_fqn
        ]
        assert len(depends) == 1
        assert depends[0].properties["weight"] == 6


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(
            REFERENCE_PROJECT, PROJECT_ID, ["typescript"],
            layers=["L1_structure", "L2_dependencies", "L3_metrics"],
        )
        self.l3 = self.results["L3_metrics"]

    def test_class_and_interface_count(self) -> None:
        classes = [n for n in self.l3.nodes if n.label == "Class"]
        # 7 interfaces (User, Book, Order, 3 repos, 1 barrel re-export Order)
        # 5 classes (2 use cases, 3 InMemory repos)
        # Total depends on what the regex picks up
        assert len(classes) >= 5  # At least the 5 concrete classes

    def test_interfaces_detected(self) -> None:
        ifaces = [
            n for n in self.l3.nodes
            if n.label == "Class" and n.properties.get("is_interface")
        ]
        iface_names = {n.properties["name"] for n in ifaces}
        # Domain model interfaces + port interfaces
        assert "UserRepository" in iface_names
        assert "BookRepository" in iface_names
        assert "OrderRepository" in iface_names

    def test_concrete_classes(self) -> None:
        classes = [
            n for n in self.l3.nodes
            if n.label == "Class" and not n.properties.get("is_interface")
        ]
        names = {n.properties["name"] for n in classes}
        assert "CreateOrderUseCase" in names
        assert "ListBooksUseCase" in names
        assert "InMemoryUserRepository" in names

    def test_implements_edges(self) -> None:
        implements = [e for e in self.l3.edges if e.edge_type == "IMPLEMENTS"]
        # 3 InMemory repos implement their interfaces
        assert len(implements) == 3
        for e in implements:
            assert "InMemory" in e.source_fqn

    def test_defines_edges(self) -> None:
        defines = [e for e in self.l3.edges if e.edge_type == "DEFINES"]
        assert len(defines) > 0

    def test_has_method_edges(self) -> None:
        has_method = [e for e in self.l3.edges if e.edge_type == "HAS_METHOD"]
        assert len(has_method) > 0

    def test_top_level_functions(self) -> None:
        funcs = [
            n for n in self.l3.nodes
            if n.label == "Function" and not n.properties.get("is_method")
        ]
        names = {f.properties["name"] for f in funcs}
        # routes.ts has createOrderHandler and listBooksHandler
        # order.ts has calculateTotal
        assert "calculateTotal" in names
        assert "createOrderHandler" in names
        assert "listBooksHandler" in names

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
            assert c.fqn.startswith(f"{PROJECT_ID}::ts_class/")


class TestL5Patterns:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l5 = self.results["L5_patterns"]

    def test_repository_patterns_detected(self) -> None:
        """3 Repository patterns: BookRepository, OrderRepository, UserRepository."""
        repos = [n for n in self.l5.nodes if n.properties["type"] == "repository"]
        assert len(repos) == 3

    def test_repository_confidence(self) -> None:
        repos = [n for n in self.l5.nodes if n.properties["type"] == "repository"]
        for r in repos:
            assert r.properties["confidence"] >= 0.5

    def test_implements_pattern_edges(self) -> None:
        impl_edges = [e for e in self.l5.edges if e.edge_type == "IMPLEMENTS_PATTERN"]
        # 3 repos × 2 (interface + impl) = 6
        assert len(impl_edges) == 6

    def test_pattern_count_metadata(self) -> None:
        assert self.l5.metadata["pattern_count"] == 3
        assert self.l5.metadata["pattern_types"]["repository"] == 3


class TestL6Conventions:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l6 = self.results["L6_conventions"]

    def test_all_naming_compliant(self) -> None:
        assert self.l6.metadata["naming_style_score"] == 1.0

    def test_class_and_function_counts(self) -> None:
        assert self.l6.metadata["class_count"] == 11
        assert self.l6.metadata["function_count"] == 13

    def test_type_hint_coverage(self) -> None:
        """TS has partial type hints from signatures."""
        assert self.l6.metadata["type_hint_coverage"] > 0.5

    def test_class_nodes_pascal_case(self) -> None:
        class_nodes = [n for n in self.l6.nodes if n.label == "Class"]
        assert len(class_nodes) == 11
        for n in class_nodes:
            assert n.properties["naming_compliant"] is True

    def test_function_naming_compliant(self) -> None:
        func_nodes = [n for n in self.l6.nodes if n.label == "Function"]
        for n in func_nodes:
            assert n.properties["naming_compliant"] is True

    def test_package_aggregation(self) -> None:
        pkg_nodes = [n for n in self.l6.nodes if n.label == "TSPackage"]
        assert len(pkg_nodes) == 1
        assert pkg_nodes[0].properties["style_consistency"] == "high"


class TestL4Architecture:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l4 = self.results["L4_architecture"]

    def test_architecture_style(self) -> None:
        assert self.l4.metadata["architecture_style"] == "clean"

    def test_four_arch_groups(self) -> None:
        groups = [n for n in self.l4.nodes if n.label == "ArchGroup"]
        assert len(groups) == 4
        names = {n.properties["name"] for n in groups}
        assert names == {"domain", "application", "infrastructure", "api"}

    def test_layer_classification(self) -> None:
        groups = {n.properties["name"]: n for n in self.l4.nodes if n.label == "ArchGroup"}
        assert groups["domain"].properties["layer_level"] == 0
        assert groups["application"].properties["layer_level"] == 1
        assert groups["infrastructure"].properties["layer_level"] == 2
        assert groups["api"].properties["layer_level"] == 3

    def test_belongs_to_edges(self) -> None:
        belongs = [e for e in self.l4.edges if e.edge_type == "BELONGS_TO"]
        assert len(belongs) == 4

    def test_no_violations(self) -> None:
        violations = [e for e in self.l4.edges if e.edge_type == "VIOLATES_DEPENDENCY"]
        assert len(violations) == 0

    def test_allowed_dependency_edges(self) -> None:
        allowed = [e for e in self.l4.edges if e.edge_type == "ALLOWED_DEPENDENCY"]
        assert len(allowed) == 6


class TestL7DDD:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l7 = self.results["L7_ddd"]

    def test_single_bounded_context(self) -> None:
        assert self.l7.metadata["bounded_context_count"] == 1

    def test_three_aggregates(self) -> None:
        assert self.l7.metadata["aggregate_count"] == 3
        assert set(self.l7.metadata["aggregates"]) == {"User", "Book", "Order"}

    def test_entities_and_ports(self) -> None:
        """TS interfaces in domain.model → entities, in domain.port → ports."""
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
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l8 = self.results["L8_smells"]

    def test_no_cyclic_dependencies(self) -> None:
        cycles = [n for n in self.l8.nodes if n.properties.get("smell_type") == "cyclic_dependency"]
        assert len(cycles) == 0

    def test_no_god_class(self) -> None:
        gods = [n for n in self.l8.nodes if n.properties.get("smell_type") == "god_class"]
        assert len(gods) == 0

    def test_no_layer_violations(self) -> None:
        violations = [n for n in self.l8.nodes if n.properties.get("smell_type") == "layer_violation"]
        assert len(violations) == 0

    def test_metadata_exists(self) -> None:
        assert "smell_count" in self.l8.metadata
        assert self.l8.metadata["code_smell_count"] == 0


class TestL9Quality:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l9 = self.results["L9_quality"]

    def test_all_fitness_pass(self) -> None:
        """TS bookshop is clean → all fitness functions pass."""
        assert self.l9.metadata["fitness_pass_rate"] == 1.0
        assert self.l9.metadata["fitness_fail"] == 0

    def test_reliability_perfect(self) -> None:
        assert self.l9.metadata["quality_scores"]["reliability"] == 1.0

    def test_maintainability_high(self) -> None:
        assert self.l9.metadata["quality_scores"]["maintainability"] > 0.7

    def test_quality_assessment_nodes(self) -> None:
        qa_nodes = [n for n in self.l9.nodes if n.label == "QualityAssessment"]
        assert len(qa_nodes) >= 6

    def test_fitness_function_nodes(self) -> None:
        ff_nodes = [n for n in self.l9.nodes if n.label == "FitnessFunction"]
        assert len(ff_nodes) == 7


class TestL10Diagrams:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["typescript"])
        self.l10 = self.results["L10_diagrams"]

    def test_all_four_diagrams_generated(self) -> None:
        assert self.l10.metadata["diagram_count"] == 4
        assert set(self.l10.metadata["diagram_types"]) == {
            "dependency_graph", "layer_diagram", "class_diagram", "fitness_dashboard",
        }

    def test_dependency_graph_has_packages(self) -> None:
        graph = self.l10.metadata["diagrams"]["dependency_graph"]
        assert "graph LR" in graph

    def test_layer_diagram_clean(self) -> None:
        """TS bookshop has no violations."""
        diagram = self.l10.metadata["diagrams"]["layer_diagram"]
        assert "graph TB" in diagram
        assert "VIOLATION" not in diagram

    def test_class_diagram_has_interfaces(self) -> None:
        diagram = self.l10.metadata["diagrams"]["class_diagram"]
        assert "classDiagram" in diagram
        assert "<<interface>>" in diagram

    def test_fitness_dashboard_all_pass(self) -> None:
        dashboard = self.l10.metadata["diagrams"]["fitness_dashboard"]
        assert "| Status |" in dashboard
        assert "**7/7 passing**" in dashboard

    def test_no_nodes_or_edges(self) -> None:
        assert len(self.l10.nodes) == 0
        assert len(self.l10.edges) == 0
