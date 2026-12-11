"""Snapshot test: L1-L10 analysis on the bookshop Clean Architecture reference project."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.runner import run_analysis

REFERENCE_PROJECT = Path(__file__).parent / "projects" / "python_clean_arch"
PROJECT_ID = "bookshop"


class TestL1Structure:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l1 = self.results["L1_structure"]

    def test_expected_packages(self) -> None:
        pkg_names = {n.properties["name"] for n in self.l1.nodes if n.label == "PythonPackage"}
        expected = {
            "src.bookshop",
            "src.bookshop.domain",
            "src.bookshop.application",
            "src.bookshop.infrastructure",
            "src.bookshop.api",
        }
        assert expected == pkg_names

    def test_expected_modules(self) -> None:
        mod_names = {n.properties["name"] for n in self.l1.nodes if n.label == "PythonModule"}
        expected = {
            "src.bookshop.domain.models",
            "src.bookshop.domain.ports",
            "src.bookshop.application.use_cases",
            "src.bookshop.infrastructure.persistence",
            "src.bookshop.infrastructure.db_models",
            "src.bookshop.api.routes",
        }
        assert expected == mod_names

    def test_file_count(self) -> None:
        file_nodes = [n for n in self.l1.nodes if n.label == "File"]
        # 5 __init__.py + 6 modules = 11 files
        assert len(file_nodes) == 11

    def test_all_packages_have_init(self) -> None:
        pkg_nodes = [n for n in self.l1.nodes if n.label == "PythonPackage"]
        for pkg in pkg_nodes:
            assert pkg.properties["has_init"] is True

    def test_mapped_to_edges(self) -> None:
        mapped = [e for e in self.l1.edges if e.edge_type == "MAPPED_TO"]
        # 6 modules → 6 files, 5 packages → 5 directories = 11
        assert len(mapped) == 11

    def test_package_hierarchy(self) -> None:
        contains = [
            e for e in self.l1.edges
            if e.edge_type == "CONTAINS"
            and "python_package" in e.source_fqn
            and "python_package" in e.target_fqn
        ]
        # src.bookshop → domain, application, infrastructure, api (4 edges)
        assert len(contains) == 4
        sources = {e.source_fqn for e in contains}
        assert sources == {f"{PROJECT_ID}::python_package/src.bookshop"}


class TestL2Dependencies:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l2 = self.results["L2_dependencies"]

    def test_internal_imports_exist(self) -> None:
        internal = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS" and not e.properties.get("is_external")
        ]
        assert len(internal) > 0

    def test_external_imports_exist(self) -> None:
        external = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS" and e.properties.get("is_external")
        ]
        # dataclasses, abc are external
        assert len(external) > 0

    def test_domain_models_imported_by_ports(self) -> None:
        """ports.py imports from domain.models."""
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and e.source_fqn == f"{PROJECT_ID}::python_module/src.bookshop.domain.ports"
            and "models" in e.target_fqn
        ]
        assert len(imports) == 1

    def test_api_imports_from_application(self) -> None:
        """routes.py imports from application.use_cases."""
        imports = [
            e for e in self.l2.edges
            if e.edge_type == "IMPORTS"
            and e.source_fqn == f"{PROJECT_ID}::python_module/src.bookshop.api.routes"
            and "use_cases" in e.target_fqn
        ]
        assert len(imports) == 1


class TestDependsOnAndCycles:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l2 = self.results["L2_dependencies"]

    def test_depends_on_edges_exist(self) -> None:
        depends = [e for e in self.l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) > 0

    def test_api_depends_on_application(self) -> None:
        depends = [
            e for e in self.l2.edges
            if e.edge_type == "DEPENDS_ON"
            and "api" in e.source_fqn
            and "application" in e.target_fqn
        ]
        assert len(depends) == 1

    def test_cycle_application_infrastructure(self) -> None:
        """Detect the intentional cycle: application ↔ infrastructure."""
        depends = [e for e in self.l2.edges if e.edge_type == "DEPENDS_ON"]
        app_to_infra = [
            e for e in depends
            if "application" in e.source_fqn and "infrastructure" in e.target_fqn
        ]
        infra_to_app = [
            e for e in depends
            if "infrastructure" in e.source_fqn and "application" in e.target_fqn
        ]
        assert len(app_to_infra) == 1, "Expected application → infrastructure dependency"
        assert len(infra_to_app) == 1, "Expected infrastructure → application dependency (cycle)"


class TestCouplingMetrics:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l2 = self.results["L2_dependencies"]
        self.pkg_metrics: dict[str, dict] = {}
        for node in self.l2.nodes:
            if node.label == "PythonPackage":
                # Extract dotted name from FQN: "proj::python_package/src.bookshop.domain" → "src.bookshop.domain"
                parts = node.fqn.split("/", 1)
                if len(parts) == 2:
                    self.pkg_metrics[parts[1]] = node.properties

    def test_domain_is_stable(self) -> None:
        """Domain should have Ca > 0, Ce = 0 (depends on nothing internal)."""
        domain = self.pkg_metrics.get("src.bookshop.domain", {})
        assert domain.get("afferent_coupling", 0) > 0
        # domain imports from external (abc, dataclasses) but no internal packages
        assert domain.get("efferent_coupling", 0) == 0
        assert domain.get("instability", 1.0) == 0.0

    def test_api_is_unstable(self) -> None:
        """API depends on application but nothing depends on API."""
        api = self.pkg_metrics.get("src.bookshop.api", {})
        assert api.get("efferent_coupling", 0) > 0
        assert api.get("afferent_coupling", -1) == 0
        assert api.get("instability", 0.0) == 1.0

    def test_all_packages_have_metrics(self) -> None:
        """Every package carries its couplings; `instability` only where it is defined.

        Ce / (Ca + Ce) has no value for a package with no dependency edge at all — the root
        `src.bookshop` here — and L2 leaves it ABSENT rather than writing 0.0: a zero read as
        "maximally stable" on 2 804 packages that simply had no edges
        (`knowledge/note/c8d6f6905b89488fb37674204dfcb63c`). This test asserted a number on every
        package from before that fix.
        """
        expected_packages = {
            "src.bookshop",
            "src.bookshop.domain",
            "src.bookshop.application",
            "src.bookshop.infrastructure",
            "src.bookshop.api",
        }
        for pkg in expected_packages:
            assert pkg in self.pkg_metrics, f"Missing metrics for {pkg}"
            props = self.pkg_metrics[pkg]
            assert "afferent_coupling" in props
            assert "efferent_coupling" in props
            has_edges = props["afferent_coupling"] + props["efferent_coupling"] > 0
            assert ("instability" in props) == has_edges, f"{pkg}: {props}"
        assert "instability" not in self.pkg_metrics["src.bookshop"], "the root has no edge to divide by"


class TestL3Metrics:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l3 = self.results["L3_metrics"]
        self.classes = [n for n in self.l3.nodes if n.label == "Class"]
        self.functions = [n for n in self.l3.nodes if n.label == "Function"]

    def test_class_count(self) -> None:
        """15 classes: User, Book, Order, 3 ABCs, CreateOrder, ListBooks, 3 InMemory, Base, 3 *Table."""
        assert len(self.classes) == 15

    def test_expected_class_names(self) -> None:
        names = {c.properties["name"] for c in self.classes}
        expected = {
            "User", "Book", "Order",
            "UserRepository", "BookRepository", "OrderRepository",
            "CreateOrder", "ListBooks",
            "InMemoryUserRepository", "InMemoryBookRepository", "InMemoryOrderRepository",
            "Base", "UserTable", "BookTable", "OrderTable",
        }
        assert expected == names

    def test_abc_classes_are_abstract(self) -> None:
        abc_names = {"UserRepository", "BookRepository", "OrderRepository"}
        for cls in self.classes:
            if cls.properties["name"] in abc_names:
                assert cls.properties["is_abstract"] is True, (
                    f"{cls.properties['name']} should be abstract"
                )

    def test_concrete_classes_not_abstract(self) -> None:
        concrete = {"User", "Book", "Order", "CreateOrder", "ListBooks",
                     "InMemoryUserRepository", "InMemoryBookRepository", "InMemoryOrderRepository"}
        for cls in self.classes:
            if cls.properties["name"] in concrete:
                assert cls.properties["is_abstract"] is False, (
                    f"{cls.properties['name']} should not be abstract"
                )

    def test_implements_edges(self) -> None:
        """InMemory* repos implement *Repository ABCs via INHERITS (not direct ABC)."""
        inherits = [e for e in self.l3.edges if e.edge_type == "INHERITS"]
        pairs = {(e.source_fqn.split(".")[-1], e.target_fqn.split(".")[-1]) for e in inherits}
        expected = {
            ("InMemoryUserRepository", "UserRepository"),
            ("InMemoryBookRepository", "BookRepository"),
            ("InMemoryOrderRepository", "OrderRepository"),
        }
        assert expected.issubset(pairs)

    def test_abc_implements_edges(self) -> None:
        """*Repository classes IMPLEMENTS ABC."""
        implements = [e for e in self.l3.edges if e.edge_type == "IMPLEMENTS"]
        sources = {e.source_fqn.split(".")[-1] for e in implements}
        assert {"UserRepository", "BookRepository", "OrderRepository"}.issubset(sources)

    def test_has_method_edges(self) -> None:
        has_method = [e for e in self.l3.edges if e.edge_type == "HAS_METHOD"]
        assert len(has_method) > 0
        # Each ABC has 2 abstract methods (exact match on class name suffix)
        for repo_name in ("UserRepository", "BookRepository", "OrderRepository"):
            repo_fqn_suffix = f"ports.{repo_name}"
            repo_methods = [
                e for e in has_method
                if e.source_fqn.endswith(repo_fqn_suffix) and "python_class" in e.source_fqn
            ]
            assert len(repo_methods) == 2, f"{repo_name} should have 2 methods"

    def test_top_level_functions(self) -> None:
        """routes.py has create_order_endpoint and list_books_endpoint."""
        top_funcs = [f for f in self.functions if not f.properties["is_method"]]
        top_names = {f.properties["name"] for f in top_funcs}
        assert "create_order_endpoint" in top_names
        assert "list_books_endpoint" in top_names

    def test_defines_edges(self) -> None:
        defines = [e for e in self.l3.edges if e.edge_type == "DEFINES"]
        assert len(defines) > 0
        # Each file defines its classes/functions
        routes_defines = [e for e in defines if "routes.py" in e.source_fqn]
        assert len(routes_defines) == 2  # 2 top-level functions

    def test_all_functions_have_metrics(self) -> None:
        for func in self.functions:
            props = func.properties
            assert "cyclomatic_complexity" in props, f"Missing CC for {func.fqn}"
            assert "cognitive_complexity" in props, f"Missing CogC for {func.fqn}"
            assert "params_count" in props, f"Missing params for {func.fqn}"
            assert "loc" in props, f"Missing loc for {func.fqn}"
            assert isinstance(props["cyclomatic_complexity"], int)
            assert isinstance(props["cognitive_complexity"], int)

    def test_all_classes_have_metrics(self) -> None:
        for cls in self.classes:
            props = cls.properties
            assert "methods_count" in props, f"Missing methods_count for {cls.fqn}"
            assert "complexity_avg" in props, f"Missing complexity_avg for {cls.fqn}"
            assert "loc" in props, f"Missing loc for {cls.fqn}"

    def test_class_fqn_format(self) -> None:
        for cls in self.classes:
            assert cls.fqn.startswith(f"{PROJECT_ID}::python_class/")

    def test_function_fqn_format(self) -> None:
        for func in self.functions:
            assert func.fqn.startswith(f"{PROJECT_ID}::python_function/")


class TestL5Patterns:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l5 = self.results["L5_patterns"]

    def test_repository_patterns_detected(self) -> None:
        """3 Repository patterns: UserRepository, BookRepository, OrderRepository."""
        repos = [n for n in self.l5.nodes if n.properties["type"] == "repository"]
        assert len(repos) == 3

    def test_repository_confidence(self) -> None:
        """Repositories have high confidence (naming + impl + methods)."""
        repos = [n for n in self.l5.nodes if n.properties["type"] == "repository"]
        for r in repos:
            assert r.properties["confidence"] >= 0.7

    def test_dependency_injection_detected(self) -> None:
        """CreateOrder and ListBooks use constructor injection."""
        di = [n for n in self.l5.nodes if n.properties["type"] == "dependency_injection"]
        assert len(di) == 2

    def test_implements_pattern_edges(self) -> None:
        """Each repository has interface + impl edges."""
        impl_edges = [e for e in self.l5.edges if e.edge_type == "IMPLEMENTS_PATTERN"]
        # 3 repos × 2 (interface + impl) + 2 DI consumers = 8
        assert len(impl_edges) == 8

    def test_pattern_count_metadata(self) -> None:
        assert self.l5.metadata["pattern_count"] == 5
        assert self.l5.metadata["pattern_types"]["repository"] == 3
        assert self.l5.metadata["pattern_types"]["dependency_injection"] == 2

    def test_no_false_positives(self) -> None:
        """No factory, singleton, observer, strategy patterns in this project."""
        for ptype in ("factory", "singleton", "observer", "strategy"):
            matches = [n for n in self.l5.nodes if n.properties["type"] == ptype]
            assert len(matches) == 0, f"Unexpected {ptype} pattern detected"


class TestL6Conventions:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l6 = self.results["L6_conventions"]

    def test_all_naming_compliant(self) -> None:
        assert self.l6.metadata["naming_style_score"] == 1.0

    def test_full_type_hint_coverage(self) -> None:
        assert self.l6.metadata["type_hint_coverage"] == 1.0

    def test_class_and_function_counts(self) -> None:
        assert self.l6.metadata["class_count"] == 15
        assert self.l6.metadata["function_count"] == 22

    def test_class_nodes_have_naming_props(self) -> None:
        class_nodes = [n for n in self.l6.nodes if n.label == "Class"]
        assert len(class_nodes) == 15
        for n in class_nodes:
            assert n.properties["naming_style"] == "PascalCase"
            assert n.properties["naming_compliant"] is True

    def test_function_nodes_have_type_hints(self) -> None:
        func_nodes = [n for n in self.l6.nodes if n.label == "Function"]
        assert len(func_nodes) == 22
        for n in func_nodes:
            assert "has_type_hints" in n.properties
            assert n.properties["has_type_hints"] is True

    def test_package_aggregation(self) -> None:
        pkg_nodes = [n for n in self.l6.nodes if n.label == "PythonPackage"]
        assert len(pkg_nodes) == 1
        assert pkg_nodes[0].properties["style_consistency"] == "high"

    def test_docstring_coverage_low(self) -> None:
        """Most entities lack docstrings in the reference project."""
        assert self.l6.metadata["docstring_coverage"] < 0.2


class TestL4Architecture:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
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

    def test_allowed_dependency_edges(self) -> None:
        allowed = [e for e in self.l4.edges if e.edge_type == "ALLOWED_DEPENDENCY"]
        # 4 layers → 6 allowed pairs (N > M)
        assert len(allowed) == 6

    def test_violation_application_to_infrastructure(self) -> None:
        """The intentional application→infrastructure dependency is a violation."""
        violations = [e for e in self.l4.edges if e.edge_type == "VIOLATES_DEPENDENCY"]
        assert len(violations) == 1
        assert violations[0].properties["source_name"] == "application"
        assert violations[0].properties["target_name"] == "infrastructure"

    def test_violation_count_in_metadata(self) -> None:
        assert self.l4.metadata["violation_count"] == 1


class TestL7DDD:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l7 = self.results["L7_ddd"]

    def test_single_bounded_context(self) -> None:
        assert self.l7.metadata["bounded_context_count"] == 1
        assert self.l7.metadata["bounded_contexts"] == ["bookshop"]

    def test_three_aggregates(self) -> None:
        assert self.l7.metadata["aggregate_count"] == 3
        assert set(self.l7.metadata["aggregates"]) == {"User", "Book", "Order"}

    def test_three_entities(self) -> None:
        assert self.l7.metadata["entity_count"] == 3
        assert set(self.l7.metadata["classification"]["entities"]) == {"User", "Book", "Order"}

    def test_three_ports(self) -> None:
        assert self.l7.metadata["port_count"] == 3
        ports = set(self.l7.metadata["classification"]["ports"])
        assert ports == {"UserRepository", "BookRepository", "OrderRepository"}

    def test_no_events_or_vos(self) -> None:
        assert self.l7.metadata["domain_event_count"] == 0
        assert self.l7.metadata["value_object_count"] == 0

    def test_aggregate_has_root_edges(self) -> None:
        has_root = [e for e in self.l7.edges if e.edge_type == "HAS_ROOT"]
        assert len(has_root) == 3

    def test_aggregate_belongs_to_context(self) -> None:
        belongs_to = [e for e in self.l7.edges if e.edge_type == "BELONGS_TO"]
        assert len(belongs_to) == 3
        for e in belongs_to:
            assert "bounded_context" in e.target_fqn


class TestL8Smells:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l8 = self.results["L8_smells"]

    def test_cyclic_dependency_detected(self) -> None:
        """The application↔infrastructure cycle should be detected."""
        cycle_smells = [
            n for n in self.l8.nodes
            if n.properties.get("smell_type") == "cyclic_dependency"
        ]
        assert len(cycle_smells) >= 1

    def test_layer_violation_detected(self) -> None:
        """The application→infrastructure layer violation should be detected."""
        violations = [
            n for n in self.l8.nodes
            if n.properties.get("smell_type") == "layer_violation"
        ]
        assert len(violations) == 1

    def test_no_god_class(self) -> None:
        gods = [n for n in self.l8.nodes if n.properties.get("smell_type") == "god_class"]
        assert len(gods) == 0

    def test_no_long_method(self) -> None:
        longs = [n for n in self.l8.nodes if n.properties.get("smell_type") == "long_method"]
        assert len(longs) == 0

    def test_detected_in_edges(self) -> None:
        detected = [e for e in self.l8.edges if e.edge_type == "DETECTED_IN"]
        assert len(detected) >= 1

    def test_metadata_counts(self) -> None:
        assert self.l8.metadata["smell_count"] > 0
        assert self.l8.metadata["architecture_smell_count"] > 0


class TestL9Quality:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l9 = self.results["L9_quality"]

    def test_quality_scores_exist(self) -> None:
        scores = self.l9.metadata["quality_scores"]
        assert "maintainability" in scores
        assert "reliability" in scores
        assert "security" in scores

    def test_maintainability_moderate(self) -> None:
        """Python bookshop has intentional smells → moderate maintainability."""
        assert 0.3 < self.l9.metadata["quality_scores"]["maintainability"] < 0.8

    def test_reliability_penalized(self) -> None:
        """Architecture smells reduce reliability."""
        assert self.l9.metadata["quality_scores"]["reliability"] < 1.0

    def test_fitness_cycle_fails(self) -> None:
        ff_nodes = [n for n in self.l9.nodes if n.label == "FitnessFunction"]
        cycle_ff = next(n for n in ff_nodes if "cyclic" in n.properties["name"].lower())
        assert cycle_ff.properties["status"] == "fail"

    def test_fitness_violation_fails(self) -> None:
        ff_nodes = [n for n in self.l9.nodes if n.label == "FitnessFunction"]
        viol_ff = next(n for n in ff_nodes if "layer" in n.properties["name"].lower())
        assert viol_ff.properties["status"] == "fail"

    def test_fitness_pass_rate(self) -> None:
        assert self.l9.metadata["fitness_total"] == 7
        assert self.l9.metadata["fitness_fail"] == 2
        assert self.l9.metadata["fitness_pass"] == 5

    def test_quality_assessment_nodes(self) -> None:
        qa_nodes = [n for n in self.l9.nodes if n.label == "QualityAssessment"]
        assert len(qa_nodes) >= 6  # 4 maintainability subs + overall + reliability + security


class TestL10Diagrams:
    def setup_method(self) -> None:
        self.results = run_analysis(REFERENCE_PROJECT, PROJECT_ID, ["python"])
        self.l10 = self.results["L10_diagrams"]

    def test_all_four_diagrams_generated(self) -> None:
        assert self.l10.metadata["diagram_count"] == 4
        assert set(self.l10.metadata["diagram_types"]) == {
            "dependency_graph", "layer_diagram", "class_diagram", "fitness_dashboard",
        }

    def test_dependency_graph_has_packages(self) -> None:
        graph = self.l10.metadata["diagrams"]["dependency_graph"]
        assert "graph LR" in graph
        assert "domain" in graph
        assert "application" in graph

    def test_layer_diagram_has_violation(self) -> None:
        diagram = self.l10.metadata["diagrams"]["layer_diagram"]
        assert "graph TB" in diagram
        assert "VIOLATION" in diagram
        assert "stroke:red" in diagram

    def test_class_diagram_has_classes(self) -> None:
        diagram = self.l10.metadata["diagrams"]["class_diagram"]
        assert "classDiagram" in diagram
        assert "<<abstract>>" in diagram

    def test_fitness_dashboard_has_failures(self) -> None:
        dashboard = self.l10.metadata["diagrams"]["fitness_dashboard"]
        assert "| Status |" in dashboard
        assert "fail" in dashboard
        assert "**5/7 passing**" in dashboard

    def test_no_nodes_or_edges(self) -> None:
        assert len(self.l10.nodes) == 0
        assert len(self.l10.edges) == 0
